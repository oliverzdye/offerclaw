"""Restart the workbench against temporary SQLite state. No external requests."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from backend import api, auth, delivery_guard, task_progress


def job(n):
    return dict(job_id=str(n), url=f"https://www.zhipin.com/job_detail/{n}.html",
                company=f"公司{n}", title=f"测试岗位{n}", score=90, location="北京",
                match_input={"description": "测试描述"}, _ai_message="你好")


def record(n, status="pending"):
    item = job(n)
    return dict(job_url=item["url"], job_title=item["title"], company=item["company"],
                score=item["score"], status=status, match_input=item["match_input"])


class ProgressTests(unittest.TestCase):
    def setUp(self):
        auth.ROOT.mkdir(exist_ok=True, parents=True)
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=auth.ROOT))
        self.enterContext(patch.object(auth, "ROOT", Path(directory)))
        self.reload()
        self.browser = Mock()
        self.browser.boss_page_blank.return_value = False
        self.worker = Mock(browser=self.browser, search_config={}, last_skip_reason="", dry_run=False)
        self.worker.boss_logged_in.return_value = True
        self.worker.prepare_apply_queue.side_effect = lambda jobs, limit: jobs
        self.worker.apply_job.return_value = "dry_run"
        self.enterContext(patch.object(api, "JobApplier", return_value=self.worker))
        self.enterContext(patch.object(api, "Browser", return_value=self.browser))
        self.enterContext(patch.object(api, "Database"))
        filters = self.enterContext(patch.object(api, "JobFilter")).return_value
        filters.filter_jobs.side_effect = lambda jobs: jobs
        filters.is_valid_job.return_value = (True, "")
        self.enterContext(patch.object(api.asyncio, "sleep", new=AsyncMock()))
        self.enterContext(patch.object(api, "wait_for_next_platform_apply", return_value=True))

    def reload(self, user="alice"):
        scope = api.Workspace(user)
        self.addCleanup(api._current.reset, api._current.set(scope))
        api.init_db()
        self.state = scope.state
        return api.build_runtime_stats()

    def start(self, **options):
        async def execute():
            self.state["boss_profile_candidate"] = True
            await api.start_task(api.TaskConfig(platform="boss", **options))
            await self.state["current_task"]
        asyncio.run(execute())

    def resume(self, key):
        async def execute():
            self.state["boss_profile_candidate"] = True
            await api.restart_last_task(api.ResumeRequest(resume_key=key))
            await self.state["current_task"]
        asyncio.run(execute())

    def test_keyword_and_page_recovery_skips_only_committed_pages_and_reuses_batch(self):
        seen = []
        def search(page):
            seen.append((self.worker.search_config["keywords"], page))
            if len(seen) == 3:
                raise RuntimeError("offline")
            return [] if len(seen) == 2 else [job(1), job(len(seen))]
        self.worker.search_jobs.side_effect = search
        self.start(keywords="产品,设计", city="上海", max_pages=2, review_first=True)
        batch = self.state["last_review_session_id"]
        self.assertEqual(seen, [("产品", 1), ("产品", 2), ("设计", 1)])
        self.assertNotIn("task_progress", self.reload("bob"))
        restored = self.reload()
        self.assertFalse(restored["task_running"])
        self.assertEqual(restored["task_phase"], "interrupted")
        self.assertTrue(restored["interrupted_task_resumable"])
        self.assertFalse(self.state["boss_profile_candidate"])
        progress = restored["task_progress"]
        self.assertEqual(progress["city"], "上海")
        self.assertEqual((progress["keyword"], progress["page"], progress["completed_pages"]), ("设计", 1, 2))
        self.assertEqual(progress["saved_count"], 1)
        self.assertNotIn("测试描述", str(progress))
        self.assertEqual(self.browser.init_driver.call_count, 1)
        with self.assertRaises(api.HTTPException) as stale:
            self.resume("stale")
        self.assertEqual(stale.exception.status_code, 409)
        self.resume(progress["resume_key"])
        self.assertEqual(seen[3:], [("设计", 1), ("设计", 2)])
        self.assertEqual(len(api.get_records_by_session_and_status(batch, "pending")), 3)
        self.assertEqual(self.state["task_phase"], "review_pending")
        self.worker.apply_job.assert_not_called()
        self.assertNotIn("task_progress", self.reload())

    def test_direct_resume_only_processes_untouched_saved_rows(self):
        cfg = api.load_config()
        cfg["apply"]["require_confirmation"] = False
        cfg["search"]["boss_review_first"] = False
        api.save_config(cfg)
        api.save_apply_records([record(11)], "different_session")
        self.worker.search_jobs.return_value = [job(1), job(2), job(3)]
        self.worker.apply_job.side_effect = ["success", RuntimeError("offline"), "success"]
        self.start(keywords="测试", max_pages=1, review_first=False, dry_run=False)
        batch = self.state["last_review_session_id"]
        progress = self.reload()["task_progress"]
        self.assertEqual((progress["mode"], progress["stage"], progress["remaining"]), ("direct", "delivery", 1))
        self.assertEqual(len(api.get_records_by_session_and_status(batch, "unconfirmed")), 1)
        self.resume(progress["resume_key"])
        self.worker.search_jobs.assert_called_once()
        ids = [call.args[0]["job_id"] for call in self.worker.apply_job.call_args_list]
        self.assertCountEqual(ids, ["1", "2", "3"])
        self.assertEqual(len(api.get_records_by_session_and_status(batch, "success")), 2)
        self.assertEqual(len(api.get_records_by_session_and_status("different_session", "pending")), 1)
        self.assertNotIn("task_progress", self.reload())

    def test_hard_exit_during_approved_job_quarantines_only_uncertain_row(self):
        cfg = api.TaskConfig(keywords="", run_approved_only=True, dry_run=False)
        progress = api.new_boss_progress(cfg, "selected_test", api.ensure_apply_defaults(api.load_config()))
        api.save_apply_records([record(1,"approved"), record(2,"approved")], progress.session_id)
        with closing(api.get_db()) as db, db:
            progress.save(db)
            delivery_guard.begin(db, 1, progress.session_id)
        stats = self.reload()
        self.assertEqual(stats["task_progress"]["remaining"], 1)
        self.assertIn("待核实", stats["task_message"])
        self.worker.apply_job.assert_not_called()
        self.worker.apply_job.return_value = "success"
        self.resume(stats["task_progress"]["resume_key"])
        self.worker.apply_job.assert_called_once()
        self.assertEqual(self.worker.apply_job.call_args.args[0]["job_id"], "2")
        self.worker.search_jobs.assert_not_called()
        self.assertEqual(api.get_records_by_session_and_status("selected_test","unconfirmed")[0]["id"], 1)

    def test_page_insert_and_cursor_rollback_together(self):
        cfg = api.TaskConfig(keywords="产品", review_first=True)
        progress = api.new_boss_progress(cfg, None, api.load_config())
        with closing(api.get_db()) as db, db:
            progress.save(db)
        with patch.object(api.BossProgress, "save", side_effect=sqlite3.OperationalError("offline")):
            with self.assertRaises(sqlite3.OperationalError):
                api.save_apply_records([record(1)], progress.session_id, progress=progress)
        self.assertEqual(progress.completed_pages, 0)
        self.assertEqual(self.reload()["task_progress"]["saved_count"], 0)

    def test_changed_settings_cannot_mix_pages_and_stop_discards_recovery(self):
        self.worker.search_jobs.side_effect = [[job(1)], RuntimeError("offline")]
        self.start(keywords="产品", max_pages=2, review_first=True)
        key = self.reload()["task_progress"]["resume_key"]
        cfg = api.load_config()
        cfg["filter"]["salary_range"]["min"] = 10000
        api.save_config(cfg)
        with self.assertRaises(api.HTTPException) as conflict:
            self.resume(key)
        self.assertEqual(conflict.exception.status_code, 409)
        asyncio.run(api.stop_task())
        self.assertFalse(self.reload()["interrupted_task_resumable"])
        self.assertEqual(api.get_pending_review_count(), 1)

    def test_bad_checkpoint_never_starts_a_task(self):
        with closing(api.get_db()) as db, db:
            db.execute("INSERT INTO app_meta(key,value) VALUES(?,?)", (task_progress._KEY,"{"))
        self.assertFalse(self.reload()["interrupted_task_resumable"])
        self.browser.init_driver.assert_not_called()

    def test_stop_during_send_cannot_launch_a_second_worker(self):
        started, release = threading.Event(), threading.Event()
        def pending_send(job):
            started.set()
            release.wait(4)
            return "success"
        self.worker.apply_job.side_effect = pending_send
        api.save_apply_records([record(1, "approved"), record(2, "approved")], "selected_test")

        async def exercise():
            self.state["boss_profile_candidate"] = True
            api.queue_task(api.TaskConfig(keywords="", platform="boss", run_approved_only=True), "selected_test")
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                await api.stop_task()
                with self.assertRaises(api.HTTPException):
                    api.require_idle()
            finally:
                release.set()
            await self.state["delivery_cleanup"]
            api.require_idle()
        asyncio.run(exercise())
        self.worker.apply_job.assert_called_once()
        self.assertFalse(self.reload()["interrupted_task_resumable"])
        self.assertEqual(len(api.get_records_by_session_and_status("selected_test", "unconfirmed")), 1)
        self.assertEqual(len(api.get_records_by_session_and_status("selected_test", "approved")), 1)

    def test_switching_to_simulation_survives_reboot_and_a_later_setting_change(self):
        cfg = api.TaskConfig(keywords="", run_approved_only=True)
        api.save_apply_records([record(1, "approved")], "selected_test")
        progress = api.new_boss_progress(cfg, "selected_test", api.load_config())
        self.state.update(task_running=True, boss_progress=progress, last_task_config=cfg.model_dump())
        prefs = asyncio.run(api.get_config())
        prefs["apply"]["dry_run"] = True
        asyncio.run(api.update_config(api.ConfigUpdate(config=prefs)))
        self.assertTrue(self.reload()["task_progress"]["dry_run"])
        prefs = asyncio.run(api.get_config())
        prefs["apply"]["dry_run"] = False
        asyncio.run(api.update_config(api.ConfigUpdate(config=prefs)))
        restored = self.reload()["task_progress"]
        self.assertTrue(restored["dry_run"])
        self.resume(restored["resume_key"])
        self.assertTrue(self.worker.dry_run)
        self.assertEqual(len(api.get_records_by_session_and_status("selected_test","dry_run")), 1)
