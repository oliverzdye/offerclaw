import asyncio
import json
import sqlite3
import tempfile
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
        config["search"]["boss_http_stable_mode"] = True
        browser = Mock()
        browser.get_current_url.return_value = ""
        browser.driver.current_url = "https://www.liepin.com/"
        type(browser.driver).page_source = PropertyMock(side_effect=["登录/注册", "我的简历"])
        applier = Mock(search_config={}, last_skip_reason="private diagnostic")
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
            await api.workspace().state["current_task"]

        with patch.object(api, "load_config", return_value=config), \
             patch.object(api, "JobFilter", return_value=job_filter), \
             patch.object(api, "Database"), patch.object(api, "JobApplier", return_value=applier), \
             patch.object(api, "Browser", return_value=browser), \
             patch.object(api.asyncio, "sleep", new=AsyncMock()), \
             patch.object(api, "wait_for_next_platform_apply") as wait:
            asyncio.run(run())
            wait.assert_not_called()
        self.assertEqual(phases, ["searching"])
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
        self.run_search(RuntimeError("安全验证 https://example.invalid/private"))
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
        with patch.object(api, "Browser") as browser, patch.object(api.JobApplier, "ensure_boss_access"), \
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

    def run_bs_approval(self, space, status, reason, count=2):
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
            browser.close.assert_called_once()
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
