"""Offline workbench with real Chrome. Run with SE_OFFLINE=true PYTHONPATH=. python tests/boss_workbench_smoke.py."""
import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from selenium.webdriver import Chrome
from selenium.webdriver.common.by import By

from backend import api, auth
from boss_search_smoke import HTML
from src import boss_local_state as boss
from src.browser import Browser
from src.job_applier import JobApplier


class BossWorkbenchSmoke(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, SE_OFFLINE="true"))
        self.enterContext(patch.object(api, "external_slot", False))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.space = api.Workspace("local-test")
        self.addCleanup(api._current.reset, api._current.set(self.space))
        api.init_db()
        config = api.load_config()
        config["apply"]["ai"]["enabled"] = False
        api.save_config(config)

        login = root / "login.html"
        jobs = root / "jobs.html"
        transient = root / "transient.html"
        (root / "other.html").write_text("<!doctype html><p>Local document</p>", encoding="utf-8")
        login.write_text(
            '<!doctype html><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
            '<div class="login-form"><a href="jobs.html">完成登录</a>'
            '<a href="about:blank">离开登录页</a></div>'
            '<a href="other.html">查看其他页面</a>', encoding="utf-8")
        jobs.write_text(HTML.replace("MODE", "jobs"), encoding="utf-8")
        # This local page initially looks signed in. Let Chrome process the
        # page's own back navigation normally, just as it would on a real tab.
        transient.write_text(HTML.replace("MODE", "jobs") +
                             "<script>setTimeout(() => history.back(), 1000)</script>", encoding="utf-8")
        self.jobs_url = jobs.as_uri()
        self.returning_entries = set()
        self.entries = []
        get = Chrome.get

        def local_only(driver, url):
            self.entries.append(url)
            self.assertIn(url, (boss.HOME_URL, boss.LOGIN_URL))
            if len(self.entries) == 1:
                self.handle = driver.current_window_handle
                self.initial_url = driver.current_url
            self.assertEqual(driver.current_window_handle, self.handle)
            page = transient if url in self.returning_entries else login
            get(driver, page.as_uri())

        # Keep workbench initialization, tab ownership and page checks intact.
        configure = api.configure_boss_chrome_session

        def headless(config):
            options = configure(config)
            options["headless"] = True
            return options

        self.enterContext(patch.object(api, "configure_boss_chrome_session", headless))
        self.enterContext(patch.object(Chrome, "get", local_only))
        self.enterContext(patch.object(Browser, "random_delay"))
        allowed = {login.as_uri(), self.jobs_url, transient.as_uri(), boss.HOME_URL, boss.LOGIN_URL}
        self.enterContext(patch.object(Browser, "is_boss_url", side_effect=allowed.__contains__))
        self.enterContext(patch("src.browser.ChromeDriverManager.install", side_effect=AssertionError("Offline")))
        self.fetch = self.enterContext(patch.object(
            JobApplier, "_fetch_page_source_via_http", side_effect=AssertionError("No HTTP fallback")))
        self.send = self.enterContext(patch.object(
            JobApplier, "apply_job", side_effect=AssertionError("Review must not submit jobs")))

        self.phases = []
        self.addCleanup(self.close_window)

    def close_window(self):
        window = self.space.state["boss_check"] or self.space.state["current_browser"]
        if window:
            window.close()

    async def start(self, login_action=None):
        async def observe(message):
            payload = json.loads(message)
            if payload["type"] != "stats_update":
                return
            phase = payload["data"]["task_phase"]
            self.phases.append(phase)
            if login_action and phase == "waiting_boss_login" and self.phases.count(phase) == 1:
                driver = self.space.state["current_browser"].driver
                driver.find_element(By.LINK_TEXT, login_action).click()

        self.space.manager.broadcast = observe
        self.plan = api.TaskConfig(
            platform="boss", keywords="产品经理", city="北京", max_pages=1, review_first=True, dry_run=True)
        await api.start_task(self.plan)
        await asyncio.wait_for(self.space.state["current_task"], timeout=45)

    def assert_review_ready(self):
        self.assertIn("waiting_boss_login", self.phases)
        self.assertIn("searching", self.phases)
        self.assertEqual(self.phases[-1], "review_pending")
        driver = self.space.state["boss_check"].driver
        self.assertEqual(driver.window_handles, [self.handle])
        self.assertEqual(driver.current_url, self.jobs_url)
        self.assertEqual(driver.execute_script("return window.steps"),
                         ["open-city", "北京", ["search", "北京", "产品经理"]])
        with closing(api.get_db()) as db:
            rows = db.execute("SELECT job_title, status FROM apply_records ORDER BY job_title")
            self.assertEqual([tuple(row) for row in rows],
                             [("产品经理A", "pending"), ("产品经理B", "pending")])
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_login_continues_to_search_on_same_tab_and_saves_only_fresh_jobs(self):
        asyncio.run(self.start("完成登录"))
        self.assertEqual(len(self.entries), 1)
        self.assert_review_ready()

    def test_initial_signed_in_page_that_goes_back_never_starts_search(self):
        self.returning_entries.add(boss.HOME_URL)
        with patch.object(JobApplier, "search_jobs", side_effect=AssertionError("Transient login")) as search:
            asyncio.run(self.start())
            search.assert_not_called()
        stats = api.build_runtime_stats()
        self.assertEqual(stats["task_phase"], "interrupted")
        self.assertTrue(stats["boss_login_page_lost"])
        self.assertFalse(stats["waiting_for_login"])
        self.assertTrue(stats["interrupted_task_resumable"])
        self.assertEqual(stats["task_progress"]["completed_pages"], 0)
        self.assertEqual(self.entries, [boss.HOME_URL])
        driver = self.space.state["boss_check"].driver
        self.assertEqual(driver.window_handles, [self.handle])
        self.assertTrue(Browser.is_blank_url(self.initial_url))
        self.assertEqual(driver.current_url, self.initial_url)
        self.assertNotIn("searching", self.phases)
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_manual_login_that_goes_back_cannot_reopen_repeatedly(self):
        self.returning_entries.update([boss.HOME_URL, boss.LOGIN_URL])

        async def check(action):
            result = await api.check_boss_session(api.BossCheckPayload(action=action))
            return result["status"]

        async def run():
            await self.start()
            stats = api.build_runtime_stats()
            self.assertTrue(stats["boss_login_page_lost"])
            self.assertFalse(stats["boss_entry_returned"])
            key = stats["task_progress"]["resume_key"]
            driver = self.space.state["boss_check"].driver
            self.assertEqual(driver.current_url, self.initial_url)
            self.assertEqual(await check("manual"), "blank")
            self.assertEqual(driver.current_url, self.initial_url)
            self.assertTrue(api.build_runtime_stats()["boss_entry_returned"])
            with self.assertRaises(api.HTTPException) as repeated:
                await check("manual")
            self.assertEqual(repeated.exception.status_code, 409)
            self.assertEqual(await check("confirm"), "blank")
            self.assertEqual(api.build_runtime_stats()["task_progress"]["resume_key"], key)
            self.assertEqual(driver.window_handles, [self.handle])
            self.assertEqual(driver.current_url, self.initial_url)
            await api.stop_task(api.StopInterruptedRequest(resume_key=key))
            self.assertFalse(api.build_runtime_stats()["interrupted_task_resumable"])
            self.assertEqual(await check("close"), "closed")
            self.assertFalse(api.build_runtime_stats()["boss_session_open"])

        asyncio.run(run())
        self.assertEqual(self.entries, [boss.HOME_URL, boss.LOGIN_URL])
        self.assertNotIn("searching", self.phases)
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_lost_login_needs_explicit_reopen_and_verified_login_before_resume(self):
        async def check(action):
            result = await api.check_boss_session(api.BossCheckPayload(action=action))
            return result["status"]

        async def run():
            await self.start("离开登录页")
            stats = api.build_runtime_stats()
            self.assertEqual(stats["task_phase"], "interrupted")
            self.assertTrue(stats["boss_login_page_lost"])
            self.assertEqual(stats["task_progress"]["completed_pages"], 0)
            request = api.ResumeRequest(resume_key=stats["task_progress"]["resume_key"])
            with self.assertRaises(api.HTTPException) as raised:
                await api.restart_last_task(request)
            self.assertEqual(raised.exception.status_code, 409)
            driver = self.space.state["boss_check"].driver
            self.assertEqual(await check("open"), "blank")
            self.assertEqual(driver.current_url, "about:blank")
            self.assertEqual(len(self.entries), 1)
            self.assertEqual(await check("manual"), "login_required")
            self.assertEqual(await check("confirm"), "login_required")
            self.assertNotIn("searching", self.phases)
            driver.find_element(By.LINK_TEXT, "完成登录").click()
            self.assertEqual(await check("confirm"), "ready")
            self.assertFalse(api.build_runtime_stats()["boss_login_page_lost"])
            self.assertNotIn("searching", self.phases)
            await api.restart_last_task(request)
            await asyncio.wait_for(self.space.state["current_task"], timeout=45)

        asyncio.run(run())
        self.assertEqual(len(self.entries), 2)
        self.assertEqual(self.entries[-1], boss.LOGIN_URL)
        self.assert_review_ready()

    def test_stop_then_new_task_cannot_reuse_blank_or_replace_an_unrelated_document(self):
        async def run():
            await self.start("离开登录页")
            stats = api.build_runtime_stats()
            await api.stop_task(api.StopInterruptedRequest(resume_key=stats["task_progress"]["resume_key"]))
            self.assertTrue(api.build_runtime_stats()["boss_login_page_lost"])
            with self.assertRaises(api.HTTPException) as raised:
                await api.start_task(self.plan)
            self.assertEqual(raised.exception.status_code, 409)
            driver = self.space.state["boss_check"].driver
            self.assertEqual(driver.current_url, "about:blank")
            # The user can change pages between seeing the prompt and clicking it.
            driver.back()
            driver.find_element(By.LINK_TEXT, "查看其他页面").click()
            other = driver.current_url
            self.assertTrue(other.endswith("/other.html"))
            await api.check_boss_session(api.BossCheckPayload(action="manual"))
            self.assertEqual(driver.current_url, other)
            self.assertEqual(driver.window_handles, [self.handle])
            self.assertEqual(len(self.entries), 1)
            self.assertNotIn("searching", self.phases)
            self.fetch.assert_not_called()
            self.send.assert_not_called()

        asyncio.run(run())


class ApprovedDeliverySmoke(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, SE_OFFLINE="true"))
        self.enterContext(patch.object(api, "external_slot", False))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.space = api.Workspace("local-delivery")
        self.addCleanup(api._current.reset, api._current.set(self.space))
        api.init_db()
        cfg = api.load_config()
        cfg["apply"].update(dry_run=False, resume_file="", min_score=55, boss_batch_limit=5,
                            boss_use_common_greeting=False)
        cfg["apply"]["ai"]["enabled"] = False
        api.save_config(cfg)
        self.jobs = [
            dict(job_url=f"https://www.zhipin.com/job_detail/example{i}~.html",
                 job_title="产品经理", company=f"示例{i}", score=95-i, location="北京",
                 message=f"审核招呼语{i}") for i in range(4)
        ]

    def use_local_pages(self, pages):
        from urllib.parse import quote
        from boss_chat_smoke import CHAT_URL
        get, original_url = Chrome.get, Chrome.current_url
        configure = api.configure_boss_chrome_session
        self.calls, self.observed = [], []

        def headless(config):
            options = configure(config)
            options["headless"] = True
            return options

        def local_only(driver, url):
            if self.calls:
                self.capture(driver)
            self.calls.append(url)
            self.assertIn(url, pages)
            self.assertEqual(self.calls.count(url), 1)
            body = pages[url] + '<span class="nav-figure">个人中心</span>'
            get(driver, "data:text/html," + quote(body))

        def current_url(driver):
            if not self.calls:
                return original_url.fget(driver)
            if driver.execute_script("return !!document.querySelector('.chat-conversation:not([hidden])')"):
                return CHAT_URL
            return self.calls[-1]

        self.enterContext(patch.object(api, "configure_boss_chrome_session", headless))
        self.enterContext(patch.object(api, "wait_for_next_platform_apply", return_value=True))
        self.enterContext(patch.object(Chrome, "get", local_only))
        self.enterContext(patch.object(Chrome, "current_url", property(current_url)))
        self.enterContext(patch("src.browser.ChromeDriverManager.install", side_effect=AssertionError("Offline")))
        self.addAsyncCleanup(self.close_window)

    async def close_window(self):
        window = self.space.state.get("boss_check") or self.space.state.get("current_browser")
        if window:
            await asyncio.to_thread(window.close)

    def capture(self, driver):
        self.observed.append(driver.execute_script("""
            return {counts, text: window.sentText, menu: window.openedDict || 0,
                    typed: window.typed || '',
                    bubbles: [...document.querySelectorAll('.message-item.item-myself .text, .message-item > .status.success + p.text')]
                              .map(el => el.innerText)};
        """))

    async def test_one_approval_sends_account_phrase_in_chat_then_popup_exactly_once(self):
        from boss_chat_smoke import BS_DETAIL_POPUP, COMMON_PHRASE, CONVERSATION
        (self.space.root / "boss_greeting.txt").write_text(COMMON_PHRASE + "\n", encoding="utf-8")
        jobs = [dict(job, message=boss.LEGACY_GREETING) for job in self.jobs[:3]]
        chat, unselected, popup = [job["job_url"] for job in jobs]
        self.use_local_pages({
            chat: CONVERSATION.replace("示例", "示例0").replace("测试职位", "产品经理"),
            popup: BS_DETAIL_POPUP.replace("示例·", "示例2·").replace("测试职位", "产品经理") + """
                <script>
                document.querySelector('#popup textarea').addEventListener(
                    'input', event => window.typed = event.target.value);
                window.sendClicks = 0;
                document.querySelector('#popup div.send-message').addEventListener(
                    'click', () => window.sendClicks++);
                </script>""",
        })
        self.assertEqual(api.save_apply_records(jobs, "review"), 3)
        pending = await api.get_pending_review_jobs()
        self.assertEqual([row["message"] for row in pending["records"]], [COMMON_PHRASE] * 3)
        self.assertEqual(self.calls, [])

        approval = api.ReviewDecisionPayload(record_ids=[1, 3, 1], dry_run=False)
        result = await api.decide_review_jobs(approval)
        self.assertTrue(result["auto_apply_started"])
        self.assertEqual(result["updated"], 2)
        await asyncio.wait_for(self.space.state["current_task"], 30)
        self.assertEqual(self.calls, [chat, popup])
        driver = self.space.state["boss_check"].driver
        self.capture(driver)
        self.assertEqual(driver.execute_script("return window.sendClicks"), 1)
        self.assertEqual(driver.execute_script("return document.querySelector('#popup .message-list .status').innerText"), "已发送")
        delivered = dict(counts=dict(open=1, greet=1, resume=0, confirm=0, changed=0),
                         text=COMMON_PHRASE, bubbles=[COMMON_PHRASE])
        self.assertEqual(self.observed, [dict(delivered, menu=1, typed=""),
                                         dict(delivered, menu=0, typed=COMMON_PHRASE)])
        self.assertEqual(api.build_runtime_stats()["last_delivery_counts"],
                         dict(success=2, failed=0, unconfirmed=0, skipped=0, dry_run=0))
        self.assertEqual(len(driver.window_handles), 1)
        pending = await api.get_pending_review_jobs()
        self.assertEqual([row["job_url"] for row in pending["records"]], [unselected])

        with self.assertRaises(api.HTTPException) as repeated:
            await api.decide_review_jobs(approval)
        self.assertEqual(repeated.exception.status_code, 409)
        with self.assertRaises(api.HTTPException) as retried:
            await api.retry_records(api.RetryRecordsPayload(record_ids=[1, 3], platform="boss", dry_run=False))
        self.assertEqual(retried.exception.status_code, 409)
        self.assertEqual(self.calls, [chat, popup])
        with closing(api.get_db()) as db:
            rows = db.execute("SELECT status, message FROM apply_records ORDER BY id")
            self.assertEqual([tuple(row) for row in rows],
                             [("success", COMMON_PHRASE), ("pending", boss.LEGACY_GREETING),
                              ("success", COMMON_PHRASE)])
        with closing(sqlite3.connect(self.space.jobs)) as db:
            self.assertEqual(db.execute("SELECT job_id, status FROM jobs ORDER BY job_id").fetchall(),
                             [("example0~", "applied"), ("example2~", "applied")])
            logs = db.execute("SELECT job_id, result FROM apply_logs WHERE action='apply' ORDER BY id")
            self.assertEqual(logs.fetchall(), [("example0~", "success"), ("example2~", "success")])

    async def test_approved_batch_and_explicit_retry_use_only_selected_detail_pages(self):
        from boss_chat_smoke import HTML, OPEN, POPUP
        api.save_apply_records(self.jobs, "review")
        api.update_apply_record_status(2, "failed", boss.NO_BUTTON)
        pages = [job["job_url"] for job in self.jobs[:3]]

        def detail(url, label):
            return HTML.replace("LINK", url).replace("测试职位", "产品经理").replace(
                OPEN,
                '<div class="job-primary detail-box"><h1>产品经理</h1><div class="job-op">'
                f'<a class="btn btn-startchat" onclick="counts.open++;chat.hidden=false">{label}</a>'
                '</div></div>')

        self.use_local_pages({
            pages[0]: POPUP.replace("示例·", "示例0·").replace("测试职位", "产品经理"),
            pages[1]: detail(pages[1], "立即沟通"),
            pages[2]: detail(pages[2], "继续沟通"),
        })
        await api.decide_review_jobs(api.ReviewDecisionPayload(record_ids=[1, 3], dry_run=False))
        await asyncio.wait_for(self.space.state["current_task"], 30)
        self.assertEqual(self.calls, [pages[0], pages[2]])
        self.assertEqual(api.build_runtime_stats()["last_delivery_counts"],
                         dict(success=1, failed=0, unconfirmed=0, skipped=1, dry_run=0))
        await api.retry_records(api.RetryRecordsPayload(record_ids=[2], platform="boss", dry_run=False))
        await asyncio.wait_for(self.space.state["current_task"], 15)
        self.assertEqual(self.calls, [pages[0], pages[2], pages[1]])
        driver = self.space.state["boss_check"].driver
        self.capture(driver)
        for page, index in zip(self.observed, [0, 2, 1]):
            sent = int(index != 2)
            self.assertEqual(page["counts"], dict(open=sent, greet=sent, resume=0, confirm=0, changed=0))
            self.assertEqual(page["text"], self.jobs[index]["message"] if sent else "")
        with closing(api.get_db()) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT status FROM apply_records ORDER BY id")],
                             ["success", "success", "skipped", "pending"])
        self.assertEqual(len(driver.window_handles), 1)


if __name__ == "__main__":
    unittest.main()
