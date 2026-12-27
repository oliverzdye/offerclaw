"""Isolated Selenium doubles. No driver, accounts, network or live messages."""
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from selenium.common.exceptions import NoSuchDriverException, SessionNotCreatedException

from src.boss_local_state import BossSecurityStop
from src.browser import BossProfileBusy, Browser
from src.database import Database
from src.job_applier import JobApplier


class BossStartupTests(unittest.TestCase):
    profile = "/tmp/my workspace/boss_chrome_profile"

    def setUp(self):
        self.browser = Browser({"search": {"platform": "boss"}, "browser": {
            "keep_task_tab": True, "user_data_dir": self.profile,
        }})
        self.enterContext(patch("src.browser.sys.platform", "darwin"))
        self.enterContext(patch("src.browser.socket.gethostname", return_value="local-mac"))
        self.lock = self.enterContext(patch("src.browser.os.readlink", return_value="local-mac-414"))
        self.process = self.enterContext(patch("src.browser.subprocess.check_output"))
        self.chrome = self.enterContext(patch("src.browser.webdriver.Chrome"))
        self.manager = self.enterContext(patch("src.browser.ChromeDriverManager"))
        self.enterContext(patch("src.browser.Service"))

    def test_owned_profile_stops_before_any_launch_but_not_live_session_reuse(self):
        for platform, name in (("darwin", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                               ("linux", "chrome")):
            with self.subTest(platform=platform), patch("src.browser.sys.platform", platform):
                self.process.side_effect = [name, f"{name} --user-data-dir={self.profile} --other-flag"]
                with patch.object(self.browser, "_detect_chrome_major_version") as detect:
                    with self.assertRaises(BossProfileBusy):
                        self.browser.init_driver()
                    detect.assert_not_called()
                self.lock.assert_called_with(self.profile + "/SingletonLock")
                self.assertEqual(self.process.call_args.args[0][3], "414")
        self.chrome.assert_not_called()
        self.manager.assert_not_called()
        self.lock.reset_mock()
        self.browser.driver = Mock(current_window_handle="task", window_handles=["task"])
        self.browser._bind_task_window()
        self.browser.init_driver()
        self.lock.assert_not_called()
        self.browser.driver.quit.assert_not_called()

    def test_only_a_live_local_main_process_using_the_exact_profile_is_busy(self):
        for owner in ("remote-414", "local-mac-0", "local-mac-pid", "414"):
            self.lock.return_value = owner
            self.assertFalse(self.browser._boss_profile_busy())
        self.lock.side_effect = FileNotFoundError()
        self.assertFalse(self.browser._boss_profile_busy())
        self.process.assert_not_called()
        self.lock.side_effect = None
        self.lock.return_value = "local-mac-414"
        for process in (subprocess.CalledProcessError(1, "ps"), subprocess.TimeoutExpired("ps", 2),
                        ["other"], ["chrome", "chrome --user-data-dir=/tmp/other"],
                        ["chrome", f"chrome --user-data-dir={self.profile}-other"],
                        ["chrome", f"chrome --type=renderer --user-data-dir={self.profile}"]):
            self.process.side_effect = process
            self.assertFalse(self.browser._boss_profile_busy())
        self.process.side_effect = ["chrome", f"chrome --user-data-dir={self.profile}"]
        self.lock.side_effect = ["local-mac-414", "local-mac-415"]
        self.assertFalse(self.browser._boss_profile_busy())

    def test_driver_resolution_can_retry_but_session_creation_cannot(self):
        for error in (SessionNotCreatedException("profile busy"), RuntimeError("startup failed")):
            self.chrome.side_effect = error
            with self.assertRaises(type(error)):
                self.browser._start_webdriver(Mock())
            self.chrome.assert_called_once()
            self.manager.assert_not_called()
            self.chrome.reset_mock()
        replacement = Mock()
        self.chrome.side_effect = [NoSuchDriverException("missing driver"), replacement]
        self.assertIs(self.browser._start_webdriver(Mock()), replacement)
        self.assertEqual(self.chrome.call_count, 2)
        self.manager.return_value.install.assert_called_once()

    def test_unpinned_and_lp_sessions_keep_their_existing_fallback(self):
        for platform, keep in (("liepin", True), ("boss", False)):
            browser = Browser({"search": {"platform": platform}, "browser": {
                "user_data_dir": self.profile, "keep_task_tab": keep,
            }})
            self.assertFalse(browser._boss_profile_busy())
            replacement = Mock()
            self.chrome.side_effect = [SessionNotCreatedException(), replacement]
            self.assertIs(browser._start_webdriver(Mock()), replacement)
        self.lock.assert_not_called()


class BossBrowserCompatTests(unittest.TestCase):
    def build(self, platform="boss", browser_type="chrome"):
        browser = Browser({"search": {"platform": platform}, "browser": {
            "browser_type": browser_type, "keep_task_tab": True, "chrome_version_main": 1,
        }})
        self.addCleanup(browser.close)
        return browser

    def test_boss_chrome_registers_browser_compat_on_new_documents(self):
        browser = self.build()
        driver = Mock(current_window_handle="tab", window_handles=["tab"])
        with patch.object(browser, "_start_webdriver", return_value=driver):
            browser.init_driver()
        driver.execute_cdp_cmd.assert_called_once()
        command, params = driver.execute_cdp_cmd.call_args.args
        self.assertEqual(command, "Page.addScriptToEvaluateOnNewDocument")
        source = params["source"]
        self.assertIn("zhipin.com", source)
        self.assertIn("liepin.com", source)
        self.assertIn("navigator.webdriver", source)
        self.assertIn("cdc_", source)
        self.assertIn("console.table", source)
        self.assertIn("console.log", source)
        driver.get.assert_not_called()

    def test_liepin_chrome_registers_browser_compat_on_new_documents(self):
        browser = self.build("liepin")
        driver = Mock(current_window_handle="tab", window_handles=["tab"])
        with patch.object(browser, "_start_webdriver", return_value=driver):
            browser.init_driver()
        driver.execute_cdp_cmd.assert_called_once()
        command, params = driver.execute_cdp_cmd.call_args.args
        self.assertEqual(command, "Page.addScriptToEvaluateOnNewDocument")
        source = params["source"]
        self.assertIn("liepin.com", source)
        self.assertIn("navigator.webdriver", source)
        self.assertIn("cdc_", source)
        self.assertIn("console.table", source)
        self.assertIn("console.log", source)

    def test_chrome_and_edge_options_disable_automation_flags(self):
        for platform in ("boss", "liepin"):
            for browser_type, builder in (("chrome", "_create_options"), ("edge", "_create_edge_options")):
                with self.subTest(platform=platform, browser_type=browser_type):
                    options = getattr(self.build(platform, browser_type), builder)()
                    self.assertIn("--disable-blink-features=AutomationControlled", options.arguments)
                    self.assertEqual(options.experimental_options.get("excludeSwitches"), ["enable-automation"])

    def test_console_compat_is_skipped_for_safari(self):
        browser = self.build("boss", "safari")
        driver = Mock(current_window_handle="tab", window_handles=["tab"])
        with patch.object(browser, "_start_safari_driver", return_value=driver):
            browser.init_driver()
        driver.execute_cdp_cmd.assert_not_called()

    def test_console_compat_failure_does_not_block_browser_init(self):
        browser = self.build()
        driver = Mock(current_window_handle="tab", window_handles=["tab"])
        driver.execute_cdp_cmd.side_effect = RuntimeError("cdp unavailable")
        with patch.object(browser, "_start_webdriver", return_value=driver):
            browser.init_driver()
        self.assertIs(browser.driver, driver)


class BossTaskTabTests(unittest.TestCase):
    def setUp(self):
        self.browser = Browser({"search": {"platform": "boss"}, "browser": {
            "keep_task_tab": True, "use_existing_browser": True,
        }})
        self.driver = self.browser.driver = Mock(current_window_handle="login", window_handles=["login"])
        self.browser._bind_task_window()

    def test_chrome_new_tab_is_blank_even_when_it_contains_ui(self):
        for address in ("chrome://newtab/", "chrome://new-tab-page/", "chrome-search://local-ntp/local-ntp.html",
                        "about:blank", "chrome-error://chromewebdata/", "data:,"):
            with self.subTest(address=address):
                self.driver.current_url = address
                self.assertTrue(self.browser.boss_page_blank())
        self.driver.execute_script.assert_not_called()
        self.assertFalse(Browser.is_blank_url("https://www.zhipin.com/web/user/"))

    def test_blank_tab_diagnostics_are_read_only_and_do_not_repeat_or_log_page_data(self):
        with patch("src.browser.logger.info") as log:
            self.driver.current_url = "chrome://newtab/"
            self.assertTrue(self.browser.boss_page_blank())
            self.assertTrue(self.browser.boss_page_blank())
            log.assert_called_once_with("BS 页面未显示，{}", "Chrome 新标签页")
            self.driver.current_url = "chrome-error://chromewebdata/"
            self.assertTrue(self.browser.boss_page_blank())
            self.driver.current_url = "https://www.zhipin.com/web/user/?token=private"
            self.driver.execute_script.side_effect = [True, RuntimeError("private"), False]
            self.assertTrue(self.browser.boss_page_blank())
            self.assertTrue(self.browser.boss_page_blank())
            self.assertFalse(self.browser.boss_page_blank())
            self.assertEqual([call.args[1] for call in log.call_args_list],
                             ["Chrome 新标签页", "浏览器加载错误", "官网文档为空", "暂时无法读取标签页"])
            self.assertNotIn("private", str(log.call_args_list))
        self.driver.get.assert_not_called()
        self.driver.refresh.assert_not_called()
        self.driver.quit.assert_not_called()

    def test_unrelated_tab_cannot_be_automatically_controlled(self):
        self.assertFalse(self.browser.use_existing_browser)
        self.driver.window_handles = ["login", "extra"]
        self.driver.current_window_handle = "extra"
        with self.assertRaises(RuntimeError):
            self.browser.open_url("https://www.zhipin.com/")
        with self.assertRaises(RuntimeError):
            self.browser.execute_script("return true")
        self.driver.get.assert_not_called()
        self.driver.execute_script.assert_not_called()
        self.driver.switch_to.window.assert_not_called()
        self.driver.quit.assert_not_called()


class BossSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(folder) / 'jobs.db'))
        self.browser = Mock()
        self.browser.driver = None
        self.browser.execute_script.side_effect = lambda script: (
            True if 'nav-figure' in script else {'chat': '', 'toast': ''}
        )
        self.browser.get_page_source.return_value = '职位详情'
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/job_detail/1.html'
        self.button = Mock(text='立即沟通')
        self.read_button = self.enterContext(patch("src.boss_local_state.read_chat_button",
                                                    return_value=("new", self.button)))
        self.applier = a = JobApplier({'search': {'platform': 'boss'}, 'apply': {'resume_file': ''}},
                                     self.browser, self.db)
        a.boss_chat_matches = Mock(return_value=True)
        a.browser_actions = Mock()
        a.browser_actions.run.return_value = {'ok': True}
        for name in ('_random_pause', '_simulate_human_mouse_behavior', '_hover_random_elements',
                     '_scroll_page_smoothly', '_send_greeting', '_try_send_resume_from_chat'):
            setattr(a, name, Mock(return_value=True))
        self.enterContext(patch('src.job_applier.time.sleep'))
        self.jobs = [dict(job_id=str(i), title='岗位'+str(i), company='示例',
                          url=f'https://www.zhipin.com/job_detail/{i}.html') for i in (1, 2)]

    def test_passed_security_check_query_is_not_a_challenge(self):
        JobApplier._check_boss_access(
            'https://www.zhipin.com/web/geek/jobs?_security_check=1_1798333536938',
            '职位 推荐职位 我的 消息',
        )
        with self.assertRaisesRegex(BossSecurityStop, '安全验证'):
            JobApplier._check_boss_access(
                'https://www.zhipin.com/web/passport/zp/security.html?code=37', '')

    def test_verification_during_button_wait_is_not_a_timeout(self):
        def timeout(*args, **kwargs):
            self.browser.get_page_source.return_value = '安全验证'
            return 'missing', None
        self.read_button.side_effect = timeout
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertIn('安全验证', self.applier.last_failure_reason)
        self.assertTrue(self.applier.last_job_metrics['manual_review'])
        self.applier._send_greeting.assert_not_called()

    def test_real_timeout_is_distinct(self):
        self.read_button.return_value = ("missing", None)
        wait = self.applier.wait_for_boss_button
        self.applier.wait_for_boss_button = lambda job_id: wait(job_id, timeout=0)
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertIn('沟通按钮', self.applier.last_failure_reason)
        self.assertNotIn('安全验证', self.applier.last_failure_reason)

    def test_public_button_changes_after_sign_in_never_opens_an_existing_chat(self):
        self.applier.boss_logged_in = Mock(side_effect=[False, True, True])
        self.read_button.side_effect = [
            ("new", self.button), ("contacted", self.button), ("contacted", self.button)
        ]
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.assertIn("继续沟通", self.applier.last_skip_reason)
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_visible_button_is_not_login_proof(self):
        self.applier.boss_logged_in = Mock(return_value=False)
        with self.assertRaisesRegex(BossSecurityStop, "登录状态"):
            self.applier.wait_for_boss_button("1", timeout=0)
        self.button.click.assert_not_called()

    def test_replaced_button_cannot_be_claimed_or_clicked(self):
        replacement = Mock(text="立即沟通")
        self.read_button.side_effect = [("new", self.button)] * 2 + [("new", replacement)]
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.assertFalse(self.db.is_applied("1"))
        self.button.click.assert_not_called()
        replacement.click.assert_not_called()

    def test_only_one_worker_can_claim_a_position(self):
        barrier = Barrier(4)
        def claim(_):
            barrier.wait(timeout=3)
            return self.db.reserve_boss_contact(self.jobs[0])
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(sum(workers.map(claim, range(4))), 1)
        alias = dict(self.jobs[0], job_id='other', url=self.jobs[1]['url'])
        self.assertFalse(self.db.reserve_boss_contact(alias))

    def test_resume_not_required_for_boss(self):
        self.applier.apply_config.update(resume_file="missing.pdf", boss_select_resume_before_greeting=True)
        self.assertEqual(self.applier.apply_job(self.jobs[0]), "success")
        self.button.click.assert_called_once()
        self.applier._send_greeting.assert_called_once()
        self.applier._try_send_resume_from_chat.assert_not_called()

    def test_wrong_job_link_never_opens_or_claims_the_position(self):
        self.jobs[0]['url'] = 'https://www.zhipin.com.example.invalid/job_detail/1.html'
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.applier.browser_actions.run_checked.assert_not_called()
        self.button.click.assert_not_called()
        self.assertFalse(self.db.is_applied('1'))

    def test_redirect_to_another_job_cannot_mark_requested_job_as_contacted(self):
        self.browser.get_current_url.return_value = self.jobs[1]['url']
        self.button.text = '继续沟通'
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertFalse(self.db.is_applied('1'))
        self.button.click.assert_not_called()

    def test_sign_in_page_is_allowed_only_during_manual_login(self):
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/web/user/?ka=sign'
        self.browser.get_page_source.return_value = '短信验证码'
        self.assertFalse(self.applier.boss_logged_in())
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['failed'], 1)
        self.assertIn('登录状态', self.applier.last_failure_reason)
        self.applier.browser_actions.run_checked.assert_not_called()

    def test_blank_after_login_stops_before_navigation_without_retry(self):
        self.browser.get_current_url.return_value = 'about:blank'
        self.browser.get_page_source.return_value = ''
        self.applier.search_config['strict_browser_search'] = False
        with patch.object(self.applier, '_fetch_page_source_via_http') as alternate:
            with self.assertRaisesRegex(RuntimeError, '页面未能正常显示'):
                self.applier.search_jobs()
            alternate.assert_not_called()
        self.applier.browser_actions.run_checked.assert_not_called()
        self.browser.refresh.assert_not_called()

    def test_login_expiry_after_entry_stops_batch_and_preserves_contact(self):
        def expire():
            self.browser.get_current_url.return_value = 'https://www.zhipin.com/web/passport/login'
        self.button.click.side_effect = expire
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['unconfirmed'], 1)
        self.assertIn('登录状态', self.applier.last_failure_reason)
        self.assertTrue(self.db.is_applied('1'))
        self.applier.browser_actions.run_checked.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_block_stops_batch_including_when_old_wait_setting_is_disabled(self):
        self.applier.search_config['stop_on_security_verification'] = False
        self.browser.get_page_source.return_value = '您已暂时被限制访问'
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['failed'], 1)
        self.assertIn('限制访问', self.applier.last_failure_reason)
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_login_challenge_overrides_navigation_markers(self):
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/'
        self.browser.get_page_source.return_value = '我的 消息 安全验证'
        with self.assertRaisesRegex(RuntimeError, '安全验证'):
            self.applier.login()
        self.browser.open_url.assert_not_called()
        self.browser.load_cookies.assert_not_called()

    def test_cli_login_stays_on_active_tab_and_does_not_restore_old_cookies(self):
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/web/user/'
        self.applier._check_login_status = Mock(side_effect=[False, False, True])
        self.assertTrue(self.applier.login())
        self.browser.open_url.assert_not_called()
        self.browser.load_cookies.assert_not_called()
        self.browser.save_cookies.assert_not_called()
        self.browser.refresh.assert_not_called()

    def test_blocked_search_does_not_fall_back(self):
        self.applier.search_config['strict_browser_search'] = False
        self.browser.rotate_proxy.return_value = False
        self.browser.driver = Mock(page_source='job-list')
        self.browser.execute_script.side_effect = None
        self.browser.execute_script.return_value = '行为验证'
        self.browser.get_page_source.return_value = '行为验证'
        self.applier._fetch_page_source_via_http = Mock(return_value='')
        self.applier._load_jobs_from_cache = Mock(return_value=[])
        with self.assertRaisesRegex(RuntimeError, '验证'):
            self.applier.search_jobs()
        self.applier._fetch_page_source_via_http.assert_not_called()
        self.applier._load_jobs_from_cache.assert_not_called()

    def test_http_denial_is_terminal(self):
        self.applier.search_config['strict_browser_search'] = False
        for code in (403, 429):
            with self.subTest(code=code), patch('src.job_applier.urlopen',
                    side_effect=HTTPError('https://example.invalid/', code, '', {}, None)) as fetch:
                with self.assertRaisesRegex(RuntimeError, '限制访问'):
                    self.applier.search_jobs(browser_first=False)
                fetch.assert_called_once()

    def test_verification_after_click_stops_batch_without_replaying(self):
        def challenge():
            self.browser.get_page_source.return_value = '安全验证'
        self.button.click.side_effect = challenge
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['unconfirmed'], 1)
        self.assertEqual(result['success'] + result['failed'], 0)
        self.assertIn('安全验证', self.applier.last_failure_reason)
        self.applier._send_greeting.assert_not_called()
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.button.click.assert_called_once()

    def test_lost_click_result_never_retries(self):
        self.button.click.side_effect = RuntimeError('stale after click')
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.button.click.assert_called_once()
        self.assertTrue(self.db.is_applied('1'))
        self.applier._send_greeting.assert_not_called()

    def test_unconfirmed_greeting_prevents_resume_and_duplicate_contact(self):
        self.applier._send_greeting.return_value = False
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.applier._try_send_resume_from_chat.assert_not_called()
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.assertTrue(self.db.is_applied('1'))

    def test_template_success_needs_no_attachment_receipt(self):
        self.jobs[0]["_reviewed_greeting"] = "已审核招呼语"
        self.assertEqual(self.applier.apply_job(self.jobs[0]), "success")
        self.assertEqual(self.db.get_job("1")["status"], "applied")
        self.applier._send_greeting.assert_called_once_with(self.jobs[0], "已审核招呼语")
        self.applier._try_send_resume_from_chat.assert_not_called()
        self.assertEqual(self.applier.apply_job(self.jobs[0]), "skipped")
        self.button.click.assert_called_once()

    def test_no_bubble_no_success(self):
        self.applier._send_greeting.return_value = False
        self.assertEqual(self.applier.apply_job(self.jobs[0]), "unconfirmed")
        self.assertIn("招呼语", self.applier.last_failure_reason)
        self.assertEqual(self.db.get_job("1")["status"], "chatting")
        self.applier._try_send_resume_from_chat.assert_not_called()

    def test_existing_dialog_is_not_our_contact(self):
        with patch("src.boss_chat.capture_detail", return_value={"open": True}):
            self.assertEqual(self.applier.apply_job(self.jobs[0]), "skipped")
        self.button.click.assert_not_called()
        self.assertFalse(self.db.is_applied("1"))

    def test_dry_run_does_not_access_browser(self):
        self.applier.dry_run = True
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'dry_run')
        self.assertFalse(self.browser.mock_calls)
        self.assertFalse(self.applier.browser_actions.mock_calls)
