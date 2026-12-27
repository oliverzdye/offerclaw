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

    def test_cloud_slot_keeps_web_defaults_and_never_launches_tasks(self):
        root = auth.ROOT
        (root / "config").mkdir()
        with patch.object(api, "BASE_DIR", root), patch.object(api, "external_slot", True), \
                patch.object(api, "queue_task") as launch:
            cfg = self.client.get("/api/config").json()
            self.assertTrue(cfg["apply"]["require_confirmation"])
            self.assertEqual(cfg["filter"]["salary_range"], {"min": 0, "max": 0})
            self.assertEqual(cfg["filter"]["keywords"]["required"], [])
            self.client.patch("/api/config", json={"config": {"apply": {"min_score": 51}}}).raise_for_status()
            self.assertEqual(self.client.get("/api/config").json()["apply"]["min_score"], 51)
            for path in ("task/start", "task/restart-last", "task/resume", "task/confirm-login",
                         "boss/check", "records/retry", "review/decision", "records/1/confirm-delivery"):
                with self.subTest(path=path):
                    self.assertEqual(self.client.post("/api/" + path, json={}).status_code, 403)
            self.assertEqual(self.client.put("/api/records/1/description", json={"description": "draft"}).status_code, 403)
            launch.assert_not_called()

    def test_stale_local_tab_cannot_read_mutate_or_log_out_another_account(self):
        self.register("first@example.org")
        first = self.client.get("/api/auth/me").headers["x-mistfold-session"]
        self.assertRegex(first, "^[0-9a-f]{32}$")
        self.assertNotEqual(first, self.client.cookies[auth.COOKIE])
        self.register("second@example.org")
        second = self.client.get("/api/auth/me").headers["x-mistfold-session"]
        self.assertNotEqual(first, second)
        headers = {"X-Mistfold-View": first}
        for url in ("auth/me", "stats", "config", "records", "review/pending"):
            self.assertEqual(self.client.get("/api/" + url, headers=headers).status_code, 401)
        update = {"config": {"apply": {"greeting": "old draft"}}}
        self.assertEqual(self.client.patch("/api/config", headers=headers, json=update).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 401)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/logs", headers={"origin":"http://testserver"},
                                               subprotocols=["mistfold." + first]):
                pass
        current = {"X-Mistfold-View": second}
        self.assertNotIn("old draft", self.client.get("/api/config", headers=current).text)
        self.assertEqual(self.client.get("/api/auth/me", headers=current).json()["email"], "second@example.org")
        with self.client.websocket_connect("/ws/logs", headers={"origin":"http://testserver"},
                                           subprotocols=["mistfold." + second]) as socket:
            self.assertEqual(socket.accepted_subprotocol, "mistfold." + second)
            socket.send_text("ping")
            self.assertEqual(socket.receive_text(), "pong")

    def test_missing_resume_does_not_block_replacement_or_leak_failed_uploads(self):
        space = self.register("resume@example.org")
        url = "/api/resume/upload"
        filename = "测试简历" * 20 + ".pdf"
        files = {"file": (filename, b"offline")}
        first = self.client.post(url, files=files).json()["resume_file"]
        self.assertLessEqual(len(first.encode()), 255)
        (space.resumes / first).unlink()
        self.assertEqual(self.client.get("/api/config").json()["apply"]["resume_file"], "")
        with patch.object(api, "save_config", side_effect=api.HTTPException(400, "保存失败")):
            self.assertEqual(self.client.post(url, files=files).status_code, 400)
        self.assertEqual(list(space.resumes.iterdir()), [])
        second = self.client.post(url, files=files).json()["resume_file"]
        self.assertTrue((space.resumes / second).is_file())
        config = self.client.get("/api/config").json()
        self.assertEqual(config["apply"]["resume_file"], second)
        config["apply"]["resume_file"] = first
        self.assertEqual(self.client.put("/api/config", json={"config":config}).status_code, 400)
        self.assertEqual(self.client.get("/api/config").json()["apply"]["resume_file"], second)

    def test_private_slot_rejects_misrouted_requests_and_stale_writes(self):
        with patch.object(api, "BASE_DIR", auth.ROOT), patch.object(api, "external_slot", True), \
                patch.object(api, "private_slot", "2"):
            headers = {"X-Mistfold-Account": "2", "X-Mistfold-Session": "current"}
            for account in ("", "1", "3"):
                response = self.client.get("/api/config", headers={"X-Mistfold-Account": account})
                self.assertEqual(response.status_code, 401)
            for view in ("", "stale"):
                response = self.client.patch("/api/config", headers={**headers, "X-Mistfold-View": view})
                self.assertEqual(response.status_code, 401)
            self.assertEqual(api.workspaces, {})
            self.client.get("/api/config", headers=headers).raise_for_status()
            response = self.client.post("/api/task/start", headers={**headers, "X-Mistfold-View": "current"})
            self.assertEqual(response.status_code, 403)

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

    def test_rescore_keeps_application_state_and_private_inputs(self):
        from src.job_filter import JobFilter
        from test_matching import docx
        space = self.register("match@example.org")
        token = api._current.set(space)
        try:
            cfg = api.load_config()
            cfg["search"]["keywords"] = "AI产品"
            row = {"title":"AI产品经理", "job_title":"AI产品经理", "company":"测试公司",
                   "message":"保留招呼语", "job_url":"https://www.liepin.com/a/234.shtml"}
            JobFilter(cfg).score_job(row)
            api.save_apply_records([row, dict(row, job_title="其他职位", score=45, status="approved",
                                             job_url="https://www.liepin.com/a/235.shtml")])
        finally:
            api._current.reset(token)
        def pending():
            return self.client.get("/api/review/pending").json()["records"][0]
        self.assertEqual(pending()["match"]["ceiling"], 75)
        url = "/api/records/1/description"
        jd = "搭建金融智能体项目并完成私有流程"
        self.client.put(url, json={"description":jd}).raise_for_status()
        self.assertEqual(self.client.get(url).json()["description"], jd)
        self.client.post("/api/resume/upload", files={"file":("a.docx",docx("个人身份信息，负责AI金融智能体项目"))}).raise_for_status()
        scored = pending()
        self.assertEqual(scored["match"]["ceiling"], 100)
        self.assertEqual(scored["message"], "保留招呼语")
        self.assertNotIn("match_input", scored)
        self.assertNotIn("个人身份信息", str(scored))
        self.assertNotIn(jd, str(scored))
        self.assertIn("项目经历", str(scored))
        cfg = self.client.get("/api/config").json()
        cfg["filter"]["keywords"]["required"] = ["新能源"]
        cfg["apply"]["min_score"] = 65
        self.client.put("/api/config", json={"config":cfg}).raise_for_status()
        self.assertLess(pending()["score"], scored["score"])
        self.assertEqual(pending()["match"]["threshold"], 65)
        self.assertEqual(self.client.put("/api/records/2/description",json={"description":jd}).status_code,409)
        self.assertEqual(self.client.get("/api/records/2").json()["score"],45)
        self.assertEqual(self.client.get("/api/records/2").json()["status"],"approved")
        self.register("other-match@example.org")
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.put(url,json={"description":jd}).status_code,409)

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

    def test_approved_liepin_jobs_wait_for_login_before_delivery(self):
        import threading
        from unittest.mock import Mock

        space = self.seed()
        browser = Mock()
        waiting = threading.Event()
        applier = Mock()
        applier.liepin_logged_in.return_value = False
        applier.prepare_liepin_job.return_value = False

        async def observe(message):
            if '"login_required"' in message:
                waiting.set()

        with patch.object(api, "Browser", return_value=browser), \
             patch.object(api, "JobApplier", return_value=applier), \
             patch.object(api, "validate_record_against_runtime_filters", return_value=(True, "")), \
             patch.object(space.manager, "broadcast", side_effect=observe):
            response = self.client.post("/api/review/decision", json={"record_ids": [3]})
            response.raise_for_status()
            try:
                self.assertTrue(waiting.wait(3))
                self.assertTrue(self.client.get("/api/stats").json()["waiting_for_login"])
                self.assertEqual(self.client.get("/api/stats").json()["task_message"], "请在浏览器中登录 LP")
                self.assertEqual(space.state["phase_after_login"], "applying_approved")
                browser.open_liepin_login.assert_called_once()
                browser.open_url.assert_not_called()
                applier.apply_job.assert_not_called()
                self.assertTrue(self.client.post("/api/task/confirm-login").json()["success"])
                self.assertEqual(space.state["task_phase"], "applying_approved")
            finally:
                self.client.post("/api/task/stop").raise_for_status()
            self.assertFalse(space.state["waiting_for_login"])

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

    def test_liepin_blank_search_stops_without_advancing_or_submitting(self):
        import threading
        from unittest.mock import Mock
        from urllib.parse import parse_qs, urlsplit
        from src.liepin import LiepinSearchUnavailable

        space = self.register("search@example.org")
        browser = Mock()
        applier = Mock(search_config={})
        applier.liepin_logged_in.return_value = True
        applier.search_jobs.side_effect = LiepinSearchUnavailable()
        done = threading.Event()

        async def observe(message):
            if space.state["task_phase"] == "interrupted":
                done.set()

        with (
            patch.object(api, "Browser", return_value=browser),
            patch.object(api, "JobApplier", return_value=applier),
            patch.object(space.manager, "broadcast", side_effect=observe),
        ):
            self.client.post("/api/task/start", json={
                "keywords": "AI产品、产品经理", "city": "北京", "platform": "liepin",
                "dry_run": True, "max_pages": 5,
            }).raise_for_status()
            self.assertTrue(done.wait(3))
            stats = self.client.get("/api/stats").json()
            self.assertTrue(stats["interrupted_task_resumable"])
            self.assertFalse(stats["task_running"])
            url = urlsplit(stats["manual_search_url"])
            self.assertEqual(url.hostname, "www.liepin.com")
            self.assertEqual(parse_qs(url.query), {"key": ["AI产品"], "city": ["010"], "dq": ["010"], "currentPage": ["0"]})
            applier.search_jobs.assert_called_once_with(1)
            browser.open_liepin_login.assert_not_called()
            browser.save_cookies.assert_not_called()
            applier.apply_job.assert_not_called()
            browser.close.assert_called_once()
            self.assertNotIn("暂无职位", self.client.get("/api/task/status").text)

    def test_liepin_verification_keeps_and_reuses_visible_window(self):
        import threading
        from unittest.mock import Mock

        space = self.register("lpverify@example.org")
        browser = Mock()
        browser.user_data_dir = str(space.root / "liepin_search_profile")
        browser.is_session_alive.return_value = True
        applier = Mock(search_config={})
        applier.liepin_logged_in.return_value = True
        applier.search_jobs.side_effect = [
            RuntimeError("LP 要求安全验证，请在浏览器中完成验证"),
            [],
        ]
        interrupted, done = threading.Event(), threading.Event()

        async def observe(message):
            if not space.state["task_running"] and space.state["task_phase"] == "interrupted":
                interrupted.set()
            if not space.state["task_running"] and space.state["task_phase"] in {"completed", "review_pending"}:
                done.set()

        with (
            patch.object(api, "Browser", return_value=browser) as browser_cls,
            patch.object(api, "JobApplier", return_value=applier),
            patch.object(space.manager, "broadcast", side_effect=observe),
        ):
            self.client.post("/api/task/start", json={
                "keywords": "AI产品", "city": "北京", "platform": "liepin",
                "dry_run": True, "max_pages": 1,
            }).raise_for_status()
            self.assertTrue(interrupted.wait(3))
            config = browser_cls.call_args.args[0]
            self.assertFalse(config["browser"]["headless"])
            self.assertTrue(config["browser"]["user_data_dir"].endswith("liepin_search_profile"))
            self.assertIsNotNone(space.state["liepin_window"])
            browser.close.assert_not_called()

            self.client.post("/api/task/restart-last").raise_for_status()
            self.assertTrue(done.wait(4))
            self.assertEqual(browser_cls.call_count, 1)
            self.assertIn("正在使用已打开的 LP 窗口", [entry["message"] for entry in space.state["logs"]])
            browser.close.assert_called_once()
            self.assertIsNone(space.state["liepin_window"])

    def test_liepin_interrupted_delivery_keeps_approval_without_opening_login(self):
        import threading
        from unittest.mock import Mock

        space = self.seed()
        applier = Mock()
        applier.prepare_liepin_job.side_effect = api.LiepinDeliveryPaused(api.LiepinDeliveryPaused.PAGE)
        done = threading.Event()

        async def observe(message):
            if space.state["task_phase"] == "interrupted":
                done.set()

        with (
            patch.object(api, "Browser") as browser,
            patch.object(api, "JobApplier", return_value=applier),
            patch.object(api, "validate_record_against_runtime_filters", return_value=(True, "")),
            patch.object(space.manager, "broadcast", side_effect=observe),
        ):
            self.client.post("/api/review/decision", json={"record_ids": [3]}).raise_for_status()
            self.assertTrue(done.wait(3))
            self.assertFalse(browser.call_args.args[0]["browser"]["headless"])
            browser.assert_called_once()
            browser.return_value.open_liepin_login.assert_not_called()
            applier.apply_job.assert_not_called()
            self.assertEqual(self.client.get("/api/records/3").json()["status"], "approved")
            stats = self.client.get("/api/stats").json()
            self.assertTrue(stats["interrupted_task_resumable"])
            self.assertEqual(stats["task_message"], api.LiepinDeliveryPaused.PAGE)

    def test_liepin_manual_confirmation_requires_a_fresh_background_check(self):
        import threading
        from unittest.mock import Mock

        space = self.seed()
        applier = Mock()
        applier.prepare_liepin_job.return_value = False
        waiting, done = threading.Event(), threading.Event()

        async def observe(message):
            if '"login_required"' in message:
                waiting.set()
            if space.state["task_phase"] == "interrupted":
                done.set()

        with (
            patch.object(api, "Browser") as browser,
            patch.object(api, "JobApplier", return_value=applier),
            patch.object(api, "validate_record_against_runtime_filters", return_value=(True, "")),
            patch.object(space.manager, "broadcast", side_effect=observe),
        ):
            self.client.post("/api/review/decision", json={"record_ids": [3]}).raise_for_status()
            self.assertTrue(waiting.wait(3))
            self.client.post("/api/task/confirm-login").raise_for_status()
            self.assertTrue(done.wait(4))
            modes = [call.args[0]["browser"] for call in browser.call_args_list]
            self.assertEqual([cfg["headless"] for cfg in modes], [False, False, False])
            self.assertEqual(len({cfg["user_data_dir"] for cfg in modes}), 1)
            browser.return_value.open_liepin_login.assert_called_once()
            self.assertEqual(applier.prepare_liepin_job.call_count, 2)
            applier.apply_job.assert_not_called()
            self.assertEqual(self.client.get("/api/records/3").json()["status"], "approved")

    def test_liepin_chat_timeout_is_actionable_and_retry_is_scoped_to_that_record(self):
        space = self.seed()
        with closing(sqlite3.connect(space.records)) as db, db:
            db.execute("UPDATE apply_records SET status='failed',error_message=? WHERE id=3",
                       (api.CHAT_NOT_READY,))
            db.execute("UPDATE apply_records SET status='failed',error_message=? WHERE id=1",
                       ("raw diagnostic",))
        detail = self.client.get("/api/records/3").json()
        self.assertNotIn("error_message", detail)
        self.assertIn("程序未发送简历", detail["failure_hint"])
        self.assertIn("LP", detail["failure_hint"])
        self.assertNotIn("猎聘", detail["failure_hint"])
        self.assertNotIn("failure_hint", self.client.get("/api/records/1").json())
        self.assertNotIn("raw diagnostic", api.delivery_failure_message(
            "liepin", "示例公司", "测试职位", "raw diagnostic"))
        with patch.object(api, "queue_task"):
            self.client.post("/api/records/retry", json={"record_ids":[3]}).raise_for_status()
        with closing(sqlite3.connect(space.records)) as db:
            self.assertEqual(db.execute("SELECT status,error_message FROM apply_records WHERE id=3").fetchone(),
                             ("approved", api.CHAT_NOT_READY))
        self.assertNotIn("failure_hint", self.client.get("/api/records/3").json())
