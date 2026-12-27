import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from fastapi.testclient import TestClient

from backend import api, auth


class OverviewTests(unittest.TestCase):
    def setUp(self):
        auth.ROOT.mkdir(exist_ok=True)
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=auth.ROOT))
        self.enterContext(patch.object(auth, "ROOT", Path(tmp)))
        self.enterContext(patch.object(auth, "attempts", {}))
        self.enterContext(patch.object(api, "workspaces", {}))
        self.client = self.enterContext(TestClient(api.app))

    def register(self, email="overview@example.org"):
        self.client.cookies.clear()
        self.client.post("/api/auth/register", json={
            "email": email, "password": "example-password"
        }).raise_for_status()
        self.client.get("/api/stats").raise_for_status()
        uid = auth.identify(self.client.cookies[auth.COOKIE])[0]
        space = api.workspaces[uid]
        self.addCleanup(api._current.reset, api._current.set(space))
        return space

    def test_overview_is_private_and_uses_seven_local_dates(self):
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        space = self.register()
        midnight = datetime(2026, 1, 2, 0, 0, 1, tzinfo=api.SHANGHAI_TZ)
        self.enterContext(patch.object(api, "now_shanghai", return_value=midnight))
        with closing(sqlite3.connect(space.records)) as db, db:
            db.executemany(
                """INSERT INTO apply_records
                   (job_title, company, status, applied_at, message, job_url, error_message, session_id)
                   VALUES ('设计师', '示例公司', ?, ?, '私人消息', '私有链接', '内部错误', '内部标识')""",
                [
                    ("success", "2025-12-26 23:59:59"),
                    ("failed", "2025-12-27 00:00:00"),
                    ("success", "2026-01-01 23:59:59"),
                    ("dry_run", "2026-01-02 00:00:00"),
                    ("pending", "2026-01-02 00:00:00"),
                    ("approved", "2026-01-02 00:00:00"),
                    ("rejected", "2026-01-02 00:00:00"),
                ],
            )
        response = self.client.get("/api/overview")
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(data["today"], "2026-01-02")
        self.assertEqual(data["totals"], dict(success=2, failed=1, dry_run=1, pending=1, approved=1, unconfirmed=0))
        self.assertEqual(len(data["days"]), 7)
        self.assertEqual(data["days"][0], dict(date="2025-12-27", success=0, failed=1, dry_run=0, unconfirmed=0))
        self.assertEqual(data["days"][-2]["success"], 1)
        self.assertEqual(data["days"][-1], dict(date="2026-01-02", success=0, failed=0, dry_run=1, unconfirmed=0))
        self.assertEqual([row["id"] for row in data["recent"]], [7, 6, 5, 4, 3])
        for row in data["recent"]:
            self.assertEqual(set(row), {"id", "job_title", "company", "status", "applied_at"})

        self.register("friend@example.org")
        other = self.client.get("/api/overview").json()
        self.assertEqual(other["recent"], [])
        self.assertFalse(any(other["totals"].values()))
        self.assertEqual(len(other["days"]), 7)
        for day in other["days"]:
            self.assertEqual(day, dict(date=day["date"], success=0, failed=0, dry_run=0, unconfirmed=0))

    def test_recent_links_always_match_first_page_for_tied_timestamps(self):
        space = self.register()
        with closing(sqlite3.connect(space.records)) as db, db:
            db.executemany(
                """INSERT INTO apply_records (job_title, company, status, applied_at)
                   VALUES (?, '示例公司', 'success', '2026-01-15 01:02:03')""",
                [(f"条目{i}",) for i in range(28)],
            )
        recent = self.client.get("/api/overview").json()["recent"]
        records = self.client.get(
            "/api/records?page_size=15&status=success&date=2026-01-15"
        ).json()["records"]
        self.assertEqual(len(recent), 5)
        self.assertEqual([r["id"] for r in recent], [r["id"] for r in records[:5]])

    def test_host_settings_are_private_and_survive_preferences_save(self):
        self.register()
        original = api.load_config()
        self.assertNotIn("附件简历", original["apply"]["greeting"])
        internal = dict(model="private", temperature=0.25, base_url="https://example.invalid/private")
        original["apply"]["ai"].update(internal)
        api.save_config(original)
        cfg = self.client.get("/api/config").json()
        self.assertEqual(set(cfg["apply"]["ai"]), {"enabled", "max_message_length"})
        self.assertNotIn("boss_http_stable_mode", cfg["search"])
        self.assertNotIn("job_timeout_seconds", cfg["apply"])
        self.assertEqual(self.client.get("/api/metrics/automation").status_code, 404)
        cfg["apply"]["ai"].update(model="other", temperature=0.1, base_url="other", enabled=False)
        cfg["search"]["boss_http_stable_mode"] = True
        self.client.put("/api/config", json={"config": cfg}).raise_for_status()
        saved = api.load_config()
        for key, value in internal.items():
            self.assertEqual(saved["apply"]["ai"][key], value)
        self.assertFalse(saved["apply"]["ai"]["enabled"])
        self.assertFalse(saved["search"]["boss_http_stable_mode"])

    def test_boss_applies_lower_daily_limit(self):
        for requested, expected in ((1, 1), (100, 30), (0, 30)):
            policy = api.get_platform_apply_policy(
                {"apply": {"daily_limit": requested, "boss_daily_limit": 30}}, "boss"
            )
            self.assertEqual(policy["daily_limit"], expected)

    def test_last_approved_job_cannot_resume_an_empty_batch(self):
        space = self.register()
        space.state["last_batch"] = "selected_test"
        asyncio.run(api.stop_platform_task_for_security("boss", "private diagnostic"))
        self.assertFalse(space.state["interrupted_task_resumable"])
        self.assertIn("投递记录", space.state["task_message"])

    def test_restart_cannot_turn_a_simulation_into_a_live_delivery(self):
        space = self.register()
        cfg = self.client.get("/api/config").json()
        with closing(sqlite3.connect(space.records)) as db, db:
            db.execute("""INSERT INTO apply_records(job_title,company,status,session_id)
                          VALUES('岗位','公司','approved','selected_test')""")
        for previous, current in ((False, True), (True, False)):
            cfg["apply"]["dry_run"] = current
            self.client.put("/api/config", json={"config": cfg}).raise_for_status()
            config = api.TaskConfig(keywords="", run_approved_only=True, dry_run=previous)
            space.state.update(last_task_config=config.model_dump(), last_batch="selected_test",
                               interrupted_task_resumable=True)
            with patch.object(api, "queue_task") as queue:
                self.client.post("/api/task/restart-last").raise_for_status()
                self.assertTrue(queue.call_args.args[0].dry_run)
                self.assertEqual(queue.call_args.args[1], "selected_test")
        api.update_apply_record_status(1, "success")
        with patch.object(api, "queue_task") as queue:
            self.assertEqual(self.client.post("/api/task/restart-last").status_code, 409)
            queue.assert_not_called()
        self.assertFalse(space.state["interrupted_task_resumable"])

    def test_switch_to_simulation_protects_paused_and_delayed_workers(self):
        space = self.register()
        worker = Mock(dry_run=False)
        space.state.update(task_running=True, task_paused=True, current_applier=worker,
                           last_task_config=api.TaskConfig(keywords="设计师").model_dump())
        cfg = self.client.get("/api/config").json()
        for dry_run in (True, False):
            cfg["apply"]["dry_run"] = dry_run
            self.client.put("/api/config", json={"config": cfg}).raise_for_status()
        self.assertTrue(worker.dry_run)
        self.client.post("/api/task/resume").raise_for_status()
        delayed = Mock(dry_run=False)
        delayed.apply_job.side_effect = lambda job: "dry_run" if delayed.dry_run else "live"
        result = asyncio.run(api.run_apply_job_with_heartbeat(delayed, {}, "公司", "岗位"))
        self.assertEqual(result, "dry_run")

    def run_search(self, jobs, *, platform="boss", review=True, outcome="skipped"):
        config = api.load_config()
        # Older workspace settings must never put review searches in a separate session.
        config["search"].update(boss_http_stable_mode=True, strict_browser_search=False)
        browser = Mock()
        browser.get_current_url.return_value = ""
        browser.driver.current_url = "https://www.liepin.com/"
        type(browser.driver).page_source = PropertyMock(side_effect=["登录/注册", "我的简历"])
        applier = Mock(browser=browser, search_config={}, last_skip_reason="private diagnostic")
        phases = []

        def search(*args):
            phases.append(api.workspace().state["task_phase"])
            if isinstance(jobs, Exception):
                raise jobs
            return jobs

        applier.search_jobs.side_effect = search
        applier.prepare_apply_queue.side_effect = lambda rows, limit: rows
        applier.apply_job.return_value = outcome
        applier.last_failure_reason = api.RESUME_UNCONFIRMED
        job_filter = Mock()
        job_filter.filter_jobs.side_effect = lambda rows: rows

        async def run():
            api.queue_task(api.TaskConfig(
                keywords="设计师", platform=platform, review_first=review, max_pages=1, dry_run=True
            ))
            await asyncio.wait_for(api.workspace().state["current_task"], 4)

        with patch.object(api, "load_config", return_value=config), \
             patch.object(api, "JobFilter", return_value=job_filter), \
             patch.object(api, "Database"), patch.object(api, "JobApplier", return_value=applier), \
             patch.object(api, "Browser", return_value=browser), \
             patch.object(api.asyncio, "sleep", new=AsyncMock()), \
             patch.object(api, "wait_for_next_platform_apply") as wait:
            asyncio.run(run())
            wait.assert_not_called()
        self.assertEqual(phases, ["searching"])
        if platform == "boss":
            applier.search_jobs.assert_called_once_with(1)
            applier.boss_logged_in.assert_called_once()
        return applier

    def test_review_empty_partial_and_cleared(self):
        space = self.register()
        self.run_search([])
        self.assertEqual(space.state["task_phase"], "completed")
        self.assertIn("没有新增", space.state["task_message"])
        self.run_search([
            dict(title="岗位" + key, company="公司", job_id=key,
                 url=f"https://www.zhipin.com/job_detail/{key}.html")
            for key in ("1", "2")
        ])
        for rid in (1, 2):
            self.assertEqual(space.state["task_phase"], "review_pending")
            self.assertEqual(space.state["stats"]["pending_review_count"], 3 - rid)
            self.client.post("/api/review/decision", json={
                "decision": "rejected", "record_ids": [rid]
            }).raise_for_status()
        self.assertEqual(space.state["task_phase"], "completed")
        self.assertEqual(space.state["stats"]["pending_review_count"], 0)

    def test_interruption_preserves_actionable_message_without_raw_error(self):
        space = self.register()

        async def close_on_challenge(raw):
            update = json.loads(raw)
            if update["type"] == "stats_update" and update["data"]["task_phase"] == "waiting_verification":
                space.state["current_browser"].task_window_open.return_value = False

        with patch.object(space.manager, "broadcast", side_effect=close_on_challenge):
            worker = self.run_search(RuntimeError("安全验证 https://example.invalid/private"))
        worker.browser.close.assert_called_once()
        stats = self.client.get("/api/stats").json()
        self.assertEqual(stats["task_phase"], "interrupted")
        self.assertTrue(stats["interrupted_task_resumable"])
        self.assertIn("安全验证", stats["task_message"])
        self.assertFalse(stats["task_running"])
        self.assertNotIn("private", str(space.state["logs"]) + str(stats))
        self.run_search(RuntimeError("private diagnostic"))
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertIn("网络", space.state["task_message"])

    def test_auto_login_and_delivery_only_for_new_records(self):
        space = self.register()
        with closing(sqlite3.connect(space.records)) as db, db:
            db.execute("""INSERT INTO apply_records(job_title,company,status,job_url)
                          VALUES('岗位1','公司','pending','https://www.liepin.com/job/1.shtml')""")
        jobs = [
            dict(title="岗位" + key, company="公司", job_id=key, url=f"https://www.liepin.com/job/{key}.shtml")
            for key in ("1", "2")
        ]
        applier = self.run_search(jobs, platform="liepin", review=False)
        applier.apply_job.assert_called_once_with(jobs[1])
        self.assertFalse(space.state["waiting_for_login"])
        self.assertEqual(space.state["task_phase"], "review_pending")
        self.assertIn("已跳过 1 个", space.state["task_message"])
        self.assertNotIn("private", self.client.get("/api/task/status").text)

    def test_unconfirmed_delivery_is_not_a_failure_and_cannot_be_replayed(self):
        space = self.register()
        job = dict(title="工程师", company="测试公司", job_id="301", url="https://www.liepin.com/job/301.shtml")
        self.run_search([job], platform="liepin", review=False, outcome="unconfirmed")
        self.assertIn("待核实 1 个", space.state["task_message"])
        self.assertNotIn("失败", space.state["task_message"])
        detail = self.client.get("/api/records/1").json()
        self.assertEqual(detail["status"], "unconfirmed")
        self.assertIn("避免重复投递", detail["failure_hint"])
        self.assertEqual(self.client.get("/api/overview").json()["totals"]["unconfirmed"], 1)
        self.assertEqual(self.client.get("/api/stats").json()["failed_count"], 0)
        self.assertEqual(self.client.get("/api/records_retryable_ids").json()["record_ids"], [])
        self.assertEqual(api.save_apply_records([dict(job, job_url=job["url"])]), 0)
        self.assertTrue(api.Database(str(space.jobs)).has_contacted_apply_record(job["url"]))
        with patch.object(api, "queue_task") as launch:
            endpoint = "/api/records/1/confirm-delivery"
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[1]}).status_code, 409)
            self.client.post(endpoint).raise_for_status()
            self.assertEqual(self.client.post(endpoint).status_code, 409)
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[1]}).status_code, 409)
            launch.assert_not_called()
        updated = self.client.get("/api/records/1").json()
        self.assertEqual(updated["status"], "success")
        self.assertEqual(updated["applied_at"], detail["applied_at"])
        self.assertNotIn("failure_hint", updated)
        self.assertEqual(self.client.get("/api/stats").json()["success_count"], 1)

    def test_legacy_ambiguous_result_is_protected_without_changing_real_failures(self):
        space = self.register()
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title, company, status, job_url, error_message)
                              VALUES('测试', '公司', 'failed', 'https://www.liepin.com/a/1.shtml', ?)""",
                           [(api.RESUME_UNCONFIRMED,), (api.CHAT_NOT_READY,), (api.ACTION_UNCONFIRMED,)])
        space.ready = False
        self.assertEqual(self.client.get("/api/records_retryable_ids").json()["record_ids"], [2])
        with patch.object(api, "queue_task") as launch:
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[1,2]}).status_code,409)
            self.register("different@example.org")
            self.assertEqual(self.client.post("/api/records/1/confirm-delivery").status_code,409)
            launch.assert_not_called()

    def test_progress_only_forwards_product_milestones(self):
        space = self.register()
        space.manager.broadcast = AsyncMock()

        async def run():
            space.state["task_running"] = True
            callback = api.make_progress_callback(asyncio.get_running_loop())
            await asyncio.to_thread(callback, "private diagnostic")
            await asyncio.to_thread(callback, "检测到安全验证页 https://example.invalid/private")
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        asyncio.run(run())
        space.manager.broadcast.assert_awaited_once()
        event = json.loads(space.manager.broadcast.await_args.args[0])
        self.assertIn("安全验证", event["data"]["message"])
        self.assertNotIn("private", str(event))
        self.assertEqual(self.client.get("/api/task/status").json()["logs"], [event["data"]])

    def test_bs_login_check_exposes_only_a_safe_result(self):
        self.register()
        with patch.object(api, "Browser") as browser, patch.object(api.JobApplier, "ensure_boss_access", return_value="about:blank"), \
             patch.object(api.JobApplier, "inspect_boss_page") as inspect, \
             patch.object(api.time, "sleep"):
            for status, blocked, challenge, login in [
                ("blocked", True, True, True),
                ("verification", False, True, True),
                ("login_required", False, False, False),
                ("ready", False, False, True),
            ]:
                inspect.return_value = {
                    "blocked": blocked, "security_required": challenge,
                    "logged_in": login, "url": "private", "chat_button_found": True,
                }
                response = self.client.post("/api/boss/check", json={})
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(set(result), {"success", "message", "status"})
                self.assertEqual(result["status"], status)
                self.assertEqual(result["success"], status == "ready")
                self.assertNotIn("private", response.text)
            self.assertEqual(browser.return_value.close.call_count, 4)

    def test_bs_manual_login_and_two_tasks_share_one_dedicated_window(self):
        space = self.register()
        window = Mock()
        window.get_current_url.return_value = "about:blank"
        window.boss_page_blank.return_value = False
        window.task_window_open.return_value = True
        window.execute_script.return_value = ""
        window.get_page_source.return_value = ""

        def check(action):
            response = self.client.post("/api/boss/check", json={"action":action})
            response.raise_for_status()
            return response.json()

        async def search():
            await api.start_task(api.TaskConfig(platform="boss", keywords="设计师", max_pages=1,
                                               review_first=True, dry_run=True))
            await asyncio.wait_for(space.state["current_task"], 4)
            self.assertEqual(space.state["task_phase"], "completed")
            self.assertIs(space.state["boss_check"], window)
            self.assertTrue(api.build_runtime_stats()["boss_session_open"])

        with patch.object(api, "Browser", return_value=window) as browser:
            with patch.object(api.JobApplier, "inspect_boss_page") as inspect, patch.object(api, "queue_task") as launch:
                inspect.return_value = dict(blocked=False, security_required=False, logged_in=False)
                self.assertTrue(check("manual")["waiting"])
                cfg = browser.call_args.args[0]["browser"]
                self.assertEqual(cfg["user_data_dir"], str(space.root / "boss_chrome_profile"))
                self.assertTrue(cfg["keep_task_tab"])
                self.assertFalse(cfg["use_existing_browser"])
                window.get_current_url.return_value = api.boss.HOME_URL
                inspect.return_value["logged_in"] = True
                self.assertEqual(check("confirm")["status"], "ready")
                self.assertEqual(check("manual")["status"], "ready")
                self.assertIs(space.state["boss_check"], window)
                self.assertIsNone(space.state["boss_check_phase"])
                launch.assert_not_called()

            worker = Mock(browser=window, search_config={})
            worker.boss_logged_in.return_value = True
            worker.search_jobs.return_value = []
            with patch.object(api, "JobApplier", return_value=worker) as factory:
                asyncio.run(search())
                asyncio.run(search())
                self.assertEqual(factory.call_count, 2)
                for call in factory.call_args_list:
                    self.assertIs(call.args[1], window)
                self.assertEqual(worker.search_jobs.call_count, 2)
                worker.apply_job.assert_not_called()
                worker.open_boss_session.assert_not_called()

            window.init_driver.assert_called_once()
            window.open_url.assert_called_once_with(api.boss.LOGIN_URL)
            window.close.assert_not_called()
            self.assertTrue(check("close")["success"])
            self.assertFalse(api.build_runtime_stats()["boss_session_open"])
            window.close.assert_called_once()

    def test_bs_blank_check_is_not_reported_as_a_logout(self):
        space = self.register()
        space.state["boss_profile_candidate"] = True
        with patch.object(api, "Browser") as browser, patch.object(api.JobApplier, "open_boss_session"), \
             patch.object(api.JobApplier, "inspect_boss_page", return_value={
                 "blocked":False, "security_required":False, "logged_in":False, "chat_button_found":False,
             }):
            browser.return_value.boss_page_blank.return_value = True
            result = self.client.post("/api/boss/check", json={"action":"check"}).json()
            self.assertEqual(result["status"], "blank")
            self.assertFalse(result["success"])
            self.assertTrue(space.state["boss_profile_candidate"])

    def test_bs_transient_login_must_yield_to_a_verification_prompt(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_entry_settling.return_value = True
        space.state.update(boss_check=window, boss_check_phase="login_required", boss_login_page_lost=True)
        initial = dict(blocked=False, security_required=False, logged_in=True, chat_button_found=True)
        prompt = dict(initial, logged_in=False, security_required=True)
        with patch.object(api.JobApplier, "inspect_boss_page", side_effect=[initial, prompt]) as inspect, \
             patch.object(api.time, "sleep"):
            result = self.client.post("/api/boss/check", json={"action":"confirm"}).json()
            self.assertEqual(result["status"], "verification")
            self.assertFalse(result["success"])
            self.assertEqual(inspect.call_count, 2)
        stats = self.client.get("/api/stats").json()
        self.assertEqual(stats["boss_check_phase"], "verification")
        self.assertTrue(stats["boss_login_page_lost"])
        self.assertFalse(stats["boss_entry_returned"])
        window.boss_page_blank.assert_not_called()
        window.open_url.assert_not_called()

    def test_bs_blank_after_last_login_read_does_not_clear_the_interruption(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_entry_settling.return_value = False
        window.boss_login_opened = True
        window.boss_page_blank.return_value = True
        space.state.update(boss_check=window, boss_check_phase="login_required", boss_login_page_lost=True)
        with patch.object(api.JobApplier, "inspect_boss_page", return_value=dict(
                blocked=False, security_required=False, logged_in=True, chat_button_found=True)):
            response = self.client.post("/api/boss/check", json={"action":"confirm"})
        self.assertEqual(response.json()["status"], "blank")
        self.assertFalse(response.json()["success"])
        stats = self.client.get("/api/stats").json()
        self.assertTrue(stats["boss_login_page_lost"])
        self.assertTrue(stats["boss_entry_returned"])
        self.assertEqual(self.client.post("/api/boss/check", json={"action":"manual"}).status_code, 409)
        window.open_url.assert_not_called()

    def test_bs_manual_login_keeps_a_blank_tab_after_homepage_load_failure(self):
        space = self.register()
        window = Mock()
        window.get_current_url.return_value = "about:blank"
        window.task_window_open.return_value = True
        window.boss_page_blank.return_value = True
        window.execute_script.return_value = ""
        window.get_page_source.return_value = ""
        window.open_url.side_effect = TimeoutError("private page load error")
        with patch.object(api, "Browser", return_value=window), \
             patch.object(api.JobApplier, "inspect_boss_page") as inspect:
            inspect.return_value = dict(blocked=False, security_required=False, logged_in=False)
            response = self.client.post("/api/boss/check", json={"action":"manual"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "blank")
            self.assertTrue(response.json()["waiting"])
            self.assertNotIn("private", response.text)
            self.assertIs(space.state["boss_check"], window)
            self.assertEqual(space.state["boss_check_phase"], "blank")
            window.close.assert_not_called()

            window.get_current_url.return_value = api.boss.HOME_URL
            window.boss_page_blank.return_value = False
            inspect.return_value["logged_in"] = True
            result = self.client.post("/api/boss/check", json={"action":"confirm"})
            self.assertEqual(result.json()["status"], "ready")
            self.assertIs(space.state["boss_check"], window)
            self.assertIsNone(space.state["boss_check_phase"])
            window.init_driver.assert_called_once()
            window.open_url.assert_called_once_with(api.boss.LOGIN_URL)
            window.close.assert_not_called()

    def test_bs_standalone_login_rechecks_one_window_without_starting_task(self):
        space = self.register()
        space.state["last_task_config"] = {"platform": "liepin"}
        with patch.object(api, "Browser") as browser, patch.object(api, "queue_task") as launch, \
             patch.object(api.JobApplier, "inspect_boss_page") as inspect:
            window = browser.return_value
            window.get_current_url.return_value = "about:blank"
            window.execute_script.return_value = ""
            window.get_page_source.return_value = ""
            window.task_window_open.return_value = True
            check = lambda action: self.client.post("/api/boss/check", json={"action":action})
            inspect.return_value = dict(blocked=False, security_required=False, logged_in=False)
            window.boss_page_blank.return_value = True
            self.assertTrue(check("open").json()["waiting"])
            self.assertEqual(check("open").status_code, 409)
            self.assertTrue(self.client.get("/api/stats").json()["boss_login_page_lost"])
            window.open_url.assert_called_once_with(api.boss.HOME_URL)
            window.open_url.reset_mock()
            self.assertEqual(check("manual").json()["status"], "blank")
            window.open_url.assert_called_once_with(api.boss.LOGIN_URL, manual_login=True)
            self.assertEqual(self.client.get("/api/stats").json()["boss_check_phase"], "blank")
            window.boss_page_blank.return_value = False
            self.assertEqual(check("confirm").json()["status"], "login_required")
            self.assertEqual(check("manual").status_code, 409)
            self.assertEqual(self.client.get("/api/stats").json()["boss_check_phase"], "login_required")
            inspect.return_value["security_required"] = True
            self.assertEqual(check("confirm").json()["status"], "verification")
            self.assertEqual(check("manual").status_code, 409)
            inspect.return_value.update(logged_in=True, security_required=False)
            self.assertEqual(check("confirm").json()["status"], "ready")
            window.open_url.assert_called_once_with(api.boss.LOGIN_URL, manual_login=True)
            self.assertFalse(self.client.get("/api/stats").json()["boss_login_page_lost"])
            window.init_driver.assert_called_once()
            window.close.assert_not_called()
            self.assertIs(space.state["boss_check"], window)
            self.assertTrue(self.client.get("/api/stats").json()["boss_session_open"])
            self.assertFalse(space.state["task_running"])
            launch.assert_not_called()
            check("close").raise_for_status()
            self.assertEqual(check("confirm").status_code, 409)
            self.assertEqual(space.state["last_task_config"], {"platform":"liepin"})
            window.close.assert_called_once()

    def test_bs_explicit_close_cancels_an_unfinished_standalone_check(self):
        space = self.register()
        with patch.object(api, "Browser") as browser, patch.object(api.JobApplier, "open_boss_session"), \
             patch.object(api.JobApplier, "inspect_boss_page", return_value=dict(
                 blocked=False, security_required=False, logged_in=False)):
            res = self.client.post("/api/boss/check", json={"action":"open"})
            self.assertTrue(res.json()["waiting"])
            self.client.post("/api/boss/check", json={"action":"close"}).raise_for_status()
            browser.return_value.close.assert_called_once()
            self.assertIsNone(space.state["boss_check_phase"])
            self.assertIsNone(space.state["boss_check"])
            api.require_idle()

    def test_bs_manual_login_detects_falling_back_to_new_tab_without_touching_verification(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.get_current_url.side_effect = [TimeoutError(), api.boss.LOGIN_URL, "chrome://newtab/"]
        space.state.update(boss_check=window, boss_check_phase="login_required")

        async def monitor():
            with patch.object(api, "publish_stats_update", new_callable=AsyncMock) as update:
                for phase in ("login_required", "login_required", "blank", "blank"):
                    await api._expire_boss_check(window)
                    self.assertEqual(space.state["boss_check_phase"], phase)
                space.state["boss_check_phase"] = "verification"
                await api._expire_boss_check(window)
                self.assertEqual(space.state["boss_check_phase"], "verification")
                update.assert_awaited_once()
                self.assertIs(api._take_boss_window(space.state), window)

        asyncio.run(monitor())
        self.assertEqual(window.get_current_url.call_count, 3)
        window.open_url.assert_not_called()
        window.execute_script.assert_not_called()
        window.close.assert_not_called()

    def test_bs_idle_monitor_keeps_the_window_until_the_user_closes_it(self):
        space = self.register()
        window = Mock()
        window.task_window_open.side_effect = [True, True, False]
        space.state.update(boss_check=window, boss_check_phase="blank")

        async def monitor():
            for _ in range(2):
                await api._expire_boss_check(window)
                self.assertIs(space.state["boss_check"], window)
                self.assertEqual(space.state["boss_check_phase"], "blank")
                window.close.assert_not_called()
            await api._expire_boss_check(window)

        asyncio.run(monitor())
        window.close.assert_called_once()
        window.init_driver.assert_not_called()
        window.open_url.assert_not_called()
        window.refresh.assert_not_called()
        window.execute_script.assert_not_called()
        self.assertFalse(api.build_runtime_stats()["boss_session_open"])
        self.assertIsNone(space.state["boss_check_phase"])
        self.assertNotIn("boss_check_timer", space.state)

    def test_bs_kept_window_cannot_be_reused_or_closed_from_another_workspace(self):
        first = self.register()
        with patch.object(api, "Browser", side_effect=[Mock(), Mock()]) as factory, \
             patch.object(api.JobApplier, "open_boss_session"), \
             patch.object(api.JobApplier, "inspect_boss_page", return_value=dict(
                 blocked=False, security_required=False, logged_in=True)):
            self.client.post("/api/boss/check", json={"action":"manual"}).raise_for_status()
            window = first.state["boss_check"]
            self.assertIsNotNone(window)
            second = self.register("another@example.org")
            self.assertFalse(self.client.get("/api/stats").json()["boss_session_open"])
            self.assertEqual(self.client.post("/api/boss/check", json={"action":"close"}).status_code, 409)
            self.client.post("/api/boss/check", json={"action":"manual"}).raise_for_status()
            self.assertIsNot(second.state["boss_check"], window)
            self.assertEqual(factory.call_count, 2)
            self.assertNotEqual(*[call.args[0]["browser"]["user_data_dir"] for call in factory.call_args_list])
            self.client.post("/api/boss/check", json={"action":"close"}).raise_for_status()
            self.assertIs(first.state["boss_check"], window)
            window.close.assert_not_called()

    def test_bs_task_notices_closed_window_without_waiting_five_minutes(self):
        space = self.register()
        space.state['boss_profile_candidate'] = True
        worker = Mock(search_config={})
        worker.boss_logged_in.return_value = False
        window = Mock()
        window.task_window_open.return_value = False
        worker.browser = window

        async def run():
            api.queue_task(api.TaskConfig(platform='boss', keywords='设计师', review_first=True, dry_run=True, max_pages=1))
            await space.state['current_task']

        with patch.object(api, 'Browser', return_value=window), patch.object(api, 'JobApplier', return_value=worker), \
             patch.object(api.asyncio, 'sleep', new=AsyncMock()) as sleep:
            asyncio.run(run())
        self.assertLess(sleep.await_count, 10)
        self.assertIn('手动登录', space.state['task_message'])
        self.assertEqual(space.state['task_phase'], 'interrupted')
        self.assertFalse(space.state['waiting_for_login'])
        self.assertTrue(space.state['interrupted_task_resumable'])
        worker.search_jobs.assert_not_called()
        worker.apply_job.assert_not_called()
        window.close.assert_called_once()
        self.assertIsNone(space.state["boss_check"])
        self.assertFalse(api.build_runtime_stats()["boss_session_open"])

    def test_bs_profile_busy_does_not_retry_or_overwrite_progress(self):
        space = self.register()
        window = Mock(driver=None)
        window.init_driver.side_effect = api.BossProfileBusy("private path")

        async def run():
            api.queue_task(api.TaskConfig(platform="boss", keywords="AI产品", review_first=True,
                                          dry_run=True, max_pages=1))
            await space.state["current_task"]

        with patch.object(api, "Browser", return_value=window):
            result = self.client.post("/api/boss/check", json={"action": "manual"}).json()
            self.assertEqual(result["status"], "profile_busy")
            self.assertNotIn("private path", result["message"])
            self.assertEqual(window.init_driver.call_count, 1)
            asyncio.run(run())
        self.assertEqual(window.init_driver.call_count, 2)
        window.open_url.assert_not_called()
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertEqual(space.state["task_message"], api.BOSS_PROFILE_HINT)
        self.assertTrue(space.state["interrupted_task_resumable"])
        self.assertIsNone(space.state["boss_check"])

    def test_bs_shutdown_during_sign_in_preserves_progress_and_releases_workspace(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = False

        async def run():
            async with api.lifespan(api.app):
                api.queue_task(api.TaskConfig(platform="boss", keywords="测试", review_first=True,
                                              dry_run=True, job_preset_id="sample", max_pages=2))
                for _ in range(200):
                    if space.state["task_phase"] == "waiting_boss_login_blank":
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(space.state["task_phase"], "waiting_boss_login_blank")

        with patch.object(api.auth, "initialize"), patch.object(api, "workspaces", {"isolated": space}), \
             patch.object(api, "JobApplier", return_value=worker), patch.object(api, "Browser", return_value=window):
            asyncio.run(run())
        worker.stop.assert_called_once()
        worker.search_jobs.assert_not_called()
        window.close.assert_called_once()
        for key in ("boss_check", "current_browser", "current_task"):
            self.assertIsNone(space.state[key])
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertIn("已保留", space.state["task_message"])
        self.assertTrue(space.state["interrupted_task_resumable"])
        with closing(api.get_db()) as db:
            saved = api.task_progress.load(db)
            self.assertEqual(saved.completed_pages, 0)
            self.assertEqual(saved.public(db)["preset_id"], "sample")

    def test_stale_exit_request_cannot_close_a_task_window_or_confirm_verification(self):
        space = self.register()
        window = Mock()
        space.state.update(current_browser=window, task_running=True, current_platform="boss",
                           waiting_for_login=True, task_phase="waiting_verification")
        self.assertEqual(self.client.post("/api/boss/check", json={"action":"close"}).status_code, 409)
        response = self.client.post("/api/task/confirm-login", json={"close_manual":True})
        self.assertEqual(response.status_code, 409)
        response = self.client.post("/api/task/confirm-login", headers={"X-BS-Login-Phase":"initial"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(space.state["waiting_for_login"])
        self.assertFalse(space.state["login_confirmed"])
        window.close.assert_not_called()

    def run_bs_search(self, space, worker, observe=None, *, sleep=None):
        window = worker.browser

        async def run():
            api.queue_task(api.TaskConfig(platform="boss", keywords="设计师", review_first=True,
                                          dry_run=True, max_pages=1))
            await asyncio.wait_for(space.state["current_task"], 4)

        with patch.object(api, "Browser", return_value=window) as browser, \
             patch.object(api, "JobApplier", return_value=worker) as factory, \
             patch.object(space.manager, "broadcast", side_effect=observe), \
             patch.object(api.asyncio, "sleep", new=AsyncMock(side_effect=sleep)):
            asyncio.run(run())
        browser.assert_called_once()
        factory.assert_called_once()
        self.assertIs(factory.call_args.args[1], window)
        window.init_driver.assert_called_once()
        window.close.assert_not_called()
        window.refresh.assert_not_called()
        worker.open_boss_session.assert_called_once()
        worker.apply_job.assert_not_called()
        self.assertFalse(space.state["waiting_for_login"])
        self.assertIs(space.state["boss_check"], window)
        self.assertIsNone(space.state["boss_check_phase"])
        self.assertTrue(api.build_runtime_stats()["boss_session_open"])

    def test_bs_auto_detects_first_login_and_searches_in_the_original_window(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.return_value = False
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = False
        worker.search_jobs.return_value = []
        prompts = []

        async def observe(raw):
            update = json.loads(raw)
            if update["type"] == "stats_update" and update["data"]["task_phase"] == "waiting_boss_login":
                self.assertTrue(update["data"]["waiting_for_login"])
                self.assertIs(space.state["current_browser"], window)
                worker.search_jobs.assert_not_called()
                prompts.append(update["data"]["task_phase"])
                # Sign-in completes in the managed tab, without another dashboard click.
                worker.boss_logged_in.return_value = True

        self.run_bs_search(space, worker, observe)
        self.assertTrue(prompts)
        self.assertEqual(space.state["task_phase"], "completed")
        window.driver.maximize_window.assert_not_called()
        worker.search_jobs.assert_called_once()

    def test_bs_early_confirmation_on_a_blank_tab_waits_then_continues_same_task(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = False
        worker.search_jobs.return_value = []
        prompts = []

        async def observe(raw):
            update = json.loads(raw)
            if update["type"] != "stats_update" or update["data"]["task_phase"] != "waiting_boss_login_blank":
                return
            prompts.append(update["data"]["task_message"])
            self.assertIs(space.state["current_browser"], window)
            window.close.assert_not_called()
            worker.search_jobs.assert_not_called()
            if len(prompts) == 2:
                self.assertTrue(prompts[-1].startswith("仍未"))
                window.boss_page_blank.return_value = False
                worker.boss_logged_in.return_value = True
            confirm = self.client.post("/api/task/confirm-login")
            confirm.raise_for_status()
            self.assertTrue(confirm.json()["success"])

        self.run_bs_search(space, worker, observe)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(space.state["task_phase"], "completed")
        worker.search_jobs.assert_called_once()

    def test_bs_login_back_to_chrome_stops_without_navigation_and_preserves_reason(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.side_effect = [False, True, True]
        window.get_current_url.return_value = "chrome://newtab/"
        window.is_blank_url.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = False

        self.run_bs_search(space, worker)
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertEqual(space.state["task_message"], api.BOSS_LOGIN_PAGE_LOST)
        self.assertTrue(space.state["interrupted_task_resumable"])
        self.assertFalse(space.state["waiting_for_login"])
        self.assertEqual(worker.boss_logged_in.call_count, 3)
        worker.search_jobs.assert_not_called()
        window.open_url.assert_not_called()
        window.driver.get.assert_not_called()
        with closing(api.get_db()) as db:
            saved = api.task_progress.load(db)
            self.assertEqual(saved.completed_pages, 0)
            self.assertTrue(saved.login_page_lost)
        api.restore_boss_progress()
        self.assertEqual(space.state["task_message"], api.BOSS_LOGIN_PAGE_LOST)

        space.state.update(boss_check=window, boss_check_phase="blank")
        with patch.object(api, "_inspect_boss_session", return_value={"success":True, "status":"ready"}), \
             patch.object(api, "queue_task") as launch:
            response = self.client.post("/api/boss/check", json={"action":"confirm"})
            self.assertEqual(response.status_code, 200)
            launch.assert_not_called()
        self.assertNotEqual(space.state["task_message"], api.BOSS_LOGIN_PAGE_LOST)
        self.assertTrue(space.state["interrupted_task_resumable"])
        with closing(api.get_db()) as db:
            after = api.task_progress.load(db)
            self.assertFalse(after.login_page_lost)
            self.assertEqual(after.resume_key, saved.resume_key)

    def test_bs_brief_blank_during_login_does_not_interrupt_or_open_a_page(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.side_effect = [True, False]
        window.get_current_url.return_value = "about:blank"
        window.is_blank_url.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.side_effect = [False, False, True]
        worker.search_jobs.return_value = []
        self.run_bs_search(space, worker)
        window.open_url.assert_not_called()
        window.driver.get.assert_not_called()
        worker.search_jobs.assert_called_once_with(1)
        self.assertEqual(space.state["task_phase"], "completed")

    def test_bs_pre_search_verification_must_not_automatically_continue_searching(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.side_effect = [api.boss.BossSecurityStop(api.boss.VERIFY), True]
        prompts = []

        async def observe(raw):
            update = json.loads(raw)
            if update["type"] == "stats_update" and update["data"]["task_phase"] == "waiting_verification":
                prompts.append(update["data"]["task_message"])
                self.assertTrue((await api.confirm_login())["success"])

        self.run_bs_search(space, worker, observe)
        self.assertEqual(prompts, [api.boss.VERIFY])
        self.assertEqual(worker.boss_logged_in.call_count, 2)
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertTrue(space.state["interrupted_task_resumable"])
        worker.search_jobs.assert_not_called()

    def test_bs_verification_waits_beyond_five_minutes_without_automatic_rechecks(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.side_effect = [api.boss.BossSecurityStop(api.boss.VERIFY), True]
        elapsed = 0

        async def wait_for_user(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLessEqual(elapsed, 305)
            if elapsed == 305:
                self.assertEqual(space.state["task_phase"], "waiting_verification")
                self.assertTrue(space.state["waiting_for_login"])
                worker.boss_logged_in.assert_called_once()
                window.boss_page_blank.assert_not_called()
                window.close.assert_not_called()
                self.assertTrue((await api.confirm_login())["success"])

        with patch.object(api, "time") as clock:
            clock.monotonic.side_effect = lambda: elapsed
            self.run_bs_search(space, worker, sleep=wait_for_user)
        self.assertEqual(elapsed, 305)
        self.assertEqual(worker.boss_logged_in.call_count, 2)
        worker.search_jobs.assert_not_called()
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertTrue(space.state["interrupted_task_resumable"])
        self.assertIn("已确认登录", space.state["task_message"])

    def test_bs_search_verification_url_requires_manual_confirmation_and_never_replays(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = True
        worker.search_jobs.side_effect = RuntimeError("verify.html")
        prompts = []

        async def observe(raw):
            update = json.loads(raw)
            if update["type"] != "stats_update" or update["data"]["task_phase"] != "waiting_verification":
                return
            prompts.append(update["data"]["task_message"])
            self.assertTrue(update["data"]["waiting_for_login"])
            worker.boss_logged_in.assert_called_once()
            self.assertTrue((await api.confirm_login())["success"])

        self.run_bs_search(space, worker, observe)
        self.assertEqual(prompts, [api.boss.VERIFY])
        self.assertNotIn("verify.html", str(space.state["logs"]))
        self.assertEqual(worker.boss_logged_in.call_count, 2)
        worker.search_jobs.assert_called_once_with(1)
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertTrue(space.state["interrupted_task_resumable"])
        self.assertEqual(space.state["boss_progress"].completed_pages, 0)

    def test_bs_redirect_back_to_login_keeps_original_window_and_never_replays_search(self):
        space = self.register()
        state = space.state
        state["boss_profile_candidate"] = True
        browser = Mock()
        browser.task_window_open.return_value = True
        browser.boss_page_blank.return_value = False
        worker = Mock(search_config={}, browser=browser)
        worker.boss_logged_in.side_effect = [True, False, api.boss.BossSecurityStop(api.boss.VERIFY), True]
        worker.search_jobs.side_effect = api.boss.BossSecurityStop(api.boss.LOGIN)
        phases = []

        async def observe(raw):
            update = json.loads(raw)
            if update["type"] != "stats_update" or not update["data"]["waiting_for_login"]:
                return
            phases.append(state["task_phase"])
            self.assertLessEqual(len(phases), 3)
            if len(phases) == 2:
                self.assertTrue(state["task_message"].startswith("仍未"))
            browser.close.assert_not_called()
            self.assertTrue((await api.confirm_login())["success"])

        async def run():
            api.queue_task(api.TaskConfig(platform="boss", keywords="测试", review_first=True, dry_run=True))
            await space.state["current_task"]

        with patch.object(api, "Browser", return_value=browser), patch.object(api, "JobApplier", return_value=worker), \
             patch.object(space.manager, "broadcast", side_effect=observe), patch.object(api.asyncio, "sleep", new=AsyncMock()):
            asyncio.run(run())
        self.assertEqual(phases, ["waiting_boss_relogin", "waiting_boss_relogin", "waiting_verification"])
        self.assertTrue(state["boss_profile_candidate"])
        self.assertEqual(state["task_phase"], "interrupted")
        self.assertTrue(state["interrupted_task_resumable"])
        self.assertIn("已确认登录", state["task_message"])
        self.assertFalse(state["waiting_for_login"])
        browser.init_driver.assert_called_once()
        browser.close.assert_not_called()
        self.assertIs(state["boss_check"], browser)
        worker.open_boss_session.assert_called_once()
        worker.search_jobs.assert_called_once()
        worker.apply_job.assert_not_called()

    def test_bs_login_redirect_to_blank_keeps_last_success_until_explicit_resume(self):
        space = self.register()
        state = space.state
        state.update(task_running=True, current_platform="boss", boss_profile_candidate=True)
        browser = Mock()
        browser.task_window_open.side_effect = [True, True, True, False]
        browser.boss_page_blank.return_value = True
        worker = Mock(browser=browser)
        phases = []

        async def observe(raw):
            if json.loads(raw)["type"] == "stats_update":
                phases.append(state["task_phase"])

        async def run():
            reason = await api.wait_for_boss_recheck(worker, api.boss.LOGIN)
            self.assertEqual(reason, api.boss.BLANK)
            await api.stop_platform_task_for_security("boss", reason)

        with patch.object(space.manager, "broadcast", side_effect=observe), patch.object(api.asyncio, "sleep", new=AsyncMock()):
            asyncio.run(run())
        self.assertEqual(phases, ["waiting_boss_relogin", "waiting_boss_blank", "interrupted"])
        self.assertIn("后续页面未能显示", state["task_message"])
        self.assertTrue(state["boss_profile_candidate"])
        self.assertFalse(state["waiting_for_login"])
        worker.boss_logged_in.assert_not_called()
        browser.refresh.assert_not_called()
        browser.open_url.assert_not_called()

    def test_bs_new_tab_during_search_pauses_before_the_five_minute_wait(self):
        space = self.register()
        plan = api.TaskConfig(platform="boss", keywords="AI产品", review_first=True)
        progress = api.new_boss_progress(plan, None, api.load_config())
        space.state.update(task_running=True, current_platform="boss", boss_progress=progress)
        window = Mock()
        window.task_window_open.return_value = True
        window.get_current_url.side_effect = ["chrome://newtab/"] * 2
        window.is_blank_url.side_effect = api.Browser.is_blank_url
        worker = Mock(browser=window)

        async def run():
            reason = await asyncio.wait_for(api.wait_for_boss_recheck(worker, api.boss.BLANK), 2)
            self.assertEqual(reason, api.boss.BLANK)
            await api.stop_platform_task_for_security("boss", reason)

        with patch.object(api.asyncio, "sleep", new=AsyncMock()) as pause:
            asyncio.run(run())
        self.assertEqual(pause.await_count, 2)
        self.assertTrue(api.build_runtime_stats()["boss_login_page_lost"])
        self.assertTrue(space.state["interrupted_task_resumable"])
        with closing(api.get_db()) as db:
            saved = api.task_progress.load(db)
            self.assertEqual(saved.resume_key, progress.resume_key)
            self.assertTrue(saved.login_page_lost)
        window.open_url.assert_not_called()
        worker.boss_logged_in.assert_not_called()

    def test_bs_lost_tab_rejects_batch_before_changing_any_records_or_checkpoint(self):
        space = self.register()
        cfg = api.load_config()
        cfg["apply"]["dry_run"] = False
        api.save_config(cfg)
        plan = api.TaskConfig(platform="boss", keywords="AI产品", review_first=True)
        progress = api.new_boss_progress(plan, None, cfg)
        with closing(api.get_db()) as db, db:
            progress.save(db)
            db.executemany("""INSERT INTO apply_records(id,job_url,status,session_id,job_title,company)
                              VALUES(?,?,?,?,'产品经理','示例公司')""",
                           [(i, f"https://www.zhipin.com/job_detail/{i}.html", status, "original")
                            for i, status in enumerate(["pending", "approved", "pending"], 1)])
        api.restore_boss_progress()
        parked = space.state["boss_check"] = Mock()
        parked.get_current_url.return_value = "chrome://newtab/"
        parked.is_blank_url.side_effect = api.Browser.is_blank_url
        with patch.object(api, "queue_task") as launch:
            for path, record_id in [("review/decision", 1), ("records/retry", 2)]:
                response = self.client.post("/api/" + path, json={"record_ids": [record_id]})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"], api.BOSS_LOGIN_REQUIRED)
            self.client.post("/api/review/decision", json={"record_ids": [3], "decision": "rejected"}).raise_for_status()
            launch.assert_not_called()
        with closing(api.get_db()) as db:
            self.assertEqual([(r[0], r[1]) for r in db.execute(
                "SELECT status,session_id FROM apply_records ORDER BY id")],
                [("pending", "original"), ("approved", "original"), ("rejected", "original")])
            self.assertEqual(api.task_progress.load(db).resume_key, progress.resume_key)
        self.assertTrue(self.client.get("/api/stats").json()["boss_login_page_lost"])
        parked.open_url.assert_not_called()
        parked.close.assert_not_called()

    def test_stop_interrupted_bs_clears_only_the_selected_checkpoint(self):
        space = self.register()
        plan = api.TaskConfig(platform="boss", keywords="AI产品", review_first=True)
        progress = api.new_boss_progress(plan, None, api.load_config())
        statuses = ["pending", "approved", "success", "unconfirmed"]
        with closing(api.get_db()) as db, db:
            progress.save(db)
            db.executemany("INSERT INTO apply_records(job_title, company, status, session_id) VALUES(?,?,?,?)",
                           [(str(i), "公司", status, progress.session_id) for i, status in enumerate(statuses)])
        api.restore_boss_progress()
        parked = space.state["boss_check"] = Mock()
        key = self.client.get("/api/stats").json()["task_progress"]["resume_key"]
        with patch.object(api, "queue_task") as queue, patch.object(api, "Browser") as launch:
            for wrong in ("older-task", None):
                res = self.client.post("/api/task/stop", json={"resume_key": wrong})
                self.assertEqual(res.status_code, 409)
                self.assertTrue(space.state["interrupted_task_resumable"])
            res = self.client.post("/api/task/stop", json={"resume_key": key})
            self.assertTrue(res.json()["success"])
            self.assertEqual(self.client.post("/api/task/restart-last", json={"resume_key": key}).status_code, 409)
            launch.assert_not_called()
            queue.assert_not_called()
        parked.close.assert_not_called()
        self.assertIs(space.state["boss_check"], parked)
        stats = self.client.get("/api/stats").json()
        self.assertEqual(stats["task_phase"], "stopped")
        self.assertNotIn("task_progress", stats)
        self.assertFalse(stats["interrupted_task_resumable"])
        with closing(api.get_db()) as db:
            self.assertIsNone(api.task_progress.load(db))
            self.assertEqual([row[0] for row in db.execute("SELECT status FROM apply_records ORDER BY id")], statuses)

    def test_old_stop_dialog_cannot_stop_a_running_task(self):
        space = self.register()
        space.state.update(task_phase="searching", task_running=True)
        for key in ("old-key", None):
            res = self.client.post("/api/task/stop", json={"resume_key": key})
            self.assertEqual(res.status_code, 409)
            self.assertTrue(space.state["task_running"])
            self.assertEqual(space.state["task_phase"], "searching")

    def test_bs_stop_during_search_reserves_window_until_search_thread_finishes(self):
        space = self.register()
        window = Mock()
        window.task_window_open.return_value = True
        worker = Mock(browser=window, search_config={})
        worker.boss_logged_in.return_value = True
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def pending_search(page):
            started.set()
            release.wait(5)
            finished.set()
            return []

        worker.search_jobs.side_effect = pending_search

        async def run():
            api.queue_task(api.TaskConfig(platform="boss", keywords="设计师", review_first=True,
                                          dry_run=True, max_pages=1))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                await asyncio.wait_for(api.stop_task(), 2)
                self.assertFalse(finished.is_set())
                self.assertFalse(space.state["task_running"])
                window.close.assert_not_called()
                with self.assertRaises(api.HTTPException) as exc:
                    api.require_idle()
                self.assertEqual(exc.exception.status_code, 409)
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait, 2))
            # The executor's completion callback can run after the worker returns.
            async with asyncio.timeout(2):
                while True:
                    try:
                        api.require_idle()
                        break
                    except api.HTTPException as exc:
                        self.assertEqual(exc.status_code, 409)
                        await asyncio.sleep(.01)
            self.assertIs(space.state["boss_check"], window)
            self.assertTrue(api.build_runtime_stats()["boss_session_open"])

        with patch.object(api, "Browser", return_value=window), patch.object(api, "JobApplier", return_value=worker):
            asyncio.run(run())
        worker.search_jobs.assert_called_once()
        worker.apply_job.assert_not_called()
        window.init_driver.assert_called_once()
        window.close.assert_not_called()

    def test_stop_approved_batch_during_sign_in_preserves_chrome_and_approval(self):
        space = self.register()
        with closing(api.get_db()) as db, db:
            db.execute("""INSERT INTO apply_records (job_title,company,status,job_url,session_id)
                          VALUES('岗位','公司','approved','https://www.zhipin.com/job_detail/1.html','batch1')""")
        window = Mock()
        window.task_window_open.return_value = True
        window.boss_page_blank.return_value = False
        worker = Mock(browser=window)
        worker.boss_logged_in.return_value = False

        async def run():
            api.queue_task(api.TaskConfig(platform="boss", keywords="", run_approved_only=True), batch="batch1")
            for _ in range(100):
                if space.state["task_phase"] == "waiting_boss_login":
                    break
                await asyncio.sleep(.01)
            self.assertEqual(space.state["task_phase"], "waiting_boss_login")
            await api.stop_task()

        with patch.object(api, "Browser", return_value=window), patch.object(api, "JobApplier", return_value=worker), \
             patch.object(api, "validate_record_against_runtime_filters", return_value=(True,"")):
            asyncio.run(run())
        worker.apply_job.assert_not_called()
        window.init_driver.assert_called_once()
        window.close.assert_not_called()
        self.assertFalse(space.state["task_running"])
        self.assertTrue(api.build_runtime_stats()["boss_session_open"])
        self.assertIs(space.state["boss_check"], window)
        self.assertEqual(len(api.get_records_by_session_and_status("batch1","approved")), 1)

    def run_bs_approval(self, space, status, reason, count=2):
        space.state['boss_profile_candidate'] = True
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records
                    (job_title,company,status,job_url,session_id)
                    VALUES(?, '公司', 'approved', ?, 'selected_test')""",
                [(str(i), f"https://www.zhipin.com/job_detail/{i}.html") for i in range(1, count + 1)])
        browser = Mock()
        worker = Mock(browser=browser, last_failure_reason=reason)
        worker.apply_job.return_value = status
        worker.boss_logged_in.return_value = True
        prompts = []

        async def observe(_):
            if space.state["task_phase"] == "waiting_verification" and not prompts:
                prompts.append(space.state['task_message'])
                browser.close.assert_not_called()
                self.assertTrue(space.state["waiting_for_login"])
                await api.confirm_login()

        async def run():
            api.queue_task(api.TaskConfig(keywords="", platform="boss", run_approved_only=True),
                           batch="selected_test")
            await space.state["current_task"]

        with patch.object(api, "JobApplier", return_value=worker), \
             patch.object(api, "Browser", return_value=browser), \
             patch.object(space.manager, "broadcast", side_effect=observe), \
             patch.object(api, "validate_record_against_runtime_filters", return_value=(True, "")), \
             patch.object(api.asyncio, "sleep", new=AsyncMock()), \
             patch.object(api, "wait_for_next_platform_apply") as wait:
            asyncio.run(run())
            wait.assert_not_called()
            worker.apply_job.assert_called_once()
            browser.close.assert_not_called()
            self.assertIs(space.state["boss_check"], browser)
        self.assertFalse(space.state["task_running"])
        self.assertFalse(space.state["waiting_for_login"])
        self.assertEqual(space.state["task_phase"], "interrupted")
        self.assertNotIn("private", str(space.state["logs"]))
        return prompts, worker

    def test_bs_verification_after_chat_preserves_remaining_approvals(self):
        space = self.register()
        prompts, worker = self.run_bs_approval(space, "unconfirmed", api.boss.VERIFY)
        self.assertEqual(prompts, [api.boss.VERIFY])
        self.assertEqual(worker.boss_logged_in.call_count, 2)
        self.assertTrue(space.state["interrupted_task_resumable"])
        self.assertIn("本轮已结束", space.state["task_message"])
        self.assertNotIn("LP", str(space.state["logs"]))
        self.assertEqual(len(api.get_records_by_session_and_status("selected_test", "approved")), 1)
        row = api.get_records_by_session_and_status("selected_test", "unconfirmed")[0]
        rid = row['id']
        info = self.client.get(f"/api/records/{rid}").json()
        self.assertIn('不会重复发送', info['failure_hint'])
        with patch.object(api, "queue_task") as launch:
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[rid]}).status_code, 409)
            self.client.post(f"/api/records/{rid}/confirm-delivery").raise_for_status()
            launch.assert_not_called()

    def test_bs_restriction_before_contact_preserves_approval_without_waiting(self):
        space = self.register()
        prompts, _ = self.run_bs_approval(space, "failed", api.boss.BLOCKED)
        self.assertFalse(prompts)
        self.assertIn("限制访问", space.state["task_message"])
        self.assertEqual(len(api.get_records_by_session_and_status("selected_test", "approved")), 2)

    def test_bs_last_ambiguous_job_cannot_be_relaunched(self):
        space = self.register()
        self.run_bs_approval(space, "unconfirmed", api.boss.BLOCKED, count=1)
        self.assertFalse(space.state["interrupted_task_resumable"])
        self.assertEqual(self.client.post("/api/task/restart-last").status_code, 409)

    def test_bs_legacy_chat_uncertainty_protected_but_timeouts_remain_retryable(self):
        space = self.register()
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title,company,status,job_url,error_message)
                VALUES('岗位','公司','failed','https://www.zhipin.com/job_detail/a.html', ?)""",
                [(api.boss.LEGACY_UNCONFIRMED[0],), (api.boss.NO_BUTTON,)])
        space.ready = False
        self.assertEqual(self.client.get("/api/records_retryable_ids").json()["record_ids"], [2])
        self.assertEqual(self.client.get("/api/records/1").json()["status"], "unconfirmed")
        self.assertIn("沟通", self.client.get("/api/records/2").json()["failure_hint"])
