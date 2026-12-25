import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import api, auth


class Accounts(unittest.TestCase):
    def setUp(self):
        auth.ROOT.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=auth.ROOT)
        self.addCleanup(tmp.cleanup)
        for obj, name, value in [(auth, "ROOT", Path(tmp.name)), (api, "workspaces", {}), (auth, "attempts", {})]:
            mock = patch.object(obj, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.client = self.enterContext(TestClient(api.app))

    def register(self, email):
        response = self.client.post("/api/auth/register", json={"email": email, "password": "example-password"})
        self.assertEqual(response.status_code, 200, response.text)
        token = self.client.cookies[auth.COOKIE]
        self.client.get("/api/stats").raise_for_status()
        return api.workspaces[auth.identify(token)[0]]

    def test_auth(self):
        for path in ("config", "stats", "records", "review/pending", "task/status", "metrics/automation"):
            self.assertEqual(self.client.get("/api/" + path).status_code, 401)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/logs", headers={"origin": "http://testserver"}):
                pass
        self.register("One@example.org")
        token = self.client.cookies[auth.COOKIE]
        self.assertEqual(self.client.post("/api/auth/logout", headers={"origin":"https://other.invalid"}).status_code, 401)
        self.client.post("/api/auth/logout").raise_for_status()
        self.assertIsNone(auth.identify(token))
        data = {"email": "one@example.org", "password": "example-password"}
        self.assertEqual(self.client.post("/api/auth/register", json=data).status_code, 409)
        self.assertEqual(self.client.post("/api/auth/login", json={**data, "password": "incorrect"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json=data).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").json()["email"], data["email"])

    def test_isolation(self):
        a = self.register("a@example.org")
        first = self.client.cookies[auth.COOKIE]
        result = self.client.post("/api/resume/upload", files={"file": ("private.pdf", b"test")})
        resume = result.json()["resume_file"]
        config = self.client.get("/api/config").json()
        config["apply"]["greeting"] = "private greeting"
        self.client.put("/api/config", json={"config": config}).raise_for_status()
        a.state["task_message"] = "private task"
        with closing(sqlite3.connect(a.records)) as db, db:
            db.execute("INSERT INTO apply_records(job_title,company) VALUES('private job','private company')")
        self.assertIn("private job", self.client.get("/api/records/1").text)
        with self.client.websocket_connect("/ws/logs", headers={"origin":"http://testserver"}) as socket:
            socket.send_text("ping")
            self.assertEqual(socket.receive_text(), "pong")
            self.assertEqual(len(a.manager.active_connections), 1)
            self.client.cookies.clear()
            b = self.register("b@example.org")
            self.assertNotEqual(a.jobs, b.jobs)
            self.assertEqual(len(b.manager.active_connections), 0)
            self.assertNotIn("private", self.client.get("/api/stats").text)
            self.assertNotIn("private", self.client.get("/api/config").text)
            self.assertEqual(self.client.get("/api/records/1").status_code, 404)
            self.assertEqual(self.client.get("/api/records").json()["total"], 0)
            config["apply"]["resume_file"] = resume
            self.assertEqual(self.client.put("/api/config", json={"config": config}).status_code, 400)
            self.client.cookies.clear()
            self.client.cookies.set(auth.COOKIE, first)
            self.assertIn("private greeting", self.client.get("/api/config").text)

    def seed(self):
        space = self.register("review@example.org")
        with closing(sqlite3.connect(space.records)) as db, db:
            db.executemany("""INSERT INTO apply_records(job_title,company,status,session_id,job_url,source)
                           VALUES('测试职位','测试公司',?,?,?,'crawler')""", [
                ("pending", "review_a", "https://www.zhipin.com/job_detail/1.html"),
                ("approved", "review_a", "https://www.zhipin.com/job_detail/2.html"),
                ("pending", "review_b", "https://www.liepin.com/job/3.shtml"),
                ("success", "review_a", "https://www.zhipin.com/job_detail/4.html"),
            ])
        return space

    def test_selection_is_exact_and_restart_preserves_success(self):
        space = self.seed()
        space.ready = False
        self.assertEqual(self.client.get("/api/records/4").json()["status"], "success")
        self.assertEqual(self.client.get("/api/review/pending").json()["total"], 2)
        with patch.object(api, "queue_task") as queue:
            url = "/api/review/decision"
            decision = {"decision": "approved", "record_ids": [1, 3]}
            self.assertEqual(self.client.post(url, json=decision).status_code, 400)
            queue.assert_not_called()
            decision["record_ids"] = [1]
            self.client.post(url, json=decision).raise_for_status()
            batch = queue.call_args.args[1]
            with closing(sqlite3.connect(space.records)) as db:
                rows = db.execute("SELECT id FROM apply_records WHERE session_id=?", (batch,)).fetchall()
            self.assertEqual(rows, [(1,)])
            self.assertEqual(self.client.post(url, json=decision).status_code, 409)
            queue.assert_called_once()
            self.assertEqual(self.client.get("/api/stats").json()["pending_review_count"], 1)

    def test_busy_or_changed_mode_does_not_mutate_records(self):
        space = self.seed()
        with patch.object(api, "queue_task") as queue:
            space.state["task_running"] = True
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[2]}).status_code, 409)
            space.state["task_running"] = False
            with closing(sqlite3.connect(space.records)) as db:
                self.assertEqual(db.execute("SELECT session_id FROM apply_records WHERE id=2").fetchone()[0], "review_a")
            self.assertEqual(self.client.post("/api/records/retry", json={"record_ids":[2], "dry_run":True}).status_code, 409)
            self.assertEqual(self.client.post("/api/task/start", json={"keywords":" ， "}).status_code, 400)
            self.assertEqual(self.client.post("/api/task/restart-last").status_code, 409)
            queue.assert_not_called()

    def test_preset_updates_keep_resume_and_dry_run(self):
        self.register("jobs@example.org")
        cfg = self.client.get("/api/config").json()
        self.assertTrue(cfg["apply"]["require_confirmation"])
        cfg["apply"]["dry_run"] = True
        self.client.put("/api/config", json={"config":cfg}).raise_for_status()
        self.client.post("/api/resume/upload", files={"file": ("mine.pdf", b"test")}).raise_for_status()
        preset = {"id":"x","name":"测试","keywords":"开发","city_name":"杭州"}
        self.client.put("/api/config/jobs", json={"job_presets":[preset], "default_job_preset_id":"x"}).raise_for_status()
        saved = self.client.get("/api/config").json()
        self.assertTrue(saved["apply"]["resume_file"].endswith("mine.pdf"))
        with patch.object(api, "queue_task") as queue:
            self.client.post("/api/task/start", json={"keywords":"开发","city":"杭州","job_preset_id":"x","dry_run":False}).raise_for_status()
            self.assertTrue(queue.call_args.args[0].dry_run)

    def test_record_recheck_uses_saved_city_and_preserves_privacy(self):
        space = self.register("city@example.org")
        token = api._current.set(space)
        try:
            cfg = api.load_config()
            cfg["search"]["city_name"] = "北京"
            row = {"job_title": "前端开发", "company":"示例", "location":"上海·浦东",
                   "salary":"20-30K", "score":85,"job_url":"https://www.liepin.com/job/42.shtml",
                   "error_message":"private diagnostic"}
            self.assertEqual(api.save_apply_records([row], "review_test", "crawler_liepin", "上海"), 1)
            stored = api.get_records_by_session_and_status("review_test","pending")[0]
            self.assertTrue(api.validate_record_against_runtime_filters(cfg, stored, 40)[0])
        finally:
            api._current.reset(token)
        for path in ("records", "records/1", "review/pending"):
            self.assertNotIn("private diagnostic", self.client.get("/api/"+path).text)
        self.assertEqual(self.client.put("/api/config", json={"config":{}}).status_code,400)
        self.assertIn("salary_range", self.client.get("/api/config").json()["filter"])

    def test_cancelled_browser_start_releases_late_driver(self):
        import asyncio
        import threading
        from unittest.mock import Mock
        space = self.register("startup@example.org")
        started, release = threading.Event(), threading.Event()
        browser = Mock()

        def start():
            started.set()
            release.wait(3)

        browser.init_driver.side_effect = start

        async def cancel_start():
            token = api._current.set(space)
            try:
                task = asyncio.create_task(api.start_browser({}))
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                with self.assertRaises(api.HTTPException):
                    api.require_idle()
                release.set()
                await space.state["driver_cleanup"]
                api.require_idle()
                browser.close.assert_called_once()
            finally:
                release.set()
                api._current.reset(token)

        with patch.object(api, "Browser", return_value=browser):
            asyncio.run(cancel_start())
