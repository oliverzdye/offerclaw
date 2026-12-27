"""Exercise real record transitions in disposable workspaces with no browser or network."""
import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from backend import api, auth, delivery_guard


def job(number, **extra):
    return dict(job_title="研发工程师", company=f"公司{number}", location="北京", score=95-number,
                job_url=f"https://www.liepin.com/job/{number}.shtml", **extra)


class WorkbenchIntegrity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(api, "external_slot", False))
        self.reload_workspace()
        cfg = api.load_config()
        cfg["apply"].update(dry_run=False, min_score=58, daily_limit=6)
        cfg["apply"]["ai"]["enabled"] = False
        api.save_config(cfg)
        self.browser = Mock()
        self.enterContext(patch.object(api, "Browser", return_value=self.browser))
        self.enterContext(patch.object(api, "wait_for_next_platform_apply", return_value=True))

    def reload_workspace(self):
        space = api.Workspace("workbench-test")
        self.addCleanup(api._current.reset, api._current.set(space))
        self.state = space.state
        api.init_db()

    async def test_chart_results_match_the_opened_history_across_pages(self):
        today = api.format_shanghai(pattern="%Y-%m-%d")
        outcomes = ("success", "failed", "unconfirmed", "dry_run")
        statuses = (*outcomes, "pending", "approved", "skipped", "rejected")
        api.save_apply_records([job(i, status=status, applied_at=today+" 12:34:56")
                                for i, status in enumerate(statuses, 1)])
        api.save_apply_records([job(9, status="success", applied_at="2020-01-01 00:00:00")])
        chart = (await api.get_overview())["days"][-1]
        rows = []
        for page in (1, 2):
            response = await api.get_records(page=page, page_size=2, status="outcomes", date=today)
            self.assertEqual(response["total"], sum(chart[key] for key in outcomes))
            self.assertEqual(response["total_pages"], 2)
            rows.extend(response["records"])
        self.assertCountEqual([row["status"] for row in rows], outcomes)
        for row in rows:
            self.assertEqual(await api.get_record_detail(row["id"]), row)
        self.assertEqual((await api.get_records(date=today))["total"], len(statuses))
        self.assertEqual((await api.get_records(status="outcomes"))["total"], 5)
        self.assertEqual((await api.get_records())["total"], 9)

    async def test_unreadable_matches_cannot_block_rescoring_or_enter_automatic_delivery(self):
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title,company,match_input,session_id,job_url)
                            VALUES('产品','示例',?,'search','https://www.zhipin.com/job_detail/1.html')""",
                           [('{"description":"产品设计"}',), ('{',), ('[]',), ('{"description":true}',)])
        self.assertEqual(await api.refresh_scores(), 1)
        self.assertEqual((await api.job_description(1))["description"], "产品设计")
        self.assertEqual(len(list(api.cached_boss_jobs("search"))), 1)
        cfg = api.load_config()
        for record_id in (2, 3, 4):
            with self.assertRaises(api.HTTPException) as bad:
                await api.job_description(record_id)
            self.assertEqual(bad.exception.status_code, 409)
            with closing(api.get_db()) as db:
                row = dict(db.execute("SELECT * FROM apply_records WHERE id=?", (record_id,)).fetchone())
            self.assertIsNone(row["match_result"])
            self.assertFalse(api.validate_record_against_runtime_filters(cfg, row)[0])

    async def test_history_search_and_bulk_selection_share_the_same_scope(self):
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title, company, location, applied_at, job_url, status)
                           VALUES(?, ?, ?, ?, ?, 'failed')""", [
                ("AI 产品", "甲公司", "北京", "2026-12-03", "https://www.liepin.com/job/1.shtml"),
                ("产品", "Ai_100%", None, "2026-12-03", "https://www.liepin.com/job/2.shtml"),
                ("研发", "乙公司", "上海", "2026-12-03", "https://www.liepin.com/job/3.shtml"),
                ("AI 产品", "丙公司", "上海", "2026-12-03", "https://www.zhipin.com/job_detail/4.html"),
                ("AI 产品", "丙公司", "北京", "2026-12-02", "https://www.liepin.com/job/5.shtml"),
            ])
        for term, expected in [(" ai ", [2, 1]), ("上海", [3]), ("_100%", [2]), ("%", [2]),
                               ("公司", [3, 1]), ("  ", [3, 2, 1]), ("未知", [])]:
            filters = dict(date="2026-12-03", platform="liepin", q=term)
            page = await api.get_records(**filters, status="failed", page_size=1)
            selection = await api.get_retryable_record_ids(**filters, include_status="failed")
            self.assertEqual(bool(page.get("search_applied")), bool(term.strip()))
            self.assertEqual(bool(selection.get("search_applied")), bool(term.strip()))
            self.assertEqual(page["total"], len(expected), term)
            self.assertEqual([r["id"] for r in page["records"]], expected[:1])
            self.assertEqual(selection["record_ids"], expected, term)

    async def test_plan_edits_reject_outdated_lists_but_allow_retries(self):
        first = dict(id="a", name="产品", keywords="产品", city_name="上海")
        second = dict(id="b", name="设计", keywords="交互", city_name="北京")
        original = dict(job_presets=[first], default_job_preset_id="a")
        await api.update_presets(api.PresetUpdate(**original))
        previous = (await api.get_config())["search"]
        previous["job_presets"][0]["liepin_links"] = ["derived"]
        change = api.PresetUpdate(job_presets=[first, second], default_job_preset_id="b", previous=previous)
        for _ in range(2):
            self.assertTrue((await api.update_presets(change))["success"])
        with self.assertRaises(api.HTTPException) as stale:
            await api.update_presets(api.PresetUpdate(**original, previous=previous))
        self.assertEqual(stale.exception.status_code, 409)
        saved = api.load_config()["search"]
        self.assertEqual(saved["job_presets"], [first, second])
        self.assertEqual(saved["default_job_preset_id"], "b")
        self.assertNotIn("previous", saved)

    async def test_bulk_and_filtered_history_use_the_same_verified_platform(self):
        urls = [
            "https://www.liepin.com/job/1.shtml?ref=zhipin.com/job_detail/x.html",
            "https://www.zhipin.com/job_detail/x.html?ref=liepin.com",
            "https://bad.invalid/?ref=zhipin.com", "https://www.liepin.com.invalid/",
            "https://name:secret@www.zhipin.com/job_detail/z.html", None,
            "https://www.liepin.com:bad/job/22.shtml", "http://liepin.com/job/23.shtml",
        ]
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title, company, job_url, source, status)
                              VALUES('工程师', '公司', ?, 'crawler_boss', 'failed')""",
                           [(url,) for url in urls])
        for platform, expected in (("boss", 2), ("liepin", 1)):
            history = await api.get_records(platform=platform, status="failed")
            self.assertEqual([row["id"] for row in history["records"]], [expected])
            self.assertEqual((await api.get_retryable_record_ids(platform=platform))["record_ids"], [expected])
        self.assertEqual((await api.get_records())["total"], len(urls))
        self.assertCountEqual((await api.get_retryable_record_ids())["record_ids"], [1, 2])
        self.assertIsNone((await api.get_record_detail(5))["job_url"])
        with patch.object(api, "queue_task") as launch, self.assertRaises(api.HTTPException):
            await api.retry_records(api.RetryRecordsPayload(record_ids=[2, 5], platform="boss"))
        launch.assert_not_called()
        with closing(api.get_db()) as db, db:
            db.execute("UPDATE apply_records SET status='success' WHERE id IN (1, 2)")
        for platform in ("boss", "liepin"):
            self.assertEqual(api.get_platform_successful_apply_count_since(platform, "2000-01-01"), 1)

    async def test_stale_limits_rejected_and_omitted_fields_use_saved_values(self):
        cfg = api.load_config()
        cfg["filter"]["salary_range"] = {"min": 30, "max": 80}
        api.save_config(cfg)
        expected = dict(min_score=58, daily_limit=6, salary_min=30, salary_max=80)
        with patch.object(api, "queue_task") as launch:
            for key, value in expected.items():
                with self.subTest(key=key), self.assertRaises(api.HTTPException) as exc:
                    await api.start_task(api.TaskConfig(keywords="研发", **{key: value - 1}))
                self.assertEqual(exc.exception.status_code, 409)
            launch.assert_not_called()
            await api.start_task(api.TaskConfig(keywords="研发"))
            task = launch.call_args.args[0]
            self.assertEqual({key: getattr(task, key) for key in expected}, expected)
            self.state.update(interrupted_task_resumable=True, current_platform="liepin",
                              last_task_config=task.model_copy(update={"platform": "liepin"}).model_dump())
            cfg["apply"]["daily_limit"] = 2
            api.save_config(cfg)
            with self.assertRaises(api.HTTPException) as exc:
                await api.restart_last_task()
            self.assertEqual(exc.exception.status_code, 409)
            launch.assert_called_once()

    async def test_independent_setting_edits_merge_without_replaying_a_plan_or_resume(self):
        cfg = api.load_config()
        api.workspace().resumes.mkdir()
        profile = api.workspace().resumes / "current.pdf"
        profile.write_bytes(b"offline")
        cfg["apply"]["resume_file"] = str(profile.relative_to(api.BASE_DIR))
        cfg["apply"]["ai"]["base_url"] = "https://private.invalid"
        api.save_config(cfg)
        await api.update_presets(api.PresetUpdate(
            job_presets=[dict(id="plan", name="新方案", keywords="测试", city_name="杭州")],
            default_job_preset_id="plan",
        ))
        first = api.ConfigUpdate(config={
            "apply": {"dry_run": True, "daily_limit": 3},
            "filter": {"salary_range": {"max": 50}, "keywords": {"exclude": ["外包"]}},
        })
        second = api.ConfigUpdate(config={
            "search": {"job_presets": []},
            "apply": {"greeting": "新招呼语", "ai": {"base_url": "ignore", "enabled": False},
                      "resume_file": "old.pdf"},
            "filter": {"salary_range": {"min": 20}, "keywords": {"preferred": ["交互"]}},
        })
        results = await asyncio.gather(api.patch_config(first), api.patch_config(second))
        saved = await api.get_config()
        self.assertTrue(all(item["success"] for item in results))
        self.assertEqual(results[-1]["config"], saved)
        self.assertTrue(saved["apply"]["dry_run"])
        self.assertEqual(saved["apply"]["daily_limit"], 3)
        self.assertEqual(saved["apply"]["greeting"], "新招呼语")
        self.assertEqual(saved["apply"]["resume_file"], "current.pdf")
        self.assertEqual(saved["search"]["default_job_preset_id"], "plan")
        self.assertEqual(saved["filter"]["salary_range"], {"min": 20, "max": 50})
        self.assertEqual(saved["filter"]["keywords"]["exclude"], ["外包"])
        self.assertEqual(saved["filter"]["keywords"]["preferred"], ["交互"])
        self.assertNotIn("private.invalid", str(results))
        self.assertEqual(api.load_config()["apply"]["ai"]["base_url"], "https://private.invalid")
        for invalid in ({"filter": {"salary_range": {"min": 51}}},
                        {"filter": {"keywords": {"preferred": "bad"}}}, {"apply": {"dry_run": "false"}}):
            with self.assertRaises(api.HTTPException):
                await api.patch_config(api.ConfigUpdate(config=invalid))
            self.assertEqual(await api.get_config(), saved)

    def test_dedupe_reads_history_once_and_retains_uncontacted_listings(self):
        prior = [job(1, status="success"), job(2), job(3, status="approved"),
                 job(4, status="failed"), job(5, status="skipped", error_message="已与招聘方沟通"),
                 job(6, status="dry_run"), job(7, status="unconfirmed")]
        self.assertEqual(api.save_apply_records(prior), len(prior))
        candidates = [
            dict(job(11), company="公司1"), dict(job(12), company="公司2"),
            dict(job(2), job_url="https://www.liepin.com/a/2.shtml?ref=tracking"),
            job(3), job(4), job(5), job(6), dict(job(17), company="公司7"),
            job(8), dict(job(8), job_url=job(8)["job_url"] + "?ref=tracking"),
        ]
        statements = []
        with closing(api.get_db()) as db, db:
            db.set_trace_callback(statements.append)
            self.assertEqual(api._insert_apply_records(db.cursor(), candidates, "new", "crawler_liepin", "北京"), 4)
            self.assertEqual(sum(q.lstrip().startswith("SELECT") for q in statements), 1)
        rows = api.get_records_by_session_and_status("new", "pending")
        self.assertCountEqual([row["company"] for row in rows], ["公司2", "公司4", "公司6", "公司8"])

    async def test_private_or_damaged_matching_data_does_not_leak_or_hide_records(self):
        api.save_apply_records([job(1), job(2)])
        with closing(api.get_db()) as db, db:
            db.execute("ALTER TABLE apply_records ADD COLUMN diagnostic TEXT")
            db.execute("UPDATE apply_records SET diagnostic='private', match_result='{' WHERE id=1")
            db.execute("""UPDATE apply_records SET match_result='{
                "diagnostic":"private", "score":65, "ceiling":75, "threshold":40, "has_resume":false,
                "has_jd":false, "gaps":[], "parts":[{"label":"匹配","reason":"命中","points":5,
                "limit":10,"debug":"private"}]}' WHERE id=2""")
        records = await api.get_pending_review_jobs()
        self.assertEqual(records["total"], 2)
        self.assertNotIn("private", str(records))
        self.assertNotIn("match", await api.get_record_detail(1))
        self.assertEqual((await api.get_record_detail(2))["match"]["parts"][0]["reason"], "命中")

    async def test_liepin_service_restart_protects_the_actual_send_day(self):
        api.save_apply_records([job(i, status="approved", applied_at="2020-01-01 00:00:00")
                                for i in (1, 2)], "batch")
        now = api.format_shanghai()
        with closing(api.get_db()) as db, db:
            delivery_guard.begin(db, 1, "batch", platform="liepin", attempted_at=now)
        self.reload_workspace()
        first = await api.get_record_detail(1)
        self.assertEqual((first["status"], first["applied_at"]), ("unconfirmed", now))
        self.assertIn("LP", first["failure_hint"])
        self.assertIn("待核实", self.state["task_message"])
        self.assertEqual(api.build_runtime_stats()["delivery_check_id"], 1)
        self.assertEqual(api.get_platform_successful_apply_count_since("liepin", now), 1)
        self.assertEqual((await api.get_retryable_record_ids(include_status="approved"))["record_ids"], [2])
        with self.assertRaises(api.HTTPException):
            await api.retry_records(api.RetryRecordsPayload(record_ids=[1]))
        await api.confirm_delivery(1)
        self.assertIsNone(api.build_runtime_stats()["delivery_check_id"])
        self.assertEqual(self.state["task_phase"], "completed")
        self.browser.init_driver.assert_not_called()

    def prepare_liepin(self):
        def open_target(applier, url):
            applier._liepin_target = url
            self.browser.get_current_url.return_value = url
            return True

        self.enterContext(patch.object(api.JobApplier, "prepare_liepin_job", autospec=True, side_effect=open_target))
        self.enterContext(patch.object(api.JobApplier, "_liepin_pause"))
        self.entry = Mock()
        self.page = self.enterContext(patch.object(api.JobApplier, "_wait_for_liepin_job",
                                      return_value={"action": "apply", "element": self.entry}))
        self.finish = self.enterContext(patch.object(api.JobApplier, "_finish_liepin_application",
                                        return_value="success"))

    async def submit(self, ids):
        await api.decide_review_jobs(api.ReviewDecisionPayload(record_ids=ids))
        return self.state["current_task"]

    async def test_liepin_cancel_after_click_protects_only_the_active_job(self):
        self.prepare_liepin()
        api.save_apply_records([job(1), job(2)], "review")
        started, release = threading.Event(), threading.Event()

        def clicked():
            started.set()
            release.wait(4)

        self.entry.click.side_effect = clicked
        task = await self.submit([1, 2])
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(api.stop_task(), timeout=2)
            self.assertTrue(task.done())
            self.assertEqual((await api.get_record_detail(1))["status"], "unconfirmed")
            self.assertEqual((await api.get_record_detail(2))["status"], "approved")
        finally:
            release.set()
            await self.state["delivery_cleanup"]
        self.entry.click.assert_called_once()
        self.assertEqual((await api.get_record_detail(1))["status"], "unconfirmed")
        self.assertEqual(api.build_runtime_stats()["delivery_check_id"], 1)
        self.assertFalse(self.state["interrupted_task_resumable"])

    async def test_liepin_no_reservation_for_login_or_simulation_and_clear_known_failure(self):
        self.prepare_liepin()
        api.save_apply_records([job(1), job(2), job(3)], "review")
        self.page.side_effect = api.LiepinDeliveryPaused("private diagnostic")
        await (await self.submit([1]))
        self.assertEqual((await api.get_record_detail(1))["status"], "approved")
        self.assertNotIn("private", str(await api.get_task_status()) + self.state["task_message"])
        self.entry.click.assert_not_called()

        self.page.side_effect = None
        self.finish.return_value = "failed"
        await (await self.submit([2]))
        self.assertEqual((await api.get_record_detail(2))["status"], "failed")
        self.entry.click.assert_called_once()

        def switch(*args):
            self.state["current_applier"].dry_run = True
            return {"action": "apply", "element": self.entry}

        self.page.side_effect = switch
        await (await self.submit([3]))
        self.assertEqual((await api.get_record_detail(3))["status"], "dry_run")
        self.entry.click.assert_called_once()
        with closing(api.get_db()) as db, db:
            self.assertFalse(delivery_guard.recover(db))
