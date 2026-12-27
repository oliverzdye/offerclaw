import os
import pickle
import random
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import math
from urllib.parse import urlsplit
from typing import Optional, Tuple, List

from loguru import logger
from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchDriverException, NoSuchElementException, StaleElementReferenceException, TimeoutException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.edge.service import Service as EdgeService
from selenium.webdriver.safari.options import Options as SafariOptions
from selenium.webdriver.safari.service import Service as SafariService
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager
from webdriver_manager.microsoft import EdgeChromiumDriverManager

from . import boss_local_state as boss


class BossProfileBusy(RuntimeError):
    """The account's dedicated Chrome is still running outside this driver."""


# BOSS and Liepin risk scripts read navigator.webdriver and ChromeDriver's
# cdc_* globals to flag automation. Both also time console.table against
# console.log in a DevTools probe that navigates away when the table looks slow
# because ChromeDriver serialises console arguments. Strip the automation
# markers on both sites and keep console.table on console.log's path.
_BROWSER_COMPAT_SCRIPT = r"""
(() => {
  try {
    const host = location.hostname || '';
    const zhipin = !host || host === 'zhipin.com' || host.endsWith('.zhipin.com');
    const liepin = !host || host === 'liepin.com' || host.endsWith('.liepin.com')
      || host === 'lietou.com' || host.endsWith('.lietou.com');
    if (!zhipin && !liepin) return;
    const clean = (target) => {
      for (const key of Object.getOwnPropertyNames(target)) {
        if (/^(\$?cdc_|wdc_|__webdriver|__selenium|__fxdriver|__driver|_Selenium|_selenium|calledSelenium|__lastWatir|\$chrome_asyncScriptInfo|__\$webdriverAsyncExecutor)/.test(key)) {
          try { delete target[key]; } catch (error) {}
        }
      }
    };
    clean(window);
    try { clean(document); } catch (error) {}
    if (navigator.webdriver) {
      try {
        Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => false, configurable: true });
      } catch (error) {}
    }
    if (zhipin || liepin) {
      try {
        const originalTable = console.table;
        console.table = new Proxy(originalTable, {
          apply(_target, _thisArg, args) {
            try { return console.log(...args); } catch (error) { return originalTable.apply(console, args); }
          }
        });
      } catch (error) {}
    }
  } catch (error) {}
})();
"""


class Browser:
    def __init__(self, config: dict):
        self.config = config
        self.browser_config = config.get("browser", {})
        platform = str(config.get("search", {}).get("platform") or "").strip().lower()
        self._liepin = platform in {"liepin", "lp"}
        self._last_blank_reason = None
        self._keep_task_tab = not self._liepin and self.browser_config.get("keep_task_tab") is True
        self.browser_type = str(
            self.browser_config.get("browser_type", "chrome")
        ).strip().lower()
        self.anti_detect = config.get("anti_detect", {})
        self.driver: Optional[webdriver.Chrome] = None
        self._last_mouse_pos: Tuple[int, int] = (
            random.randint(100, 500),
            random.randint(100, 500),
        )
        cookie_namespace = self._profile_prefix().rstrip("_")
        self.storage_dir = config.get("_storage_dir", "data")
        self.cookies_file = os.path.join(self.storage_dir, f"cookies_{cookie_namespace}.pkl")
        self.wait_timeout = self.browser_config.get("page_load_timeout", 30)
        self.implicit_wait_seconds = float(
            self.browser_config.get("implicit_wait_seconds", 1.0)
        )
        self.user_data_dir = self.browser_config.get("user_data_dir", "")
        self.profile_directory = self.browser_config.get("profile_directory", "Default")
        self.chrome_version_main = self.browser_config.get("chrome_version_main")
        self.use_existing_browser = not self._keep_task_tab and bool(
            self.browser_config.get("use_existing_browser", False)
        )
        self.remote_debugging_host = str(
            self.browser_config.get("remote_debugging_host", "localhost")
        )
        self.remote_debugging_port = int(
            self.browser_config.get("remote_debugging_port", 9222)
        )
        self.attach_fallback_to_managed = bool(
            self.browser_config.get("attach_fallback_to_managed", True)
        )
        self.debug_port_scan_range = max(
            0, int(self.browser_config.get("debug_port_scan_range", 10))
        )

        proxy_config = self.browser_config.get("proxy", {})
        self.proxy_enabled = bool(proxy_config.get("enabled", False))
        self.proxy_type = proxy_config.get("type", "http")
        self.proxy_host = proxy_config.get("host", "")
        self.proxy_port = int(proxy_config.get("port", 8080))
        self.proxy_username = proxy_config.get("username", "")
        self.proxy_password = proxy_config.get("password", "")
        self.proxy_rotate_enabled = bool(proxy_config.get("rotate_enabled", False))
        self.proxy_rotate_after = int(proxy_config.get("rotate_after_requests", 5))
        self.request_count = 0
        self.proxy_list = []

        self._ephemeral_profile_dir: Optional[str] = None
        self._attached_existing_browser = False
        self._task_window_handle: Optional[str] = None
        self._first_navigation = False
        self.boss_login_opened = False
        self._boss_entry_ready_after = 0.0

    def _is_edge(self) -> bool:
        return self.browser_type == "edge"

    def _chromium_browser_name(self) -> str:
        return "Edge" if self._is_edge() else "Chrome"

    def _profile_prefix(self) -> str:
        return "mistfold_edge_" if self._is_edge() else "mistfold_chrome_"

    def _detect_chrome_major_version(self) -> Optional[int]:
        commands = [
            ["google-chrome", "--version"],
            [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "--version",
            ],
            ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "--version"],
            ["microsoft-edge", "--version"],
            ["chromium", "--version"],
            ["/Applications/Chromium.app/Contents/MacOS/Chromium", "--version"],
        ]
        for cmd in commands:
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                output = (result.stdout or result.stderr or "").strip()
                match = re.search(r"(\d+)\.\d+\.\d+\.\d+", output)
                if match:
                    return int(match.group(1))
            except Exception:
                continue
        return None

    def _cleanup_ephemeral_profile(self):
        if self._ephemeral_profile_dir and os.path.isdir(self._ephemeral_profile_dir):
            try:
                shutil.rmtree(self._ephemeral_profile_dir, ignore_errors=True)
                logger.debug(f"已清理临时浏览器资料目录: {self._ephemeral_profile_dir}")
            except Exception as e:
                logger.warning(f"清理临时浏览器资料目录失败: {e}")
        self._ephemeral_profile_dir = None

    def _create_options(
        self,
        profile_root: Optional[str] = None,
        profile_directory: Optional[str] = None,
    ) -> Options:
        options = Options()
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_argument("--disable-blink-features=AutomationControlled")
        if self.browser_config.get("headless"):
            options.add_argument("--headless=new")
        window_size = self.browser_config.get("window_size", [1920, 1080])
        options.add_argument(f"--window-size={window_size[0]},{window_size[1]}")
        if self.proxy_enabled and self.proxy_host:
            proxy_str = f"{self.proxy_type}://"
            if self.proxy_username and self.proxy_password:
                proxy_str += f"{self.proxy_username}:{self.proxy_password}@"
            proxy_str += f"{self.proxy_host}:{self.proxy_port}"
            options.add_argument(f"--proxy-server={proxy_str}")
            logger.info(
                f"已启用代理: {self.proxy_type}://{self.proxy_host}:{self.proxy_port}"
            )

        effective_profile_root = profile_root
        if effective_profile_root is None and self.user_data_dir:
            effective_profile_root = os.path.abspath(
                os.path.expanduser(self.user_data_dir)
            )

        if effective_profile_root:
            os.makedirs(effective_profile_root, exist_ok=True)
            options.add_argument(f"--user-data-dir={effective_profile_root}")
            effective_profile_directory = profile_directory
            if effective_profile_directory is None:
                effective_profile_directory = self.profile_directory
            if effective_profile_directory:
                options.add_argument(
                    f"--profile-directory={effective_profile_directory}"
                )

        configured_binary = (self.browser_config.get("binary_location") or "").strip()
        if configured_binary:
            binary_path = os.path.abspath(os.path.expanduser(configured_binary))
            if os.path.exists(binary_path):
                options.binary_location = binary_path
            else:
                logger.warning(f"配置的浏览器 binary 不存在: {binary_path}")

        return options

    def _create_edge_options(
        self,
        profile_root: Optional[str] = None,
        profile_directory: Optional[str] = None,
    ) -> EdgeOptions:
        options = EdgeOptions()
        options.use_chromium = True
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_argument("--disable-blink-features=AutomationControlled")
        if self.browser_config.get("headless"):
            options.add_argument("--headless=new")
        window_size = self.browser_config.get("window_size", [1920, 1080])
        options.add_argument(f"--window-size={window_size[0]},{window_size[1]}")
        if self.proxy_enabled and self.proxy_host:
            proxy_str = f"{self.proxy_type}://"
            if self.proxy_username and self.proxy_password:
                proxy_str += f"{self.proxy_username}:{self.proxy_password}@"
            proxy_str += f"{self.proxy_host}:{self.proxy_port}"
            options.add_argument(f"--proxy-server={proxy_str}")
            logger.info(
                f"已启用代理: {self.proxy_type}://{self.proxy_host}:{self.proxy_port}"
            )

        effective_profile_root = profile_root
        if effective_profile_root is None and self.user_data_dir:
            effective_profile_root = os.path.abspath(
                os.path.expanduser(self.user_data_dir)
            )

        if effective_profile_root:
            os.makedirs(effective_profile_root, exist_ok=True)
            options.add_argument(f"--user-data-dir={effective_profile_root}")
            effective_profile_directory = (
                profile_directory if profile_directory is not None else self.profile_directory
            )
            if effective_profile_directory:
                options.add_argument(f"--profile-directory={effective_profile_directory}")

        configured_binary = (self.browser_config.get("binary_location") or "").strip()
        if configured_binary:
            binary_path = os.path.abspath(os.path.expanduser(configured_binary))
            if os.path.exists(binary_path):
                options.binary_location = binary_path
            else:
                logger.warning(f"配置的浏览器 binary 不存在: {binary_path}")
        else:
            default_edge_binary = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
            if os.path.exists(default_edge_binary):
                options.binary_location = default_edge_binary

        return options

    def _create_attach_options(self) -> Options:
        options = Options()
        options.add_experimental_option(
            "debuggerAddress",
            f"{self.remote_debugging_host}:{self.remote_debugging_port}",
        )
        configured_binary = (self.browser_config.get("binary_location") or "").strip()
        if configured_binary:
            binary_path = os.path.abspath(os.path.expanduser(configured_binary))
            if os.path.exists(binary_path):
                options.binary_location = binary_path
            else:
                logger.warning(f"配置的浏览器 binary 不存在: {binary_path}")
        return options

    def _create_edge_attach_options(self) -> EdgeOptions:
        options = EdgeOptions()
        options.use_chromium = True
        options.add_experimental_option(
            "debuggerAddress",
            f"{self.remote_debugging_host}:{self.remote_debugging_port}",
        )
        configured_binary = (self.browser_config.get("binary_location") or "").strip()
        if configured_binary:
            binary_path = os.path.abspath(os.path.expanduser(configured_binary))
            if os.path.exists(binary_path):
                options.binary_location = binary_path
            else:
                logger.warning(f"配置的浏览器 binary 不存在: {binary_path}")
        else:
            default_edge_binary = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
            if os.path.exists(default_edge_binary):
                options.binary_location = default_edge_binary
        return options

    def _start_webdriver(self, options: Options):
        try:
            driver = webdriver.Chrome(options=options)
            return driver
        except Exception as selenium_manager_error:
            # A session error can occur after Chrome has opened. Only a missing
            # driver is safe to resolve again for the dedicated BS window.
            if self._keep_task_tab and not isinstance(selenium_manager_error, NoSuchDriverException):
                raise
            logger.warning(
                f"Selenium Manager 初始化失败，尝试 webdriver_manager: {selenium_manager_error}"
            )
            service = Service(ChromeDriverManager().install())
            driver = webdriver.Chrome(service=service, options=options)
            return driver

    def _start_edge_webdriver(self, options: EdgeOptions):
        try:
            driver = webdriver.Edge(options=options)
            return driver
        except Exception as selenium_manager_error:
            logger.warning(
                f"Selenium Manager 初始化 Edge 失败，尝试 webdriver_manager: {selenium_manager_error}"
            )
            service = EdgeService(EdgeChromiumDriverManager().install())
            driver = webdriver.Edge(service=service, options=options)
            return driver

    def _is_existing_browser_running(self) -> bool:
        port_from_file = self._read_devtools_active_port()
        if port_from_file is not None:
            return True
        if self._is_debugger_reachable():
            return True
        if self._is_edge():
            commands = [
                ["pgrep", "-f", "Microsoft Edge"],
                ["pgrep", "-f", "msedge"],
                ["pgrep", "-f", "edge"],
            ]
        else:
            commands = [
                ["pgrep", "-f", "Google Chrome"],
                ["pgrep", "-f", "chrome"],
            ]
        for cmd in commands:
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                if result.returncode == 0 and (result.stdout or "").strip():
                    return True
            except Exception:
                continue
        return False

    def _is_debugger_reachable(self, port: Optional[int] = None) -> bool:
        effective_port = int(port or self.remote_debugging_port)
        try:
            with socket.create_connection(
                (self.remote_debugging_host, effective_port), timeout=1.5
            ):
                pass
        except Exception:
            return False
        return True

    def _attach_existing_chromium(self):
        browser_name = self._chromium_browser_name()
        attach_error = None
        logger.info(f"use_existing_browser=true，尝试复用已打开的{browser_name}")
        try:
            if not self._is_existing_browser_running():
                raise RuntimeError(f"未检测到正在运行的{browser_name}。")

            if not self._is_debugger_reachable():
                found_port = self._find_available_debugger_port()
                if found_port is not None and found_port != self.remote_debugging_port:
                    logger.info(
                        f"检测到可用调试端口 {self.remote_debugging_host}:{found_port}，将自动切换连接"
                    )
                    self.remote_debugging_port = found_port
                elif found_port is None:
                    launch_hint = (
                        "open -na 'Microsoft Edge' --args --remote-debugging-port=9222"
                        if self._is_edge()
                        else "open -na 'Google Chrome' --args --remote-debugging-port=9222"
                    )
                    raise RuntimeError(
                        f"检测到{browser_name}在运行，但无法连接调试端口 "
                        f"{self.remote_debugging_host}:{self.remote_debugging_port}。"
                        f"请用远程调试参数启动，例如：{launch_hint}"
                    )

            if self._is_edge():
                self.driver = self._start_edge_webdriver(self._create_edge_attach_options())
            else:
                self.driver = self._start_webdriver(self._create_attach_options())
            self._attached_existing_browser = True
            logger.info(f"已连接到现有{browser_name}会话")
            return
        except Exception as e:
            attach_error = e
            logger.warning(f"复用现有{browser_name}失败: {e}")

        if not self.driver:
            if not self.attach_fallback_to_managed:
                raise RuntimeError(f"连接现有{browser_name}失败: {attach_error}") from attach_error
            logger.warning(f"已自动降级到托管{browser_name}模式（会新开自动化窗口）")
            self._init_managed_driver()

    def _find_available_debugger_port(self) -> Optional[int]:
        port_from_file = self._read_devtools_active_port()
        if port_from_file is not None and self._is_debugger_reachable(port_from_file):
            return port_from_file
        start = self.remote_debugging_port
        end = self.remote_debugging_port + self.debug_port_scan_range
        for port in range(start, end + 1):
            if self._is_debugger_reachable(port):
                return port
        return None

    def _read_devtools_active_port(self) -> Optional[int]:
        if not self.user_data_dir:
            return None
        port_file = os.path.join(
            os.path.abspath(os.path.expanduser(self.user_data_dir)), "DevToolsActivePort"
        )
        try:
            with open(port_file, "r", encoding="utf-8") as f:
                first_line = (f.readline() or "").strip()
            return int(first_line) if first_line else None
        except Exception:
            return None

    def _init_managed_driver(self):
        attempts = []
        if self.user_data_dir:
            configured_root = os.path.abspath(os.path.expanduser(self.user_data_dir))
            attempts.append(
                {
                    "label": "配置资料目录",
                    "profile_root": configured_root,
                    "profile_directory": self.profile_directory,
                    "ephemeral": False,
                }
            )

        # Let Chrome manage the account lock. Never replace a configured
        # profile with a temporary one when it is busy.
        temp_root = None
        if not self.user_data_dir:
            temp_root = tempfile.mkdtemp(prefix=self._profile_prefix())
            attempts.append(
                {
                    "label": "临时资料目录",
                    "profile_root": temp_root,
                    "profile_directory": None,
                    "ephemeral": True,
                }
            )

        last_error = None
        for attempt in attempts:
            label = attempt["label"]
            profile_root = attempt["profile_root"]
            profile_directory = attempt["profile_directory"]
            ephemeral = attempt["ephemeral"]
            try:
                logger.info(f"尝试使用{label}启动{self._chromium_browser_name()}")
                if self._is_edge():
                    options = self._create_edge_options(
                        profile_root=profile_root, profile_directory=profile_directory
                    )
                    self.driver = self._start_edge_webdriver(options)
                else:
                    options = self._create_options(
                        profile_root=profile_root, profile_directory=profile_directory
                    )
                    self.driver = self._start_webdriver(options)

                if ephemeral:
                    self._ephemeral_profile_dir = profile_root
                else:
                    self._ephemeral_profile_dir = None
                    if temp_root and os.path.isdir(temp_root):
                        shutil.rmtree(temp_root, ignore_errors=True)
                last_error = None
                break
            except Exception as e:
                last_error = e
                logger.warning(f"使用{label}启动失败: {e}")
                try:
                    if self.driver:
                        self.driver.quit()
                except Exception:
                    pass
                self.driver = None
                if ephemeral and os.path.isdir(profile_root):
                    shutil.rmtree(profile_root, ignore_errors=True)

        if not self.driver:
            raise RuntimeError(f"{self._chromium_browser_name()} 初始化失败: {last_error}")

    def _boss_profile_busy(self) -> bool:
        """A lock alone may be stale. Let Chrome decide unless its owner is unambiguous."""
        if not (self._keep_task_tab and self.browser_type == "chrome" and self.user_data_dir
                and sys.platform in ("darwin", "linux")):
            return False
        profile = os.path.abspath(os.path.expanduser(self.user_data_dir))
        lock = os.path.join(profile, "SingletonLock")
        try:
            owner = os.readlink(lock)
            host, _, pid = owner.rpartition("-")
            if host != socket.gethostname() or not re.fullmatch(r"[1-9][0-9]{0,9}", pid):
                return False

            def process_field(field):
                return subprocess.check_output(
                    ["ps", "-ww", "-p", pid, "-o", field + "="], text=True,
                    stderr=subprocess.DEVNULL, timeout=2,
                ).strip()

            name = os.path.basename(process_field("comm"))
            if name not in {"Google Chrome", "Google Chrome for Testing", "chrome",
                            "google-chrome", "google-chrome-stable", "Chromium", "chromium", "chromium-browser"}:
                return False
            command = process_field("args")
            return (not re.search(r"(?:^|\s)--type(?:=|\s)", command)
                    and re.search(r"(?:^|\s)--user-data-dir=" + re.escape(profile) + r"(?=$|\s--)", command) is not None
                    and os.readlink(lock) == owner)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return False

    def init_driver(self, *_args, **_kwargs):
        if self._keep_task_tab and self.driver is not None:
            self._ensure_task_window()
            return
        if self._boss_profile_busy():
            raise BossProfileBusy("上一次的 BS 专用 Chrome 仍在运行")
        if self.browser_type == "safari":
            self._init_safari_driver()
            return

        version_main = self.chrome_version_main or self._detect_chrome_major_version()
        if version_main:
            logger.info(f"检测到 {self._chromium_browser_name()} 主版本: {version_main}")

        self.close()
        self._cleanup_ephemeral_profile()
        self._attached_existing_browser = False

        if self.use_existing_browser:
            self._attach_existing_chromium()
        else:
            self._init_managed_driver()

        self.driver.set_page_load_timeout(self.wait_timeout)
        self.driver.implicitly_wait(max(0.0, self.implicit_wait_seconds))
        self._bind_task_window()
        self._install_browser_compat()
        self._first_navigation = self._keep_task_tab and self.browser_type == "chrome"
        self.boss_login_opened = False
        self._boss_entry_ready_after = 0.0
        logger.info("浏览器初始化完成")

    def _install_browser_compat(self):
        if self.browser_type not in ("chrome", "edge") or not self.driver:
            return
        try:
            self.driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _BROWSER_COMPAT_SCRIPT},
            )
        except Exception as e:
            logger.debug(f"注册页面兼容脚本失败: {e}")

    def _init_safari_driver(self):
        self.close()
        self._attached_existing_browser = False

        logger.info("正在初始化 Safari 浏览器...")
        try:
            options = self._create_safari_options()
            self.driver = self._start_safari_driver(options)
            self.driver.set_page_load_timeout(self.wait_timeout)
            self.driver.implicitly_wait(max(0.0, self.implicit_wait_seconds))
            self._bind_task_window()
            logger.info("Safari 浏览器初始化完成")
        except Exception as e:
            logger.error(f"Safari 浏览器初始化失败: {e}")
            raise RuntimeError(f"Safari 浏览器初始化失败: {e}")

    def _bind_task_window(self):
        if self._keep_task_tab and self._task_window_handle is not None:
            self._ensure_task_window()
            return
        if not self.driver:
            self._task_window_handle = None
            return
        try:
            self._task_window_handle = self.driver.current_window_handle
        except Exception:
            self._task_window_handle = None

    def _ensure_task_window(self):
        if self._keep_task_tab:
            # Never adopt another tab if the original login tab disappears.
            if not self.task_window_open():
                raise RuntimeError("原任务标签页已关闭或不可用，请在工作台检查任务状态")
            return
        if not self.driver:
            return
        try:
            handles = list(self.driver.window_handles)
        except Exception:
            return
        if not handles:
            return
        try:
            current = self.driver.current_window_handle
        except Exception:
            current = None

        if current and current != self._task_window_handle:
            if self._task_window_handle in handles:
                try:
                    self.driver.switch_to.window(self._task_window_handle)
                except Exception:
                    pass
            elif handles:
                self._task_window_handle = handles[0]
                try:
                    self.driver.switch_to.window(self._task_window_handle)
                except Exception:
                    pass
            return

        if self._task_window_handle not in handles:
            if handles:
                self._task_window_handle = handles[0]
                try:
                    self.driver.switch_to.window(self._task_window_handle)
                except Exception:
                    pass

    def adopt_latest_window(self) -> bool:
        if self._keep_task_tab or not self.driver:
            return False
        try:
            handles = list(self.driver.window_handles)
        except Exception:
            return False
        if not handles:
            return False
        latest = handles[-1]
        if latest == self._task_window_handle:
            return False
        try:
            self.driver.switch_to.window(latest)
            self._task_window_handle = latest
            logger.info("已切换到最新浏览器窗口")
            return True
        except Exception as e:
            logger.debug(f"切换到最新窗口失败: {e}")
            return False

    def is_session_alive(self) -> bool:
        if not self.driver:
            return False
        if self._keep_task_tab:
            return self.task_window_open()
        try:
            _ = self.driver.current_url
            return True
        except Exception:
            return False

    def task_window_open(self) -> bool:
        """Check the original window without focusing a tab or reading the login form."""
        if not self.driver:
            return False
        try:
            handles = self.driver.window_handles
            if self._keep_task_tab:
                return (self._task_window_handle in handles
                        and self.driver.current_window_handle == self._task_window_handle)
            return self._task_window_handle in handles if self._task_window_handle else bool(handles)
        except Exception:
            return False

    @staticmethod
    def _is_new_tab(address: str) -> bool:
        return address in ("chrome://newtab", "chrome://new-tab-page", "chrome://new-tab-page-third-party",
                           "chrome-search://local-ntp") or address.startswith("chrome-search://local-ntp/")

    @staticmethod
    def _blank_url_reason(url: str) -> Optional[str]:
        address = (url or "").split("#", 1)[0].split("?", 1)[0].rstrip("/").lower()
        if address in ("", "about:blank", "data:,"):
            return "空白地址"
        if address.startswith("chrome-error:"):
            return "浏览器加载错误"
        if Browser._is_new_tab(address):
            return "Chrome 新标签页"
        return None

    @staticmethod
    def is_blank_url(url: str) -> bool:
        return Browser._blank_url_reason(url) is not None

    def _boss_page_issue(self) -> Optional[str]:
        """Classify only the assigned tab. Do not log URLs or login page contents."""
        if not self.task_window_open():
            return "原标签页不可用"
        try:
            current = self.driver.current_url
            if not self.is_boss_url(current):
                return self._blank_url_reason(current)
            empty = self.driver.execute_script("""
                if (document.readyState !== 'complete') return false;
                if (document.body?.innerText?.trim()) return false;
                return ![...document.querySelectorAll('form, input, iframe, button, canvas, img, video')]
                    .some(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
            """)
            return "官网文档为空" if empty is True else None
        except Exception:
            return "暂时无法读取标签页"

    def boss_page_blank(self) -> bool:
        reason = self._boss_page_issue()
        if reason and reason != self._last_blank_reason:
            logger.info("BS 页面未显示，{}", reason)
        self._last_blank_reason = reason
        return reason is not None

    def ensure_session(self) -> bool:
        if self.is_session_alive():
            return True
        if self._keep_task_tab:
            return False
        logger.warning("浏览器会话不可用，尝试重建...")
        try:
            self.close()
        except Exception:
            pass
        try:
            self.init_driver()
            return self.is_session_alive()
        except Exception as e:
            logger.error(f"重建浏览器会话失败: {e}")
            return False

    @staticmethod
    def is_liepin_url(url: str) -> bool:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return parsed.scheme == "https" and (host == "liepin.com" or host.endswith(".liepin.com"))

    def open_liepin_login(self):
        # The marketing homepage can leave a visible Chrome tab on about:blank.
        # Keep an existing login or verification page intact.
        if not self.is_liepin_url(self.get_current_url()):
            self.open_url("https://www.liepin.com/user/login")

    def boss_entry_settling(self) -> bool:
        """A freshly rendered page can still leave the tab before it is usable."""
        return time.monotonic() < self._boss_entry_ready_after

    def open_url(self, url: str, *, manual_login: bool = False):
        if manual_login and not (self._keep_task_tab and self.browser_type == "chrome" and url == boss.LOGIN_URL):
            raise ValueError("仅支持在 BS 专用窗口打开登录页")
        if not self._keep_task_tab:
            if not self.ensure_session():
                raise RuntimeError("浏览器会话初始化失败")
            self._bind_task_window()
        self._ensure_task_window()
        first = self._first_navigation
        self._first_navigation = False
        detail = boss.matches_job_url(url, boss.job_id_from_url(url))
        boss_entry = self._keep_task_tab and self.browser_type == "chrome" and (
            url in (boss.HOME_URL, boss.LOGIN_URL) or (first and detail)
        )
        if boss_entry:
            # Only the first load is automatic. A user can explicitly open the
            # sign-in page again on the original empty tab. Check at dispatch
            # time so a login or verification page is never intentionally replaced.
            current = self.driver.current_url
            if not first and not (manual_login and not self.boss_login_opened):
                return
            if not (current in ("about:blank", "data:,") or self._is_new_tab(current.rstrip("/"))):
                return
            self.boss_login_opened = url == boss.LOGIN_URL
        logger.info(f"正在打开URL: {url}")

        if self._liepin:
            # Never replace a login/verification page or restart Chrome on
            # navigation failure. A redirect can briefly report about:blank.
            try:
                self.driver.get(url)
            except TimeoutException:
                # Subresources may time out even when the login form is usable.
                if self.driver.current_url != url:
                    raise
            try:
                WebDriverWait(self.driver, min(self.wait_timeout, 5)).until(
                    lambda driver: self.is_liepin_url(driver.current_url)
                )
            except TimeoutException as exc:
                raise RuntimeError("猎聘页面未能打开，请检查网络后重试") from exc
            self._bind_task_window()
            self.random_delay(1, 2)
            return

        # A redirect, time-out or blank tab is not permission to navigate twice
        # or replace the signed-in browser. Leave the window available for checks.
        try:
            self.driver.get(url)
        except TimeoutException:
            if not self.is_boss_url(self.driver.current_url):
                raise
        finally:
            if boss_entry:
                # Previously observed returns within five seconds of loading.
                # Delay accepting a positive login signal, never the navigation
                # itself, a verification prompt, or the user's Stop action.
                self._boss_entry_ready_after = time.monotonic() + 6.0
        if self.is_boss_url(url):
            try:
                WebDriverWait(self.driver, min(self.wait_timeout, 5)).until(
                    lambda driver: self.is_boss_url(driver.current_url)
                )
            except TimeoutException as exc:
                raise RuntimeError("BS 页面未能打开，请在浏览器中检查页面") from exc
        self._bind_task_window()
        if not detail:
            self.random_delay(1, 2)

    @staticmethod
    def is_boss_url(url: str) -> bool:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and (host == "zhipin.com" or host.endswith(".zhipin.com")))

    def save_cookies(self):
        if not self.is_session_alive():
            logger.warning("浏览器会话不可用，跳过保存Cookies")
            return False
        try:
            cookies = self.driver.get_cookies()
            os.makedirs(os.path.dirname(self.cookies_file), exist_ok=True)
            with open(self.cookies_file, "wb") as f:
                pickle.dump(cookies, f)
            logger.info("Cookies已保存")
            return True
        except Exception as e:
            logger.warning(f"保存Cookies失败: {e}")
            return False

    def load_cookies(self) -> bool:
        if not os.path.exists(self.cookies_file):
            return False
        try:
            with open(self.cookies_file, "rb") as f:
                cookies = pickle.load(f)
            for cookie in cookies:
                if "domain" in cookie:
                    cookie.pop("domain", None)
                if "sameSite" in cookie and cookie["sameSite"] not in [
                    "Strict",
                    "Lax",
                    "None",
                ]:
                    cookie["sameSite"] = "Lax"
                try:
                    self.driver.add_cookie(cookie)
                except Exception:
                    pass
            logger.info("Cookies已加载")
            return True
        except Exception as e:
            logger.warning(f"加载Cookies失败: {e}")
            return False

    def clear_cookies(self):
        if os.path.exists(self.cookies_file):
            os.remove(self.cookies_file)
            logger.info("Cookies已清除")

    def random_delay(self, min_sec: float = 1, max_sec: float = 3):
        if self.anti_detect.get("random_delay", True):
            delay = random.uniform(min_sec, max_sec)
            time.sleep(delay)

    def human_scroll(self, distance: int = 300):
        self._ensure_task_window()
        if not self.anti_detect.get("human_like_scroll", True):
            self.driver.execute_script(f"window.scrollBy(0, {distance});")
            return

        try:
            steps = random.randint(5, 12)
            base_step_distance = distance // steps

            for i in range(steps):
                variation = random.uniform(0.8, 1.2)
                scroll_amount = int(
                    base_step_distance * variation + random.randint(-15, 15)
                )

                if i == steps - 1:
                    scroll_amount = distance - sum(
                        int(
                            base_step_distance * random.uniform(0.8, 1.2)
                            + random.randint(-15, 15)
                        )
                        for _ in range(i)
                    )

                self.driver.execute_script(f"window.scrollBy(0, {scroll_amount});")

                if i < steps - 1:
                    delay = random.uniform(0.03, 0.12)
                    time.sleep(delay)
                    if random.random() < 0.15:
                        time.sleep(random.uniform(0.1, 0.3))
        except Exception:
            self.driver.execute_script(f"window.scrollBy(0, {distance});")

    def _bezier_curve(
        self, start: Tuple[int, int], end: Tuple[int, int], control_points: int = 2
    ) -> List[Tuple[int, int]]:
        """生成贝塞尔曲线轨迹点"""
        points = [start]

        distance = math.sqrt((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2)
        num_points = max(10, int(distance / 8))

        for i in range(1, num_points):
            t = i / num_points

            if control_points == 2:
                ctrl1 = (
                    start[0] + (end[0] - start[0]) * 0.25 + random.randint(-40, 40),
                    start[1] + (end[1] - start[1]) * 0.25 + random.randint(-40, 40),
                )
                ctrl2 = (
                    start[0] + (end[0] - start[0]) * 0.75 + random.randint(-40, 40),
                    start[1] + (end[1] - start[1]) * 0.75 + random.randint(-40, 40),
                )

                x = (
                    (1 - t) ** 3 * start[0]
                    + 3 * (1 - t) ** 2 * t * ctrl1[0]
                    + 3 * (1 - t) * t**2 * ctrl2[0]
                    + t**3 * end[0]
                )
                y = (
                    (1 - t) ** 3 * start[1]
                    + 3 * (1 - t) ** 2 * t * ctrl1[1]
                    + 3 * (1 - t) * t**2 * ctrl2[1]
                    + t**3 * end[1]
                )
            else:
                ctrl = (
                    start[0] + (end[0] - start[0]) * 0.5 + random.randint(-60, 60),
                    start[1] + (end[1] - start[1]) * 0.5 + random.randint(-60, 60),
                )
                x = (1 - t) ** 2 * start[0] + 2 * (1 - t) * t * ctrl[0] + t**2 * end[0]
                y = (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * ctrl[1] + t**2 * end[1]

            points.append((int(x), int(y)))

        points.append(end)
        return points

    def human_move_to_element(self, element):
        self._ensure_task_window()
        if not self.anti_detect.get("random_mouse_move", True):
            ActionChains(self.driver).move_to_element(element).perform()
            return

        actions = ActionChains(self.driver)
        try:
            rect = self.driver.execute_script(
                """
                const rect = arguments[0].getBoundingClientRect();
                return {
                    x: rect.x + window.scrollX + rect.width / 2,
                    y: rect.y + window.scrollY + rect.height / 2,
                    width: rect.width,
                    height: rect.height
                };
            """,
                element,
            )

            if not rect:
                ActionChains(self.driver).move_to_element(element).perform()
                return

            target_x = int(rect["x"]) + random.randint(-3, 3)
            target_y = int(rect["y"]) + random.randint(-3, 3)

            start_x, start_y = self._last_mouse_pos

            trajectory = self._bezier_curve((start_x, start_y), (target_x, target_y))

            current_x, current_y = start_x, start_y
            for i, (x, y) in enumerate(trajectory):
                dx = x - current_x
                dy = y - current_y
                if dx != 0 or dy != 0:
                    actions.move_by_offset(dx, dy)
                    actions.pause(random.uniform(0.002, 0.015))
                current_x, current_y = x, y

            actions.perform()
            self._last_mouse_pos = (target_x, target_y)

            time.sleep(random.uniform(0.05, 0.15))

        except Exception as e:
            logger.debug(f"贝塞尔曲线移动失败: {e}，使用默认移动")
            try:
                ActionChains(self.driver).move_to_element(element).perform()
            except:
                pass

    def human_click(self, element):
        self.human_move_to_element(element)
        self.random_delay(0.1, 0.3)

        if random.random() < 0.08:
            time.sleep(random.uniform(0.1, 0.25))

        try:
            element.click()
        except Exception:
            ActionChains(self.driver).click(element).perform()

        self.random_delay(0.3, 0.8)

    def human_type(self, element, text: str, interrupt_checker=None):
        self.human_move_to_element(element)
        if interrupt_checker:
            interrupt_checker("输入消息前")
        element.click()
        time.sleep(random.uniform(0.1, 0.2))

        for i, char in enumerate(text):
            if interrupt_checker:
                interrupt_checker("输入消息中")
            element.send_keys(char)

            delay = random.uniform(0.03, 0.12)
            if char in " \n":
                delay *= 1.3
            if random.random() < 0.05:
                delay += random.uniform(0.1, 0.3)

            time.sleep(delay)

    def simulate_reading(self, min_seconds: float = 2.0, max_seconds: float = 5.0):
        """模拟阅读行为：滚动、鼠标移动、停顿"""
        duration = random.uniform(min_seconds, max_seconds)
        start_time = time.time()

        while time.time() - start_time < duration:
            action = random.choice(["scroll", "jitter", "pause"])

            if action == "scroll":
                self.human_scroll(random.randint(-80, 80))
            elif action == "jitter":
                self._mouse_jitter()
            else:
                time.sleep(random.uniform(0.1, 0.4))

    def _mouse_jitter(self):
        """鼠标微小抖动"""
        try:
            actions = ActionChains(self.driver)
            for _ in range(random.randint(1, 2)):
                x = random.randint(-15, 15)
                y = random.randint(-15, 15)
                actions.move_by_offset(x, y)
                time.sleep(random.uniform(0.01, 0.03))
            actions.perform()
        except:
            pass

    def wait_for_element(
        self, by: By, value: str, timeout: int = None
    ) -> Optional[object]:
        self._ensure_task_window()
        timeout = timeout or self.wait_timeout
        try:
            wait = WebDriverWait(self.driver, timeout)
            element = wait.until(EC.presence_of_element_located((by, value)))
            return element
        except TimeoutException:
            return None

    def wait_for_clickable(
        self, by: By, value: str, timeout: int = None, *, unique: bool = False
    ) -> Optional[object]:
        self._ensure_task_window()

        def single_visible(driver):
            # A hidden mobile/desktop duplicate may precede the live control.
            # Never guess between two visible candidates.
            try:
                candidates = [
                    el for el in driver.find_elements(by, value)
                    if el.is_displayed() and el.is_enabled()
                    and el.get_attribute("aria-disabled") != "true"
                ]
            except StaleElementReferenceException:
                return False
            return candidates[0] if len(candidates) == 1 else False

        try:
            wait = WebDriverWait(self.driver, timeout or self.wait_timeout)
            return wait.until(single_visible if unique else EC.element_to_be_clickable((by, value)))
        except TimeoutException:
            return None

    def find_element_safe(self, by: By, value: str):
        self._ensure_task_window()
        try:
            return self.driver.find_element(by, value)
        except NoSuchElementException:
            return None

    def find_elements_safe(self, by: By, value: str) -> list:
        self._ensure_task_window()
        try:
            return self.driver.find_elements(by, value)
        except NoSuchElementException:
            return []

    def get_page_source(self) -> str:
        if not self.is_session_alive():
            raise RuntimeError("浏览器会话不可用，无法获取页面源码")
        self._ensure_task_window()
        return self.driver.page_source

    def get_current_url(self) -> str:
        if not self.is_session_alive():
            raise RuntimeError("浏览器会话不可用，无法获取当前URL")
        self._ensure_task_window()
        return self.driver.current_url

    def refresh(self):
        self._ensure_task_window()
        self.driver.refresh()
        self.random_delay(1, 2)

    def back(self):
        self._ensure_task_window()
        self.driver.back()
        self.random_delay(1, 2)

    def execute_script(self, script: str, *args):
        self._ensure_task_window()
        return self.driver.execute_script(script, *args)

    def close(self):
        if self.driver:
            try:
                if self._attached_existing_browser:
                    # 不关闭用户已有Chrome，仅断开自动化连接。
                    try:
                        self.driver.service.stop()
                    except Exception:
                        pass
                else:
                    self.driver.quit()
            except Exception:
                pass
            self.driver = None
            self._attached_existing_browser = False
            self._task_window_handle = None
            logger.info("浏览器已关闭")
        self._cleanup_ephemeral_profile()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def load_proxy_list(self, proxy_file: str = "data/proxies.txt"):
        if not os.path.exists(proxy_file):
            logger.warning(f"代理文件不存在: {proxy_file}")
            return

        try:
            with open(proxy_file, "r", encoding="utf-8") as f:
                self.proxy_list = [line.strip() for line in f if line.strip()]
            logger.info(f"已加载 {len(self.proxy_list)} 个代理")
        except Exception as e:
            logger.error(f"加载代理列表失败: {e}")

    def rotate_proxy(self):
        if not self.proxy_rotate_enabled or not self.proxy_list:
            return False

        self.request_count += 1
        if self.request_count < self.proxy_rotate_after:
            return False

        self.request_count = 0
        proxy = random.choice(self.proxy_list)

        try:
            if ":" in proxy:
                host, port = proxy.split(":")
                self.proxy_host = host
                self.proxy_port = int(port)
            else:
                logger.warning(f"代理格式错误: {proxy}")
                return False

            logger.info(f"切换到代理: {self.proxy_host}:{self.proxy_port}")
            return True
        except Exception as e:
            logger.error(f"切换代理失败: {e}")
            return False

    def get_current_proxy(self) -> str:
        if not self.proxy_enabled or not self.proxy_host:
            return ""
        return f"{self.proxy_type}://{self.proxy_host}:{self.proxy_port}"

    def _create_safari_options(self) -> SafariOptions:
        options = SafariOptions()
        if self.browser_config.get("headless"):
            options.add_argument("--headless")
        window_size = self.browser_config.get("window_size", [1920, 1080])
        options.add_argument(f"--window-size={window_size[0]},{window_size[1]}")

        user_agent = self.browser_config.get("user_agent")
        if user_agent:
            options.add_argument(f"--user-agent={user_agent}")

        if self.browser_config.get("useAutomationExtension") == False:
            options.add_argument("--disable-automation")

        return options

    def _start_safari_driver(self, options: SafariOptions):
        try:
            driver = webdriver.Safari(options=options)
            logger.info("Safari WebDriver 初始化成功")
            return driver
        except Exception as e:
            logger.error(f"Safari WebDriver 初始化失败: {e}")
            raise RuntimeError(f"Safari 浏览器初始化失败: {e}")
