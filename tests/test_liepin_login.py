import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.browser import Browser
from src.job_applier import JobApplier


HOME = "https://www.liepin.com/"
LOGIN = HOME + "user/login"


class LiepinLoginTests(unittest.TestCase):
    def setUp(self):
        self.browser = Browser({
            "search": {"platform": "liepin"},
            "browser": {"user_agent": "old-browser", "page_load_timeout": 0},
            "anti_detect": {"random_delay": False},
        })
        self.driver = Mock(current_url="about:blank", window_handles=["login"],
                           current_window_handle="login")
        self.browser.driver = self.driver
        self.browser._bind_task_window()

    def test_chrome_uses_persistent_profile_and_stealth_options(self):
        with tempfile.TemporaryDirectory() as profile, patch(
            "src.browser.webdriver.Chrome", return_value=self.driver
        ) as chrome:
            self.browser.driver = None
            self.browser.user_data_dir = profile
            self.browser.chrome_version_main = 159
            self.browser.init_driver()
            options = chrome.call_args.kwargs["options"]
            self.assertIn(f"--user-data-dir={profile}", options.arguments)
            self.assertIn("--disable-blink-features=AutomationControlled", options.arguments)
            self.assertEqual(options.experimental_options.get("excludeSwitches"), ["enable-automation"])
            self.driver.execute_cdp_cmd.assert_called_once()
            command, params = self.driver.execute_cdp_cmd.call_args.args
            self.assertEqual(command, "Page.addScriptToEvaluateOnNewDocument")
            self.assertIn("liepin.com", params["source"])
            self.assertIn("navigator.webdriver", params["source"])
            self.assertIn("cdc_", params["source"])
            self.driver.get.side_effect = lambda url: setattr(self.driver, "current_url", url)
            self.browser.open_liepin_login()
            self.browser.open_liepin_login()
            self.driver.get.assert_called_once_with(LOGIN)

    def test_blank_page_does_not_force_navigation_or_reopen_chrome(self):
        with self.assertRaises(RuntimeError):
            self.browser.open_url(HOME)
        self.driver.get.assert_called_once_with(HOME)
        self.driver.execute_script.assert_not_called()
        self.driver.refresh.assert_not_called()
        self.driver.quit.assert_not_called()

    def test_existing_login_page_stays_open_until_login(self):
        self.driver.current_url = LOGIN
        applier = JobApplier.__new__(JobApplier)
        applier.platform = "liepin"
        applier.browser = self.browser

        def finish_login(_):
            self.driver.current_url = HOME

        self.driver.execute_script.return_value = "signed_in"
        with patch("src.job_applier.time.sleep", side_effect=finish_login), patch.object(
            self.browser, "save_cookies"
        ) as save:
            self.assertTrue(applier.login())
            save.assert_called_once()
        self.driver.get.assert_not_called()
        self.driver.refresh.assert_not_called()
        self.driver.switch_to.window.assert_not_called()
        self.driver.execute_script.assert_called_once()

    def test_login_and_verification_pages_cannot_confirm_login(self):
        applier = JobApplier.__new__(JobApplier)
        applier.browser = self.browser
        for url in ("about:blank", "https://passport.liepin.com/",
                    "https://safe.liepin.com/", "https://liepin.com.example.org/"):
            self.driver.current_url = url
            self.assertFalse(applier.liepin_logged_in(), url)
        self.driver.execute_script.assert_not_called()

    def test_search_redirect_to_blank_is_not_zero_results(self):
        from src.liepin import LiepinSearchUnavailable

        applier = JobApplier.__new__(JobApplier)
        applier.browser = self.browser
        applier.search_config = {"keywords": "产品经理", "city_name": "北京"}
        applier._random_pause = Mock()
        applier._raise_if_interrupted = Mock()
        with patch.object(self.browser, "open_url") as navigate, patch("src.job_applier.time.sleep"):
            with self.assertRaises(LiepinSearchUnavailable):
                applier._search_jobs_liepin()
            navigate.assert_called_once()
        self.driver.refresh.assert_not_called()

    def test_explicit_empty_results_are_valid(self):
        applier = JobApplier.__new__(JobApplier)
        applier.browser = self.browser
        applier.search_config = {}
        applier._random_pause = Mock()
        applier._raise_if_interrupted = Mock()
        self.driver.current_url = HOME + "zhaopin/"
        self.driver.page_source = '<div>非常抱歉！暂时没有合适的职位</div>'
        self.driver.execute_script.side_effect = ["非常抱歉！暂时没有合适的职位", True]
        with patch.object(self.browser, "open_url"), patch("src.job_applier.time.sleep"):
            self.assertEqual(applier._search_jobs_liepin(), [])

    def test_liepin_public_card_and_legacy_card_are_read_once(self):
        applier = JobApplier.__new__(JobApplier)
        applier.base_url = HOME.rstrip("/")
        card = """
            <div class="jobCardPcContainer">
              <div class="jobDetailBox">
                <a href="/job/321.shtml" data-nick="job-detail-job-info">
                  <div><div title="招聘AI产品经理">AI产品经理</div>
                    <span>【北京-海淀区】</span><span>25-35k</span></div>
                  <div><span>3-5年</span><span>本科</span></div>
                </a>
                <div data-nick="job-detail-company-info">
                  <span class="companyName ellipsis-1">示例公司</span>
                </div>
              </div>
            </div>"""
        for kind in ("jobCardPcContainer", "job-card-pc-container"):
            jobs = applier._parse_liepin_job_list(card.replace("jobCardPcContainer", kind) * 2)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["title"], "AI产品经理")
            self.assertEqual(jobs[0]["location"], "北京-海淀区")
            self.assertEqual(jobs[0]["company"], "示例公司")
            self.assertEqual(jobs[0]["experience"], "3-5年")
            self.assertEqual(jobs[0]["education"], "本科")

    def test_cli_public_search_is_isolated_from_delivery(self):
        import main

        config = {"search": {"platform": "liepin", "max_pages": 1},
                  "browser": {"user_data_dir": "/delivery"},
                  "apply": {"dry_run": True}}
        with (
            patch.object(main, "Database") as database,
            patch.object(main, "Browser") as browser,
            patch.object(main, "JobApplier") as applier,
            patch.object(main, "JobFilter") as job_filter,
        ):
            database.return_value.get_today_applied_count.return_value = 0
            applier.return_value.search_jobs.return_value = []
            job_filter.return_value.filter_jobs.return_value = []
            applier.return_value.prepare_apply_queue.return_value = []
            main.run_once(config)
            applier.return_value.login.assert_not_called()
            applier.return_value.search_jobs.assert_called_once_with(1)
            browser.return_value.close.assert_called_once()
            search_browser = browser.call_args.args[0]["browser"]
            self.assertFalse(search_browser["headless"])
            self.assertTrue(search_browser["user_data_dir"].endswith("liepin_search_profile"))
            self.assertNotEqual(search_browser["user_data_dir"], "/delivery")
            self.assertEqual(config["browser"], {"user_data_dir": "/delivery"})

    def delivery_applier(self):
        db = Mock()
        for check in ("is_applied", "is_applied_by_company_title", "has_successful_apply_record",
                      "has_contacted_apply_record"):
            getattr(db, check).return_value = False
        applier = JobApplier(self.browser.config, self.browser, db)
        applier._liepin_pause = Mock()
        applier._liepin_micro_pause = Mock()
        applier._resolve_greeting = Mock(return_value="您好")
        applier._send_greeting = Mock()
        self.driver.get.side_effect = lambda url: setattr(self.driver, "current_url", url)
        return applier

    def test_delivery_reuses_prepared_job_and_clicks_only_once(self):
        applier = self.delivery_applier()
        url = HOME + "job/123.shtml"
        entry = Mock()
        applier._wait_for_liepin_chat_window_ready = Mock(return_value=False)
        applier._liepin_im_context = Mock(return_value=None)
        self.driver.execute_script.side_effect = ["signed_in", {"action": "chat", "element": entry}] * 4
        with patch("selenium.webdriver.support.wait.time.sleep"):
            self.assertTrue(applier.prepare_liepin_job(url + "?pgRef=tracking"))
            self.assertEqual(applier.apply_job({"url": url, "job_id": "123", "score": 85}), "failed")
        self.driver.get.assert_called_once_with(url)
        self.driver.refresh.assert_not_called()
        entry.click.assert_called_once_with()
        applier._send_greeting.assert_not_called()

    def test_blank_after_loading_wrong_job_or_verification_never_triggers_login_or_refresh(self):
        from src.liepin import LiepinDeliveryPaused
        applier = self.delivery_applier()
        target = HOME + "job/123.shtml"
        applier._liepin_target = target
        self.driver.execute_script.return_value = "signed_in"
        for url in ("about:blank", HOME + "job/321.shtml", "https://safe.liepin.com/"):
            self.driver.current_url = url
            with self.assertRaises(LiepinDeliveryPaused):
                applier._wait_for_liepin_job(target, timeout=0)
        self.driver.get.assert_not_called()
        self.driver.refresh.assert_not_called()
        applier._send_greeting.assert_not_called()

    def test_an_explicit_logout_requests_login_without_clicking(self):
        applier = self.delivery_applier()
        self.driver.execute_script.return_value = "login"
        with patch("selenium.webdriver.support.wait.time.sleep"):
            self.assertFalse(applier.prepare_liepin_job(HOME + "job/123.shtml"))
        self.driver.get.assert_called_once_with(HOME + "job/123.shtml")
        applier._send_greeting.assert_not_called()

    def test_delivery_never_falls_back_to_another_profile(self):
        from src.liepin import delivery_config
        with tempfile.TemporaryDirectory() as profile:
            config = {"search": {"platform": "liepin"}, "browser": {"user_data_dir": profile}}
            bg = Browser(delivery_config(config))
            login = Browser(delivery_config(config, visible=True))
            self.assertEqual(bg.user_data_dir, login.user_data_dir)
            self.assertFalse(bg.browser_config["headless"])
            self.assertFalse(login.browser_config["headless"])
            lock = Path(bg.user_data_dir) / "SingletonLock"
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_bytes(b"existing browser")
            with patch.object(bg, "_start_webdriver", side_effect=RuntimeError("profile in use")) as start:
                with self.assertRaises(RuntimeError):
                    bg._init_managed_driver()
                start.assert_called_once()
                self.assertIn(f"--user-data-dir={bg.user_data_dir}", start.call_args.args[0].arguments)
                self.assertEqual(lock.read_bytes(), b"existing browser")

    def test_disconnected_browser_stops_before_entry_and_never_replays_a_click(self):
        from selenium.common.exceptions import InvalidSessionIdException
        from src.liepin import LiepinDeliveryPaused

        applier = self.delivery_applier()
        url = HOME + "job/123.shtml"
        self.driver.get.side_effect = InvalidSessionIdException()
        with self.assertRaises(LiepinDeliveryPaused):
            applier.prepare_liepin_job(url)
        self.driver.get.assert_called_once_with(url)
        self.driver.refresh.assert_not_called()

        applier._liepin_target = url
        self.driver.current_url = url
        entry = Mock()
        applier._wait_for_liepin_job = Mock(return_value={"action": "chat", "element": entry})
        applier._wait_for_liepin_chat_window_ready = Mock(side_effect=InvalidSessionIdException())
        self.assertEqual(applier.apply_job({"url": url, "job_id": "123", "score": 85}), "unconfirmed")
        self.assertIn("查看投递记录", applier.last_failure_reason)
        entry.click.assert_called_once_with()
        applier._send_greeting.assert_not_called()
        self.driver.get.assert_called_once_with(url)
