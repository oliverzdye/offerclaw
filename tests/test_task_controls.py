"""Task-control races, without starting a browser, server, or real job."""
import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import httpx

from backend import api, auth, task_progress


class TaskControls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(api, "external_slot", False))
        self.enterContext(patch.object(api, "private_slot", None))
        self.enterContext(patch.object(api, "workspaces", {}))
        self.enterContext(patch.object(auth, "identify", return_value=("local", "test@example.org")))

        async def wait_for_stop(config, batch):
            await asyncio.Event().wait()

        self.enterContext(patch.object(api, "run_apply_task", wait_for_stop))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://testserver"))
        self.idle = await self.key()
        self.space = api.workspaces["local"]
        self.state = self.space.state
        self.addCleanup(api._current.reset, api._current.set(self.space))

    async def key(self):
        return (await self.client.get("/api/stats")).raise_for_status().json()["task_key"]

    async def control(self, action, key, body=None, expected=200):
        response = await self.client.post("/api/task/" + action, json=body, headers={"X-Mistfold-Task": key})
        self.assertEqual(response.status_code, expected, response.text)
        if expected == 200:
            self.assertTrue(response.json()["success"])

    async def start(self, platform="liepin"):
        previous = await self.key()
        await self.control("start", previous, {"platform": platform, "keywords": "设计", "dry_run": True})
        current = await self.key()
        self.assertNotEqual(current, previous)
        return current

    async def interrupt(self):
        task = self.state["current_task"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.state.update(current_task=None, task_running=False, task_phase="interrupted",
                          interrupted_task_resumable=True)

    async def test_old_controls_leave_active_task_and_checkpoint_untouched(self):
        first = await self.start()
        await self.control("stop", first)
        second = await self.start("boss")
        task = self.state["current_task"]
        await self.control("pause", first, expected=409)
        self.assertFalse(self.state["task_paused"])
        await self.control("pause", second)
        await self.control("resume", first, expected=409)
        self.assertTrue(self.state["task_paused"])
        await self.control("resume", second)
        self.state.update(waiting_for_login=True, task_phase="waiting_boss_login")
        await self.control("confirm-login", first, expected=409)
        self.assertTrue(self.state["waiting_for_login"])
        await self.control("confirm-login", second)
        self.assertTrue(self.state["login_confirmed"])
        await self.control("stop", first, expected=409)
        self.assertFalse(task.done())
        self.assertEqual(await self.key(), second)
        with closing(api.get_db()) as db:
            self.assertIsNotNone(task_progress.load(db))
        await self.control("stop", second)
        self.assertTrue(task.cancelled())
        with closing(api.get_db()) as db:
            self.assertIsNone(task_progress.load(db))

    async def test_delayed_stop_does_not_erase_an_interruption_or_target_a_later_lp_run(self):
        first = await self.start()
        await self.interrupt()
        await self.control("stop", first, expected=409)
        await self.control("restart-last", first)
        second = await self.key()
        self.assertNotEqual(first, second)
        await self.interrupt()
        await self.control("stop", first, {"resume_key": None}, 409)
        await self.control("restart-last", first, expected=409)
        await self.control("start", self.idle, {"platform": "liepin", "keywords": "设计"}, 409)
        self.assertTrue(self.state["interrupted_task_resumable"])
        await self.control("stop", second, {"resume_key": None})
        self.assertFalse(self.state["interrupted_task_resumable"])

    async def test_stale_batch_confirmation_cannot_replace_new_saved_progress(self):
        await self.start("boss")
        await self.interrupt()
        current = await self.key()
        with closing(api.get_db()) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title, company, job_url, status)
                            VALUES('设计','测试','https://www.liepin.com/job/1.shtml',?)""",
                           [("pending",), ("failed",)])
        for url, ids in (("review/decision", [1]), ("records/retry", [2])):
            result = await self.client.post("/api/" + url, json={"record_ids": ids},
                                            headers={"X-Mistfold-Task": self.idle})
            self.assertEqual(result.status_code, 409)
        self.assertEqual(await self.key(), current)
        with closing(api.get_db()) as db:
            self.assertIsNotNone(task_progress.load(db))
            self.assertEqual([r[0] for r in db.execute("SELECT status FROM apply_records ORDER BY id")],
                             ["pending", "failed"])

    async def test_slow_window_close_reserves_only_the_stopping_workspace(self):
        await self.check_slow_close(interrupted=False)

    async def test_closing_a_kept_window_cannot_overwrite_a_new_task(self):
        await self.check_slow_close(interrupted=True)

    async def check_slow_close(self, *, interrupted):
        entered, release = threading.Event(), threading.Event()

        def close_window():
            entered.set()
            release.wait(4)

        key = await self.start()
        window = Mock()
        window.close.side_effect = close_window
        if interrupted:
            await self.interrupt()
            self.state["liepin_window"] = {"browser": window}
        else:
            self.state["current_browser"] = window
        stopping = asyncio.create_task(self.control("stop", key, {"resume_key": None} if interrupted else None))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.assertFalse(stopping.done())
            latest = await self.key()
            await self.control("start", latest, {"platform": "liepin", "keywords": "设计"}, 409)
            await self.control("stop", latest, expected=409)
            with self.assertRaises(api.HTTPException) as conflict:
                api.require_idle()
            self.assertEqual(conflict.exception.status_code, 409)
            with patch.object(auth, "identify", return_value=("other", "other@example.org")):
                other_key = await self.start()
                await self.control("stop", other_key)
        finally:
            release.set()
            await stopping
        window.close.assert_called_once()
        api.require_idle()
        key = await self.start()
        self.assertEqual(self.state["task_phase"], "starting")
        await self.control("stop", key)
