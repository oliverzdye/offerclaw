"""Dedicated Chrome login regression checks. Only local fixtures may be opened."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from selenium.webdriver.common.by import By

from src.boss_local_state import HOME_URL, LOGIN_URL
from src.browser import Browser
from src.job_applier import JobApplier


class BossLoginSmoke(unittest.TestCase):
    def test_browser_back_after_sign_in_never_returns_to_a_workbench_file(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        page = root / "login.html"
        page.write_text('<!doctype html><meta charset="utf-8"><form class="login-form">登录</form>', encoding="utf-8")
        browser = Browser({"search": {"platform": "boss"}, "browser": {
            "headless": True, "implicit_wait_seconds": 0, "keep_task_tab": True,
        }})
        self.addCleanup(browser.close)
        browser.init_driver()
        browser.random_delay = Mock()
        worker = JobApplier.__new__(JobApplier)
        worker.platform, worker.browser = "boss", browser
        driver = browser.driver
        handle = driver.current_window_handle
        get = driver.get

        def local_only(url):
            self.assertEqual(url, LOGIN_URL)
            get(page.as_uri())

        with patch.object(driver, "get", side_effect=local_only) as navigate, \
             patch.object(Browser, "is_boss_url", side_effect={LOGIN_URL, page.as_uri()}.__contains__):
            worker.open_boss_session(manual=True)
            self.assertEqual(driver.current_url, page.as_uri())
            self.assertFalse(worker.boss_logged_in())
            driver.back()
            before = driver.current_url
            for _ in range(3):
                worker.boss_logged_in()
                browser.boss_page_blank()
                worker.open_boss_session()
            self.assertEqual(driver.current_url, before)
            self.assertEqual(driver.window_handles, [handle])
            navigate.assert_called_once_with(LOGIN_URL)
            self.assertNotIn("boss_return.html", before)

    def fresh_tab(self, current):
        browser = self.enterContext(Browser({"search": {"platform": "boss"}, "browser": {
            "keep_task_tab": True, "chrome_version_main": 1,
        }}))
        driver = Mock(current_url=current, current_window_handle="tab", window_handles=["tab"])
        with patch.object(browser, "_start_webdriver", return_value=driver):
            browser.init_driver()
        browser.random_delay = Mock()
        return browser

    def test_entry_opens_once_without_an_intermediate_page_or_retry(self):
        for target in (LOGIN_URL, HOME_URL):
            for current in ("chrome://newtab/", "chrome://new-tab-page/", "about:blank", "data:,"):
                with self.subTest(target=target, current=current):
                    browser = self.fresh_tab(current)
                    driver = browser.driver
                    driver.get.side_effect = lambda url: setattr(driver, "current_url", url)
                    browser.open_url(target)
                    driver.current_url = current
                    browser.open_url(target)
                    driver.get.assert_called_once_with(target)
                    driver.refresh.assert_not_called()
                    driver.back.assert_not_called()

    def test_console_table_probe_cannot_navigate_away(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        page = root / "probe.html"
        page.write_text(
            "<!doctype html><meta charset='utf-8'><div id='state'>running</div><script>"
            "const arr=(()=>{const t={};for(let e=0;e<500;e++)t[e]=''+e;"
            "const a=[];for(let r=0;r<50;r++)a.push(t);return a;})();"
            "let max=0,count=0,tries=0;const now=()=>new Date().getTime();"
            "function check(){tries++;"
            "const t0=now();console.table(arr);const t=now()-t0;"
            "const e0=now();console.log(arr);const e=now()-e0;max=Math.max(max,e);"
            "if(t&&max&&t>10*max){count++;"
            "if(count>=3){document.getElementById('state').textContent='triggered';history.back();return;}}"
            "if(tries>=4){document.getElementById('state').textContent='safe';return;}"
            "setTimeout(check,200);}"
            "setTimeout(check,200);</script>",
            encoding="utf-8")
        browser = Browser({"search": {"platform": "boss"}, "browser": {
            "headless": True, "implicit_wait_seconds": 0, "keep_task_tab": True, "chrome_version_main": 1,
        }})
        self.addCleanup(browser.close)
        browser.init_driver()
        browser.random_delay = Mock()
        driver = browser.driver
        handle = driver.current_window_handle
        driver.get(page.as_uri())
        deadline = time.time() + 8
        state = ""
        while time.time() < deadline:
            time.sleep(0.2)
            self.assertEqual(driver.current_url, page.as_uri())
            state = driver.execute_script("return document.getElementById('state').textContent")
            if state == "safe":
                break
        self.assertEqual(state, "safe")
        self.assertEqual(driver.current_url, page.as_uri())
        self.assertEqual(driver.window_handles, [handle])

    def test_browser_hides_automation_markers_and_keeps_controls_working(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        page = root / "stealth.html"
        page.write_text(
            "<!doctype html><meta charset='utf-8'><title>stealth</title>"
            "<input id='q'><button id='b' onclick=\"document.title='clicked'\">go</button>"
            "<iframe id='f' srcdoc=\"<div id='inner'>frame</div>\"></iframe>",
            encoding="utf-8")
        browser = Browser({"search": {"platform": "boss"}, "browser": {
            "headless": True, "implicit_wait_seconds": 0, "keep_task_tab": True, "chrome_version_main": 1,
        }})
        self.addCleanup(browser.close)
        browser.init_driver()
        browser.random_delay = Mock()
        driver = browser.driver
        driver.get(page.as_uri())
        check = (
            "return JSON.stringify({"
            "webdriver: navigator.webdriver,"
            "cdc: Object.getOwnPropertyNames(window).filter(k => /^\\$?cdc_/.test(k)),"
            "table: Function.prototype.toString.call(console.table)});"
        )
        main = json.loads(driver.execute_script(check))
        self.assertIs(main["webdriver"], False)
        self.assertEqual(main["cdc"], [])
        self.assertIn("[native code]", main["table"])
        driver.switch_to.frame("f")
        frame = json.loads(driver.execute_script(check))
        self.assertIs(frame["webdriver"], False)
        self.assertEqual(frame["cdc"], [])
        driver.switch_to.default_content()
        field = driver.find_element(By.ID, "q")
        field.send_keys("abc")
        driver.find_element(By.ID, "b").click()
        self.assertEqual(field.get_attribute("value"), "abc")
        self.assertEqual(driver.title, "clicked")
        self.assertEqual(driver.execute_script("return arguments[0] + 1", 2), 3)

    def test_startup_never_replaces_an_open_page(self):
        for target in (LOGIN_URL, HOME_URL):
            for current in (HOME_URL, LOGIN_URL, HOME_URL + "web/common/security-check",
                            "https://example.org", "chrome-error://chromewebdata/", "file:///tmp/unrelated.html"):
                with self.subTest(target=target, current=current):
                    browser = self.fresh_tab(current)
                    browser.open_url(target)
                    browser.driver.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
