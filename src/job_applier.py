import json
import os
import random
import re
import time
from datetime import datetime
from glob import glob
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from loguru import logger
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from .ai_assistant import ApplyAIAssistant
from .browser import Browser
from .browser_actions import BrowserActionExecutor
from .boss_agent import BossAgent, create_boss_agent
from .boss_local_state import classify_chat_button, resume_delivery_confirmed
from .database import Database


class JobApplier:
    BOSS_CHAT_BUTTON_SELECTOR = (
        ".op-btn.op-btn-chat, .start-chat-btn, "
        'a[ka="job-detail-start-chat"], button[ka="job-detail-start-chat"], '
        '[class*="start-chat"], [class*="op-btn-chat"]'
    )

    def __init__(self, config: dict, browser: Browser, db: Database):
        self.config = config
        self.apply_config = config.get("apply", {})
        self.search_config = config.get("search", {})
        self.human_like_config = config.get("human_like", {})
        self.browser_config = config.get("browser", {})

        self.browser = browser
        self.db = db
        self.platform = self._normalize_platform(
            self.search_config.get("platform", "boss")
        )
        self.base_url = self._platform_base_url(self.platform)
        self._should_stop = False
        self._current_job_deadline: Optional[float] = None
        self._progress_callback: Optional[Callable[[str], None]] = None
        self.last_failure_reason: str = ""
        self.last_skip_reason: str = ""
        self.last_job_metrics: Dict = {}

        # OpenClaw-style safety gates.
        self.min_score = float(self.apply_config.get("min_score", 0))
        self.dry_run = bool(self.apply_config.get("dry_run", False))
        self.require_confirmation = bool(
            self.apply_config.get("require_confirmation", False)
        )
        self.job_timeout_seconds = int(
            self.apply_config.get("job_timeout_seconds", 420) or 0
        )
        self.resume_file = self._resolve_resume_file()
        self.require_configured_resume = bool(self.resume_file)
        self.boss_use_common_greeting = bool(
            self.apply_config.get("boss_use_common_greeting", False)
        )
        self.boss_common_greeting_index = max(
            0, int(self.apply_config.get("boss_common_greeting_index", 0) or 0)
        )
        self.boss_select_resume_before_greeting = bool(
            self.apply_config.get("boss_select_resume_before_greeting", False)
        )

        self.ai_assistant = ApplyAIAssistant(config)
        self.browser_actions = BrowserActionExecutor(
            browser, stop_checker=self._raise_if_interrupted
        )

        self.boss_agent: Optional[BossAgent] = None
        # Disable BossAgent for now
        # if self.platform == "boss":
        #     ai_enabled = bool(self.apply_config.get("ai", {}).get("enabled", False))
        #     if ai_enabled and self.ai_assistant.client:
        #         self.boss_agent = create_boss_agent(self.browser, self.ai_assistant)
        #         logger.info("BOSS直聘 AI Agent 已启用")

        proxy_config = self.browser_config.get("proxy", {})
        if bool(proxy_config.get("enabled", False)):
            self.browser.load_proxy_list()
            logger.info("代理功能已启用")

    def stop(self):
        """请求停止当前任务"""
        self._should_stop = True
        logger.info("收到停止任务请求")

    def set_progress_callback(self, callback: Optional[Callable[[str], None]]):
        self._progress_callback = callback

    def _set_failure_reason(self, reason: str):
        self.last_failure_reason = (reason or "").strip()

    def _set_skip_reason(self, reason: str):
        self.last_skip_reason = (reason or "").strip()

    def _report_progress(self, message: str):
        logger.info(message)
        if not self._progress_callback:
            return
        try:
            self._progress_callback(message)
        except Exception as exc:
            logger.debug(f"投递进度回调失败: {exc}")

    def _check_stopped(self) -> bool:
        """检查是否应该停止"""
        if self._should_stop:
            self._set_skip_reason("任务已停止")
            logger.info("任务已被停止")
            return True
        return False

    def _is_current_job_timed_out(self) -> bool:
        return bool(
            self._current_job_deadline and time.time() >= self._current_job_deadline
        )

    def _raise_if_interrupted(self, context: str = ""):
        if self._check_stopped():
            raise RuntimeError("任务已停止")
        if self._is_current_job_timed_out():
            timeout_text = (
                f"{self.job_timeout_seconds} 秒"
                if self.job_timeout_seconds > 0
                else "已达到超时阈值"
            )
            suffix = f"（{context}）" if context else ""
            raise TimeoutError(f"单个岗位处理超时：{timeout_text}{suffix}")

    def _normalize_platform(self, platform: str) -> str:
        value = (platform or "").strip().lower()
        if value in {"liepin", "lp"}:
            return "liepin"
        return "boss"

    def _platform_base_url(self, platform: str) -> str:
        if platform == "liepin":
            return "https://www.liepin.com"
        return "https://www.zhipin.com"

    def _extract_liepin_job_id_from_url(self, url: str) -> str:
        if not url:
            return ""
        parsed = urlparse(url)
        path = (parsed.path or "").strip()
        match = re.search(r"/(?:job|a)/(\d+)\.shtml", path)
        if match:
            return match.group(1)
        return ""

    def _normalize_url_for_compare(self, url: str) -> str:
        if not url:
            return ""
        parsed = urlparse(url)
        path = (parsed.path or "").strip().rstrip("/")
        return f"{(parsed.netloc or '').lower()}{path}"

    def _is_same_target_page(self, current_url: str, target_url: str) -> bool:
        current_job_id = self._extract_liepin_job_id_from_url(current_url)
        target_job_id = self._extract_liepin_job_id_from_url(target_url)
        if current_job_id and target_job_id:
            return current_job_id == target_job_id
        return self._normalize_url_for_compare(
            current_url
        ) == self._normalize_url_for_compare(target_url)

    def _resolve_greeting(self, job: Dict, allow_ai: bool = True) -> str:
        reviewed = (job.get("_reviewed_greeting") or job.get("_ai_message") or "").strip()
        if reviewed:
            return reviewed
        configured = (self.apply_config.get("greeting") or "").strip()
        if configured:
            return configured

        # Backward compatibility: only use AI when explicitly enabled and no configured text.
        ai_enabled = bool(self.apply_config.get("ai", {}).get("enabled", False))
        auto_greet = bool(self.apply_config.get("auto_greet", False))
        if allow_ai and ai_enabled and auto_greet:
            return self.ai_assistant.generate_message(job)
        return "您好，我对这个职位很感兴趣。"

    def _resolve_resume_file(self) -> str:
        raw = str(self.apply_config.get("resume_file") or "").strip()
        if not raw:
            return ""
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = (Path(__file__).resolve().parent.parent / candidate).resolve()
        return str(candidate)

    def _upload_resume_via_file_input(self) -> bool:
        if not self.resume_file or not os.path.exists(self.resume_file):
            return False
        try:
            file_inputs = self.browser.find_elements_safe(
                By.CSS_SELECTOR, "input[type='file']"
            )
        except Exception:
            file_inputs = []
        for inp in file_inputs:
            try:
                inp.send_keys(self.resume_file)
                time.sleep(random.uniform(1, 2))
                logger.info(f"已上传简历文件: {self.resume_file}")
                return True
            except Exception:
                continue
        return False

    def _try_upload_configured_resume(self) -> bool:
        if not self.require_configured_resume:
            return False
        if not self.resume_file or not os.path.exists(self.resume_file):
            logger.error(f"配置的简历文件不存在: {self.resume_file}")
            return False

        # First try direct file input upload.
        if self._upload_resume_via_file_input():
            return True

        # Then try opening upload dialogs/buttons and retry file input.
        trigger_selectors = [
            ".upload-resume-btn",
            ".btn-upload-resume",
            "button[data-selector='upload-resume']",
            "input[accept*='.pdf']",
        ]
        for selector in trigger_selectors:
            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "css",
                    "selector": selector,
                    "timeout": 2,
                }
            )
            if click.get("ok", False):
                time.sleep(random.uniform(0.6, 1.2))
                if self._upload_resume_via_file_input():
                    return True

        trigger_xpaths = [
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '上传简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '附件简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '本地上传')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '上传附件')]",
        ]
        for selector in trigger_xpaths:
            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "xpath",
                    "selector": selector,
                    "timeout": 2,
                }
            )
            if click.get("ok", False):
                time.sleep(random.uniform(0.6, 1.2))
                if self._upload_resume_via_file_input():
                    return True

        return False

    def _refresh_with_random_wait(
        self,
        scene: str,
        min_key: str = "refresh_wait_min",
        max_key: str = "refresh_wait_max",
        default_min: int = 8,
        default_max: int = 15,
    ):
        min_wait = int(self.search_config.get(min_key, default_min))
        max_wait = int(self.search_config.get(max_key, default_max))
        if max_wait < min_wait:
            min_wait, max_wait = max_wait, min_wait
        wait_seconds = random.uniform(min_wait, max_wait)
        logger.info(f"{scene}：等待 {wait_seconds:.1f} 秒后刷新页面")

        # 分段睡眠，每秒检查是否停止
        elapsed = 0
        while elapsed < wait_seconds:
            self._raise_if_interrupted(scene)
            time.sleep(1)
            elapsed += 1

        try:
            self.browser.refresh()
            WebDriverWait(self.browser.driver, 20).until(
                lambda d: "加载中" not in d.page_source
            )
            time.sleep(1.5)
        except Exception as e:
            logger.warning(f"{scene}刷新后等待失败: {e}")
        return wait_seconds

    def _random_pause(self, min_time: float = None, max_time: float = None):
        if min_time is None:
            min_time = self.human_like_config.get("random_pause_min", 5)
        if max_time is None:
            max_time = self.human_like_config.get("random_pause_max", 15)

        pause_time = random.uniform(min_time, max_time)
        logger.debug(f"随机暂停 {pause_time:.1f} 秒")

        # 分段睡眠，每秒检查是否停止
        elapsed = 0
        while elapsed < pause_time:
            self._raise_if_interrupted("随机暂停")
            time.sleep(1)
            elapsed += 1

    def _liepin_pause(self, min_time: float = 8, max_time: float = 15):
        """猎聘平台专用的短间隔暂停，支持停止检查"""
        min_time = float(self.search_config.get("liepin_pause_min", min_time))
        max_time = float(self.search_config.get("liepin_pause_max", max_time))
        if max_time < min_time:
            min_time, max_time = max_time, min_time
        pause_time = random.uniform(min_time, max_time)
        logger.debug(f"猎聘间隔暂停 {pause_time:.1f} 秒")

        # 分段睡眠，每秒检查是否停止
        elapsed = 0
        while elapsed < pause_time:
            self._raise_if_interrupted("猎聘平台暂停")
            time.sleep(1)
            elapsed += 1
        return pause_time

    def _liepin_micro_pause(self, min_time: float = 0.4, max_time: float = 0.8):
        pause_time = random.uniform(min_time, max_time)
        logger.debug(f"猎聘微等待 {pause_time:.2f} 秒")
        time.sleep(pause_time)

    def _liepin_job_detail_ready(self) -> bool:
        try:
            page_source = self.browser.get_page_source() or ""
            current_url = self.browser.get_current_url() or ""
        except Exception:
            return False

        combined = f"{current_url}\n{page_source}"
        markers = [
            "job-title-box",
            "job-main-title",
            "job-apply-content",
            "job-intro-content",
            "立即沟通",
            "投递简历",
            "聊一聊",
            "/job/",
            "/a/",
        ]
        return any(marker in combined for marker in markers)

    def _wait_for_liepin_job_detail_ready(self, timeout: int = 18) -> bool:
        try:
            WebDriverWait(self.browser.driver, timeout).until(
                lambda _: self._liepin_job_detail_ready()
                or self._is_security_verification_page(
                    self.browser.get_page_source() or ""
                )
            )
            return True
        except Exception as e:
            logger.warning(f"等待猎聘职位详情页稳定超时: {e}")
            return self._liepin_job_detail_ready()

    def _simulate_human_mouse_behavior(self):
        try:
            from selenium.webdriver.common.action_chains import ActionChains

            driver = self.browser.driver

            viewport_width = driver.execute_script("return window.innerWidth")
            viewport_height = driver.execute_script("return window.innerHeight")

            points = []
            num_movements = random.randint(3, 6)
            for _ in range(num_movements):
                x = random.randint(50, viewport_width - 50)
                y = random.randint(50, viewport_height - 50)
                points.append((x, y))

            actions = ActionChains(driver)
            for x, y in points:
                actions.move_by_offset(
                    x - viewport_width // 2, y - viewport_height // 2
                )
                actions.pause(random.uniform(0.1, 0.3))
            actions.perform()

            driver.execute_script("window.scrollBy(0, 0)")
        except Exception as e:
            logger.debug(f"模拟人类鼠标行为失败: {e}")

    def _hover_random_elements(self):
        try:
            from selenium.webdriver.common.action_chains import ActionChains

            driver = self.browser.driver

            hover_selectors = [
                ".job-info",
                ".company-name",
                ".job-title",
                ".salary",
                ".tag-list",
                ".job-detail-section",
            ]

            for selector in hover_selectors:
                elements = driver.find_elements(By.CSS_SELECTOR, selector)
                if elements and random.random() < 0.4:
                    element = random.choice(elements)
                    try:
                        ActionChains(driver).move_to_element(element).pause(
                            random.uniform(0.3, 0.8)
                        ).perform()
                        time.sleep(random.uniform(0.2, 0.5))
                        break
                    except Exception:
                        continue
        except Exception as e:
            logger.debug(f"悬停随机元素失败: {e}")

    def _scroll_page_smoothly(self, direction: str = "down", iterations: int = 3):
        scroll_delay = self.human_like_config.get("page_scroll_delay", 2)

        try:
            for i in range(iterations):
                scroll_amount = random.randint(200, 400)

                if direction == "down":
                    self.browser.driver.execute_script(
                        f"window.scrollBy(0, {scroll_amount});"
                    )
                else:
                    self.browser.driver.execute_script(
                        f"window.scrollBy(0, -{scroll_amount});"
                    )

                current_delay = random.uniform(scroll_delay * 0.5, scroll_delay * 1.5)
                time.sleep(current_delay)

                if i < iterations - 1 and random.random() < 0.2:
                    extra_delay = random.uniform(0.3, 0.8)
                    time.sleep(extra_delay)
        except Exception as e:
            logger.debug(f"滚动页面失败: {e}")

    def login(self) -> bool:
        logger.info("开始登录流程...")
        if not self.browser.is_session_alive() and not self.browser.ensure_session():
            return False

        self._focus_boss_window()
        try:
            current_url = (self.browser.get_current_url() or "").lower()
        except Exception:
            current_url = ""

        if "zhipin.com" in current_url:
            logger.info(f"检测到当前已在BOSS页面，保留现场等待登录: {current_url}")
            if self._looks_like_logged_in_boss_page():
                logger.info("当前BOSS页面已显示登录导航")
                return True
            if self._is_security_verification_page() or self._detect_access_block():
                logger.info("当前处于BOSS验证/风控页面，保持现场等待处理")
                return True
            if self._check_login_status():
                logger.info("当前BOSS页面已登录")
                return True
        else:
            self.browser.open_url(self.base_url)
            time.sleep(5)

        self._focus_boss_window()

        if self.browser.load_cookies():
            logger.info("Cookies已加载，等待页面稳定...")
            time.sleep(3)

            self._focus_boss_window()

            if self._check_login_status():
                logger.info("使用Cookies登录成功")
                return True
            else:
                logger.info("Cookies已过期或无效，需要重新登录")
                logger.info("请在浏览器中手动登录，登录成功后系统会自动检测...")

        logger.info("请手动扫码登录...")
        logger.info("登录后请等待页面完全加载...")

        login_timeout = 300
        start_time = time.time()

        while time.time() - start_time < login_timeout:
            time.sleep(2)
            self._focus_boss_window()
            if self._check_login_status():
                logger.info("检测到登录成功")
                try:
                    self.browser.save_cookies()
                except Exception as e:
                    logger.warning(f"保存Cookies失败: {e}")
                return True

            elapsed = int(time.time() - start_time)
            if elapsed % 30 == 0:
                logger.info(f"等待登录中... ({elapsed}/{login_timeout}秒)")

        logger.error("登录超时，请重试")
        return False

    def _focus_boss_window(self):
        try:
            driver = self.browser.driver
            if not driver:
                return
            for handle in driver.window_handles:
                driver.switch_to.window(handle)
                current_url = (driver.current_url or "").lower()
                if "zhipin.com" in current_url:
                    self.browser._bind_task_window()
                    return
        except Exception as e:
            logger.debug(f"聚焦 BOSS 标签页失败: {e}")

    def _looks_like_logged_in_boss_page(self) -> bool:
        try:
            if not self.browser or not self.browser.driver:
                return False
            text = (
                self.browser.execute_script(
                    "return document.body ? (document.body.innerText || '') : '';"
                )
                or ""
            )
            return "消息" in text and "简历" in text and ("叶先生" in text or "上传附件简历" in text)
        except Exception:
            return False

    def _check_login_status(self) -> bool:
        try:
            time.sleep(2)
            page_source = self.browser.get_page_source()

            user_nav = self.browser.find_elements_safe(
                By.CSS_SELECTOR, ".nav-figure, .user-nav, .geek-nav"
            )
            if user_nav and ("消息" in page_source or "我的" in page_source):
                logger.info("登录状态验证成功")
                return True

            avatar = self.browser.find_elements_safe(
                By.CSS_SELECTOR, ".avatar, .user-avatar, .nav-figure-img"
            )
            if avatar:
                logger.info("登录状态验证成功")
                return True

            login_box_selectors = [
                ".login-box",
                ".login-form",
                ".login-dialog",
                "#login",
                ".signin",
            ]
            for selector in login_box_selectors:
                if self.browser.find_elements_safe(By.CSS_SELECTOR, selector):
                    logger.warning("检测到登录框，仍未登录")
                    return False

            if "登录" in page_source and "注册" in page_source:
                if (
                    "我的" in page_source
                    or "消息" in page_source
                    or "user-avatar" in page_source
                ):
                    logger.info("登录状态验证成功")
                    return True
                logger.warning("页面包含登录/注册链接，但无用户信息")
                return False

            logger.warning("未检测到明确的登录状态")
            return False
        except Exception as e:
            logger.warning(f"检查登录状态失败: {e}")
            return False

    def _is_security_verification_page(self, page_source: str = "") -> bool:
        source_indicators = [
            "安全验证",
            "行为验证",
            "短信验证",
            "verifysms",
            "safe.liepin.com",
        ]
        url_indicators = [
            "verify.html",
            "security.html",
            "/web/passport/zp/verify",
            "/web/user/safe/verify-slider",
            "/web/common/security-check",
            "safe.liepin.com",
        ]
        try:
            current_url = self.browser.get_current_url() or ""
        except Exception:
            current_url = ""

        visible_text = ""
        try:
            if self.browser and self.browser.driver:
                visible_text = (
                    self.browser.execute_script(
                        "return document.body ? (document.body.innerText || '') : '';"
                    )
                    or ""
                )
        except Exception:
            visible_text = ""
        source = (visible_text or page_source or "").lower()
        url = current_url.lower()
        return any(token.lower() in source for token in source_indicators) or any(
            token.lower() in url for token in url_indicators
        )

    def _wait_until_verification_passed(self, target_url: str, page: int):
        max_retry = int(self.search_config.get("security_verify_retry", 2))
        page_label = f"第{page}页" if isinstance(page, int) and page > 0 else "当前流程"
        for attempt in range(1, max_retry + 1):
            wait_seconds = int(
                self.search_config.get("security_verify_wait_seconds", 90)
            )
            poll_seconds = 2
            self._report_progress(
                f"检测到安全验证页（{page_label}），请在浏览器完成验证。"
                f"系统将最多等待 {wait_seconds} 秒 (第 {attempt}/{max_retry} 次)"
            )
            deadline = time.time() + max(5, wait_seconds)

            check_count = 0
            while time.time() < deadline:
                self._raise_if_interrupted("等待人工完成安全验证")
                try:
                    source_now = self.browser.get_page_source()
                    check_count += 1

                    if not self._is_security_verification_page(source_now):
                        logger.info("安全验证已通过，继续抓取职位")
                        time.sleep(random.uniform(1, 2))
                        return

                    if check_count % 5 == 0:
                        try:
                            current_url = self.browser.get_current_url() or ""
                            logger.debug(f"当前URL: {current_url}")
                        except Exception:
                            pass
                except Exception:
                    pass
                time.sleep(poll_seconds)

            try:
                current_url = self.browser.get_current_url() or ""
            except Exception:
                current_url = ""

            if "security-check.html" in current_url:
                logger.info("检测到 security-check 中间页，先回首页再进入职位页")
                self.browser_actions.run_checked(
                    {"action": "navigate", "url": self.base_url}
                )
                self._random_pause(1, 2)

            self.browser_actions.run_checked({"action": "navigate", "url": target_url})
            time.sleep(3)

            refreshed_source = self.browser.get_page_source()
            if not self._is_security_verification_page(refreshed_source):
                logger.info("安全验证已通过，继续抓取职位")
                return

        raise RuntimeError("连续重试后仍停留在安全验证页，已中止本轮任务，避免空跑")

    def _wait_for_manual_verification_if_needed(
        self,
        target_url: str,
        scene: str,
        page: int = 0,
        navigate_to_target: bool = True,
    ) -> bool:
        """If verification page is detected, pause for manual solve and continue."""
        try:
            page_source = self.browser.get_page_source()
        except Exception:
            page_source = ""

        if not self._is_security_verification_page(page_source):
            return True

        logger.warning(f"{scene}：检测到验证码/安全验证，请手动完成后继续")
        if bool(
            self.search_config.get("stop_on_security_verification", True)
        ):
            platform_name = "猎聘" if self.platform == "liepin" else "BOSS直聘"
            reason = f"{platform_name}触发安全验证，已停止当前批次，请手动验证后再恢复"
            self._set_failure_reason(reason)
            logger.error(reason)
            return False

        try:
            self._wait_until_verification_passed(target_url, page)
            if navigate_to_target:
                # Verification may already return to the target page.
                # Re-opening the same protected job page immediately can retrigger SMS verification.
                try:
                    current_url = self.browser.get_current_url() or ""
                except Exception:
                    current_url = ""
                if not self._is_same_target_page(current_url, target_url):
                    self.browser_actions.run_checked(
                        {"action": "navigate", "url": target_url}
                    )
                    time.sleep(1)
                else:
                    logger.info("安全验证通过后已回到目标页，跳过重复导航")
            return True
        except Exception as e:
            logger.error(f"{scene}：安全验证未通过或超时: {e}")
            return False

    def _detect_access_block(self, page_source: str = "") -> Optional[str]:
        markers = [
            "您暂时无法继续访问",
            "已暂时被限制访问",
            "账户存在异常行为",
            "/web/common/403.html",
            "/web/common/error.html?tip=",
        ]
        source = page_source or ""
        try:
            current_url = self.browser.get_current_url() or ""
        except Exception:
            current_url = ""

        combined = f"{current_url}\n{source}"
        if not any(m in combined for m in markers):
            return None

        resume_match = re.search(
            r"将于\\s*(\\d{4}-\\d{2}-\\d{2}\\s*\\d{2}:\\d{2})\\s*恢复正常", source
        )
        resume_time = (
            resume_match.group(1).strip() if resume_match else "页面未提供具体恢复时间"
        )
        return (
            "BOSS风控限制访问：账户或IP已被临时限制。"
            f"预计恢复时间: {resume_time}。请停止自动请求，待恢复后再运行。"
        )

    def search_jobs(self, page: int = 1, browser_first: bool = True) -> List[Dict]:
        if self.platform == "liepin":
            return self._search_jobs_liepin(page)
        return self._search_jobs_boss(page, browser_first)

    def _search_jobs_boss(
        self, page: int = 1, browser_first: bool = True
    ) -> List[Dict]:
        keyword = self.search_config.get("keywords", "")
        city_name = self.search_config.get("city_name", "北京")
        strict_browser = bool(self.search_config.get("strict_browser_search", True))

        city_map = {
            "北京": "101010000",
            "上海": "101020000",
            "深圳": "101280600",
            "广州": "101280100",
            "杭州": "101210100",
            "成都": "101270100",
            "南京": "101230100",
            "苏州": "101230400",
            "武汉": "101200100",
            "西安": "101110100",
            "重庆": "101040100",
            "天津": "101030100",
            "长沙": "101250100",
            "郑州": "101180100",
        }
        city_code = city_map.get(city_name, "101010000")

        encoded_keyword = quote_plus(keyword)
        candidate_urls = [
            f"{self.base_url}/web/geek/jobs?query={encoded_keyword}&city={city_code}&page={page}",
        ]
        if not strict_browser:
            candidate_urls.extend(
                [
                    f"{self.base_url}/job_detail/?query={encoded_keyword}&city={city_code}&page={page}",
                    f"{self.base_url}/web/geek/job?query={encoded_keyword}&city={city_code}&page={page}",
                ]
            )

        logger.info(
            f"搜索职位: {keyword}, 城市: {city_name}, 代码: {city_code}, 页码: {page}"
        )

        def is_job_list_ready(current: str, source: str) -> bool:
            current_l = (current or "").lower()
            source_l = (source or "").lower()
            job_link_hits = source_l.count("/job_detail/")
            on_known_job_page = any(
                token in current_l
                for token in [
                    "/job_detail/",
                    "/web/geek/jobs",
                    "/web/geek/job",
                ]
            )
            has_job_mark = (
                'class="job-info"' in source_l
                or "new_list_job_" in source_l
                or "search_list_job_" in source_l
                or "rcmd_list_job_" in source_l
                or "job-empty" in source_l
                or job_link_hits >= 8
            )
            return has_job_mark and (on_known_job_page or job_link_hits >= 12)

        last_error = None
        if browser_first and self.browser and self.browser_actions:
            for idx, url in enumerate(candidate_urls, start=1):
                logger.info(f"搜索URL[{idx}/{len(candidate_urls)}]: {url}")

                if self.browser.rotate_proxy():
                    logger.info("代理已切换，需要重启浏览器")
                    self.browser.close()
                    self.browser.init_driver()
                    self.browser_actions = BrowserActionExecutor(self.browser)

                try:
                    initial_delay = random.uniform(20, 40)
                    logger.debug(f"初始延迟: {initial_delay:.2f}秒")
                    time.sleep(initial_delay)

                    self.browser_actions.run_checked({"action": "navigate", "url": url})
                    logger.info("等待页面加载...")

                    base_wait = random.uniform(20, 40)
                    time.sleep(base_wait)

                    try:
                        WebDriverWait(self.browser.driver, 25).until(
                            lambda d: "加载中" not in d.page_source
                            and (
                                "job-list" in d.page_source
                                or "job-card" in d.page_source
                                or "job-empty" in d.page_source
                                or "search-result" in d.page_source
                                or "/job_detail/" in d.page_source
                            )
                        )
                    except Exception as e:
                        logger.warning(f"等待页面加载超时: {e}")

                    try:
                        current_url = self.browser.driver.current_url
                        logger.info(f"当前页面URL: {current_url}")
                    except Exception:
                        current_url = ""

                    page_source = self.browser.get_page_source()

                    block_reason = self._detect_access_block(page_source)
                    if block_reason:
                        raise RuntimeError(block_reason)

                    if self._is_security_verification_page(page_source):
                        logger.warning("检测到安全验证页面")
                        if bool(
                            self.search_config.get("stop_on_security_verification", True)
                        ):
                            raise RuntimeError(
                                "BOSS直聘触发安全验证，已停止当前批次，请手动验证后再恢复"
                            )
                        logger.warning("当前配置允许等待人工处理安全验证")
                        if bool(
                            self.search_config.get("fast_fallback_on_security", False)
                        ):
                            raise RuntimeError("检测到安全验证页，触发快速回退")
                        self._wait_until_verification_passed(url, page)
                        self.browser_actions.run_checked(
                            {"action": "navigate", "url": url}
                        )
                        try:
                            WebDriverWait(self.browser.driver, 20).until(
                                lambda d: "加载中" not in d.page_source
                            )
                        except Exception:
                            pass
                        time.sleep(2)
                        try:
                            current_url = self.browser.driver.current_url
                            logger.info(f"验证后页面URL: {current_url}")
                        except Exception:
                            current_url = ""
                        page_source = self.browser.get_page_source()
                        block_reason = self._detect_access_block(page_source)
                        if block_reason:
                            raise RuntimeError(block_reason)
                        if self._is_security_verification_page(page_source):
                            raise RuntimeError("安全验证未通过，已中止")

                    post_load_delay = random.uniform(20, 40)
                    time.sleep(post_load_delay)

                    self._scroll_page_smoothly("down", random.randint(2, 4))
                    time.sleep(random.uniform(20, 40))
                    self._scroll_page_smoothly("up", random.randint(1, 2))

                    if "加载中" in page_source:
                        logger.warning("页面疑似未完全加载，继续等待，不主动刷新页面")
                        try:
                            WebDriverWait(self.browser.driver, 20).until(
                                lambda d: "加载中" not in d.page_source
                            )
                        except Exception:
                            pass
                        time.sleep(3)
                        try:
                            current_url = self.browser.driver.current_url
                            logger.info(f"等待后页面URL: {current_url}")
                        except Exception:
                            current_url = ""
                        page_source = self.browser.get_page_source()

                    if not is_job_list_ready(current_url, page_source):
                        raise RuntimeError(
                            f"当前页面不像职位列表页（当前: {current_url or 'unknown'}）"
                        )

                    try:
                        debug_file = Path(self.config.get("_storage_dir", "logs")) / f"page_source_{page}.html"
                        with open(debug_file, "w", encoding="utf-8") as f:
                            f.write(page_source)
                        logger.debug(f"页面源码已保存到: {debug_file}")
                    except Exception as e:
                        logger.warning(f"保存页面源码失败: {e}")

                    jobs = self._parse_job_list()
                    if jobs:
                        return jobs
                    raise RuntimeError("职位解析结果为空")
                except Exception as e:
                    last_error = e
                    logger.warning(f"搜索URL[{idx}]失败: {e}")
                    if self._is_security_verification_page() or any(
                        marker in str(e)
                        for marker in (
                            "安全验证",
                            "行为验证",
                            "验证码",
                            "限制访问",
                            "账户存在异常行为",
                            "403",
                        )
                    ):
                        break
                    if "invalid session" in str(e).lower():
                        logger.warning("检测到浏览器会话异常，提前切换到HTTP兜底")
                        break
                    continue

        if strict_browser and browser_first:
            raise RuntimeError(
                f"浏览器抓取失败，已禁用HTTP兜底。最后错误: {last_error}"
            )

        logger.warning("浏览器抓取失败，尝试HTTP兜底抓取")
        for idx, url in enumerate(candidate_urls, start=1):
            try:
                page_source = self._fetch_page_source_via_http(url)
                jobs = self._parse_job_list(page_source=page_source)
                if jobs:
                    logger.info(f"HTTP兜底抓取成功，URL[{idx}] 获取 {len(jobs)} 个职位")
                    return jobs
            except Exception as e:
                last_error = e
                logger.warning(f"HTTP兜底URL[{idx}]失败: {e}")

        logger.warning("查询页兜底失败，尝试抓取首页推荐职位")
        try:
            homepage_source = self._fetch_page_source_via_http(f"{self.base_url}/")
            homepage_jobs = self._parse_job_list(page_source=homepage_source)
            if homepage_jobs:
                normalized_kw = (keyword or "").strip().lower()
                keyword_hits = []
                if normalized_kw:
                    tokens = [normalized_kw]
                    if "ai" in normalized_kw:
                        tokens.extend(["人工智能", "大模型", "agent"])
                    for tk in ["产品", "经理"]:
                        if tk in normalized_kw:
                            tokens.append(tk)
                    tokens = [t.lower() for t in tokens if t]
                    for job in homepage_jobs:
                        combined = (
                            f"{job.get('title', '')} {job.get('company', '')}".lower()
                        )
                        if any(t in combined for t in tokens):
                            keyword_hits.append(job)
                if keyword_hits:
                    logger.info(f"首页推荐中匹配关键词职位 {len(keyword_hits)} 个")
                    return keyword_hits
                logger.info(f"首页推荐抓取成功，返回 {len(homepage_jobs)} 个职位")
                return homepage_jobs
        except Exception as e:
            last_error = e
            logger.warning(f"首页推荐抓取失败: {e}")

        if browser_first:
            cached_jobs = self._load_jobs_from_cache()
            if cached_jobs:
                logger.warning(f"使用本地缓存职位兜底: {len(cached_jobs)} 个")
                return cached_jobs

        raise RuntimeError(f"多种搜索入口均失败，最后错误: {last_error}")

    def _search_jobs_liepin(self, page: int = 1) -> List[Dict]:
        if not self.browser or not self.browser_actions:
            raise RuntimeError("猎聘抓取需要浏览器实例")

        keyword = self.search_config.get("keywords", "")
        city_name = self.search_config.get("city_name", "北京")
        city_map = {
            "北京": "010",
            "上海": "020",
            "深圳": "050090",
            "广州": "050020",
            "杭州": "070020",
            "成都": "280020",
            "南京": "060020",
            "苏州": "060080",
            "武汉": "170020",
            "西安": "270020",
            "重庆": "040",
            "天津": "030",
        }
        city_code = city_map.get(city_name, "010")
        current_page = max(0, int(page) - 1)
        encoded_keyword = quote_plus(keyword)
        search_url = (
            f"{self.base_url}/zhaopin/?key={encoded_keyword}&city={city_code}"
            f"&currentPage={current_page}"
        )

        logger.info(
            f"搜索猎聘职位: {keyword}, 城市: {city_name}, 代码: {city_code}, 页码: {page}"
        )

        self._random_pause(3, 6)
        self.browser_actions.run_checked({"action": "navigate", "url": search_url})
        time.sleep(5)

        self._random_pause(2, 4)
        self._scroll_page_smoothly("down", random.randint(1, 2))

        try:
            WebDriverWait(self.browser.driver, 20).until(
                lambda d: (
                    "job-card-pc-container" in (d.page_source or "")
                    or "job-empty" in (d.page_source or "")
                    or "暂时没有找到符合条件的职位" in (d.page_source or "")
                )
            )
        except Exception as e:
            logger.warning(f"猎聘职位列表等待超时: {e}")

        page_source = self.browser.get_page_source()
        if self._is_security_verification_page(page_source):
            raise RuntimeError(
                "猎聘触发安全验证，已停止当前批次，请手动验证后再恢复"
            )
        jobs = self._parse_liepin_job_list(page_source)
        if jobs:
            return jobs

        try:
            debug_file = Path(self.config.get("_storage_dir", "logs")) / f"liepin_page_source_{page}.html"
            with open(debug_file, "w", encoding="utf-8") as f:
                f.write(page_source)
            logger.warning(f"猎聘职位为空，已保存页面源码: {debug_file}")
        except Exception as e:
            logger.warning(f"保存猎聘页面源码失败: {e}")
        return []

    def _load_jobs_from_cache(self) -> List[Dict]:
        patterns = [
            "data/debug_search_*.html",
            "logs/page_source_*.html",
            "data/debug_search.html",
            "logs/page_source.html",
        ]
        if "_storage_dir" in self.config:
            patterns = [str(Path(self.config["_storage_dir"]) / Path(pattern).name) for pattern in patterns]
        candidates: List[Path] = []
        for pattern in patterns:
            for fp in glob(pattern):
                path = Path(fp)
                if path.exists() and path.is_file():
                    candidates.append(path)
        if not candidates:
            return []

        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for path in candidates[:20]:
            try:
                page_source = path.read_text(encoding="utf-8", errors="ignore")
                if "/job_detail/" not in page_source:
                    continue
                jobs = self._parse_job_list(page_source=page_source)
                if jobs:
                    logger.info(f"缓存文件可用: {path} -> {len(jobs)} 个职位")
                    return jobs
            except Exception as e:
                logger.debug(f"读取缓存文件失败({path}): {e}")
                continue
        return []

    def _fetch_page_source_via_http(self, url: str) -> str:
        headers = {"User-Agent": self.browser_config_user_agent()}
        req = Request(url, headers=headers, method="GET")
        try:
            with urlopen(req, timeout=30) as resp:
                raw = resp.read()
                encoding = resp.headers.get_content_charset() or "utf-8"
                page_source = raw.decode(encoding, errors="ignore")
        except HTTPError as e:
            raise RuntimeError(f"HTTP抓取失败({e.code}): {url}")
        except URLError as e:
            raise RuntimeError(f"HTTP抓取网络异常: {e}")

        if not page_source or len(page_source) < 200:
            raise RuntimeError("HTTP抓取内容异常，页面过短")

        block_reason = self._detect_access_block(page_source)
        if block_reason:
            raise RuntimeError(block_reason)
        if self._is_security_verification_page(page_source):
            raise RuntimeError("HTTP抓取遇到安全验证页")

        return page_source

    def browser_config_user_agent(self) -> str:
        ua = (self.browser_config.get("user_agent") or "").strip()
        if ua:
            return ua
        return (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )

    def _parse_job_list(self, page_source: Optional[str] = None) -> List[Dict]:
        jobs = []
        if page_source is None:
            page_source = self.browser.get_page_source()
        soup = BeautifulSoup(page_source, "html.parser")

        # Log page info for debugging
        logger.info(f"页面长度: {len(page_source)} 字符")
        logger.info(f"页面标题: {soup.title.string if soup.title else '无标题'}")

        # Prefer canonical job anchors and avoid broad li[class*='job'] noise.
        anchor_selectors = [
            'a.job-info[href*="/job_detail/"][ka^="new_list_job_"]',
            'a.job-info[href*="/job_detail/"][ka^="search_list_job_"]',
            'a.job-info[href*="/job_detail/"][ka^="rcmd_list_job_"]',
            'a.job-info[href*="/job_detail/"]',
        ]
        legacy_selectors = [
            "li.job-card-wrapper",
            "li.job-card-box",
            "div.job-card-box",
            "div.job-card-wrapper",
            ".search-job-list .job-card",
        ]

        raw_items = []
        for selector in anchor_selectors:
            found = soup.select(selector)
            if found:
                logger.info(f"使用选择器 '{selector}' 找到 {len(found)} 个职位锚点")
                raw_items.extend(found)

        if not raw_items:
            for selector in legacy_selectors:
                found = soup.select(selector)
                if found:
                    logger.info(
                        f"使用旧版选择器 '{selector}' 找到 {len(found)} 个职位容器"
                    )
                    raw_items = found
                    break

        if not raw_items:
            logger.warning(f"未找到职位元素，页面内容片段: {page_source[:500]}")
            return jobs

        deduped_items = []
        seen_urls = set()
        for item in raw_items:
            link = (
                item if item.name == "a" else item.select_one('a[href*="/job_detail/"]')
            )
            if not link:
                continue
            href = (link.get("href") or "").strip()
            if not href:
                continue
            key = href.split("?")[0]
            if key in seen_urls:
                continue
            seen_urls.add(key)
            deduped_items.append(item)

        for item in deduped_items:
            try:
                job = self._parse_job_item(item)
                if job:
                    jobs.append(job)
            except Exception as e:
                logger.warning(f"解析职位失败: {e}")

        logger.info(f"解析到 {len(jobs)} 个职位")
        return jobs

    def _parse_liepin_job_list(self, page_source: Optional[str] = None) -> List[Dict]:
        jobs: List[Dict] = []
        if page_source is None:
            page_source = self.browser.get_page_source()
        soup = BeautifulSoup(page_source, "html.parser")
        cards = soup.select("div.job-card-pc-container")
        if not cards:
            logger.warning("猎聘页面未找到职位卡片元素")
            return jobs

        seen_ids = set()
        for card in cards:
            try:
                job = self._parse_liepin_job_item(card)
                if not job:
                    continue
                job_id = job.get("job_id") or ""
                if job_id in seen_ids:
                    continue
                seen_ids.add(job_id)
                jobs.append(job)
            except Exception as e:
                logger.warning(f"解析猎聘职位失败: {e}")

        logger.info(f"猎聘解析到 {len(jobs)} 个职位")
        return jobs

    def _parse_liepin_job_item(self, item) -> Optional[Dict]:
        link = item.select_one('a[data-nick="job-detail-job-info"][href]')
        if not link:
            return None

        raw_url = (link.get("href") or "").strip()
        if not raw_url:
            return None
        full_url = (
            raw_url if raw_url.startswith("http") else f"{self.base_url}{raw_url}"
        )
        job_id = self._extract_liepin_job_id_from_url(full_url)
        if not job_id:
            return None

        title = ""
        title_elem = link.select_one("div[title]")
        if title_elem:
            title = (title_elem.get("title") or "").strip()
            if title.startswith("招聘"):
                title = title[2:].strip()
        if not title:
            for div in link.select("div"):
                txt = div.get_text(strip=True)
                if (
                    txt
                    and "【" not in txt
                    and "】" not in txt
                    and "k" not in txt.lower()
                ):
                    title = txt
                    break
        if not title:
            return None

        all_text = link.get_text(" ", strip=True)
        location_match = re.search(r"【([^】]+)】", all_text)
        location = location_match.group(1).strip() if location_match else ""
        salary_match = re.search(
            r"(\d+\s*-\s*\d+\s*[kK](?:\s*[·.]?\s*\d+\s*薪)?)", all_text
        )
        salary = salary_match.group(1).replace(" ", "") if salary_match else ""
        tag_values = [
            t.get_text(strip=True)
            for t in link.select("div._40108KeJJy span, span._40108hJbMl")
            if t.get_text(strip=True)
        ]
        experience = tag_values[0] if len(tag_values) > 0 else ""
        education = tag_values[1] if len(tag_values) > 1 else ""

        company = ""
        company_selectors = [
            'div[data-nick="job-detail-company-info"] span.ellipsis-1',
            'div[data-nick="job-detail-company-info"] span',
            ".company-name",
            ".job-company",
            'span[class*="company"]',
            'a[data-nick="job-detail-company-info"]',
        ]
        for selector in company_selectors:
            company_elem = item.select_one(selector)
            if company_elem:
                company = company_elem.get_text(strip=True)
                if company:
                    break

        salary_min, salary_max = self._parse_salary(salary)
        return {
            "job_id": job_id,
            "title": title,
            "company": company,
            "salary": salary,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "experience": experience,
            "education": education,
            "location": location,
            "hr_name": "",
            "hr_title": "",
            "company_size": "",
            "company_stage": "",
            "industry": "",
            "url": full_url,
        }

    def _parse_job_item(self, item) -> Optional[Dict]:
        try:
            job_link = None
            if item.name == "a":
                job_link = item
            if not job_link:
                job_link = item.select_one(
                    'a.job-info[href*="/job_detail/"], a.job-card-left[href*="/job_detail/"], a[href*="/job_detail/"]'
                )
            if not job_link:
                return None

            scope = item
            if job_link.name == "a":
                parent_sub_li = job_link.find_parent("div", class_="sub-li")
                if parent_sub_li:
                    scope = parent_sub_li

            job_url = (job_link.get("href") or "").strip()
            job_id = ""
            if job_url:
                normalized_url = job_url.split("?")[0]
                match = re.search(r"/job_detail/([A-Za-z0-9_-]+)\.html", normalized_url)
                if match:
                    job_id = match.group(1)
                else:
                    job_id = normalized_url.split("/")[-1].replace(".html", "")

            title_elem = job_link.select_one(
                ".sub-li-top p.name, .job-name, .job-title, p.job-name, span.job-name"
            )
            if not title_elem:
                title_elem = scope.select_one(".job-name, .job-title")
            if not title_elem:
                title_elem = job_link.select_one("p.name")
            title = title_elem.get_text(strip=True) if title_elem else ""

            salary_elem = job_link.select_one(
                ".salary, p.salary, .job-salary, span.salary"
            )
            salary = salary_elem.get_text(strip=True) if salary_elem else ""

            tag_elems = job_link.select(
                ".job-text span, .tag-list li, span[class*='tag']"
            )
            tags = [t.get_text(strip=True) for t in tag_elems]
            experience = ""
            education = ""
            for token in tags:
                if not experience and (
                    "年" in token
                    or "应届" in token
                    or "不限" in token
                    or "经验" in token
                ):
                    experience = token
                if not education and any(
                    edu in token
                    for edu in ("博士", "硕士", "本科", "大专", "中专", "高中")
                ):
                    education = token

            company_elem = scope.select_one(
                ".sub-li-bottom a.user-info p .name, .company-name a, .company-name, a[class*='company']"
            )
            if not company_elem:
                company_elem = job_link.select_one(".company-name")
            company = company_elem.get_text(strip=True) if company_elem else ""

            company_tags = scope.select(
                ".company-tag-list li, span[class*='company-tag']"
            )
            company_size = (
                company_tags[0].get_text(strip=True) if len(company_tags) > 0 else ""
            )
            company_stage = (
                company_tags[1].get_text(strip=True) if len(company_tags) > 1 else ""
            )
            industry = (
                company_tags[2].get_text(strip=True) if len(company_tags) > 2 else ""
            )

            location_elem = scope.select_one(
                ".sub-li-bottom-commany-place .name, .job-area, span[class*='area']"
            )
            location = location_elem.get_text(strip=True) if location_elem else ""

            hr_elem = scope.select_one(".info-public, span[class*='hr']")
            hr_name = ""
            hr_title = ""
            if hr_elem:
                hr_text = hr_elem.get_text(strip=True)
                hr_parts = hr_text.split("·")
                if len(hr_parts) >= 1:
                    hr_name = hr_parts[0].strip()
                if len(hr_parts) >= 2:
                    hr_title = hr_parts[1].strip()

            salary_min, salary_max = self._parse_salary(salary)

            if not title or not job_id:
                return None

            if job_url.startswith("/"):
                full_url = f"{self.base_url}{job_url}"
            else:
                full_url = job_url

            return {
                "job_id": job_id,
                "title": title,
                "company": company,
                "salary": salary,
                "salary_min": salary_min,
                "salary_max": salary_max,
                "experience": experience,
                "education": education,
                "location": location,
                "hr_name": hr_name,
                "hr_title": hr_title,
                "company_size": company_size,
                "company_stage": company_stage,
                "industry": industry,
                "url": full_url,
            }
        except Exception as e:
            logger.debug(f"解析职位项失败: {e}")
            return None

    def _parse_salary(self, salary_text: str) -> tuple:
        if not salary_text:
            return 0, 0

        match = re.search(r"(\d+)-(\d+)K", salary_text, re.IGNORECASE)
        if match:
            return int(match.group(1)), int(match.group(2))

        match = re.search(r"(\d+)-(\d+)万", salary_text)
        if match:
            return int(match.group(1)) * 10, int(match.group(2)) * 10

        match = re.search(r"(\d+)-(\d+)元/月", salary_text)
        if match:
            return int(match.group(1)) // 1000, int(match.group(2)) // 1000

        return 0, 0

    def get_job_detail(self, job_id: str) -> Optional[str]:
        url = f"{self.base_url}/web/geek/job/{job_id}.html"
        self._random_pause(20, 40)
        self.browser_actions.run_checked({"action": "navigate", "url": url})
        self._refresh_with_random_wait("查看职位详情页")

        self._random_pause(20, 40)
        self._scroll_page_smoothly("down", random.randint(2, 3))
        self._scroll_page_smoothly("up", random.randint(1, 2))
        self._random_pause(20, 40)

        soup = BeautifulSoup(self.browser.get_page_source(), "html.parser")
        detail_elem = soup.select_one(".job-detail-section")
        return detail_elem.get_text(strip=True) if detail_elem else ""

    def _below_score_threshold(self, job: Dict) -> bool:
        if self.min_score <= 0:
            return False

        try:
            score = float(job.get("score", 0))
        except (TypeError, ValueError):
            score = 0

        if score < self.min_score:
            skip_reason = f"分数低于阈值: {score:.1f} < {self.min_score:.1f}"
            self._set_skip_reason(skip_reason)
            logger.info(
                f"跳过低分职位: {job.get('title')} (score={score:.1f}, min_score={self.min_score:.1f})"
            )
            self.db.log_action(
                job.get("job_id"),
                "apply",
                "skipped",
                skip_reason,
            )
            return True

        return False

    def _confirm_before_apply(self, job: Dict, message: str) -> bool:
        if not self.require_confirmation:
            return True

        logger.info("待投递职位确认:")
        logger.info(f"- 职位: {job.get('title')} | 公司: {job.get('company')}")
        logger.info(f"- 打招呼消息: {message}")

        try:
            answer = input("确认投递并发送该消息？(y/N): ").strip().lower()
        except EOFError:
            self._set_skip_reason("当前环境无法交互，未完成人工确认")
            logger.warning("当前环境无法交互，按 require_confirmation 规则跳过")
            return False

        return answer in {"y", "yes"}

    def apply_job(self, job: Dict) -> str:
        if self._check_stopped():
            return "skipped"
        self.last_failure_reason = ""
        self.last_skip_reason = ""
        job_id = job.get("job_id")
        if self.platform == "liepin" and not job_id:
            job_id = self._extract_liepin_job_id_from_url(job.get("url") or "")
            if job_id:
                job["job_id"] = job_id
        self._current_job_deadline = (
            time.time() + self.job_timeout_seconds
            if self.job_timeout_seconds > 0
            else None
        )
        started_at = time.monotonic()
        usage_before = self.ai_assistant.usage_totals()
        status = "failed"
        try:
            if self.platform == "liepin":
                status = self._apply_job_liepin(job)
            else:
                status = self._apply_job_boss(job)
            return status
        except TimeoutError as exc:
            logger.warning(str(exc))
            self._set_failure_reason(str(exc))
            if job_id:
                self.db.log_action(job_id, "apply", "failed", str(exc))
            return status
        finally:
            self._current_job_deadline = None
            usage_after = self.ai_assistant.usage_totals()
            self.last_job_metrics = {
                "platform": self.platform,
                "status": status,
                "decision_source": "local_dom",
                "model_calls": usage_after["model_calls"] - usage_before["model_calls"],
                "input_tokens": usage_after["input_tokens"] - usage_before["input_tokens"],
                "output_tokens": usage_after["output_tokens"] - usage_before["output_tokens"],
                "elapsed_seconds": round(time.monotonic() - started_at, 2),
                "manual_review": "人工" in self.last_failure_reason
                or "安全验证" in self.last_failure_reason,
                "duplicate_prevented": status == "skipped" and any(
                    marker in self.last_skip_reason
                    for marker in ("重复", "已投递", "已与招聘方沟通", "继续沟通")
                ),
            }
            metric_job_id = job.get("job_id") or job_id
            if metric_job_id:
                try:
                    self.db.log_action(
                        metric_job_id, "automation_metrics", "recorded",
                        json.dumps(self.last_job_metrics, ensure_ascii=False),
                    )
                except Exception as exc:
                    logger.warning(f"记录岗位模型用量失败: {exc}")

    def _apply_job_boss(self, job: Dict) -> str:
        self._report_progress(
            f"BOSS投递进度: 准备打开职位详情页 - {job.get('title', '未知职位')}"
        )
        if self._check_stopped():
            return "skipped"
        job_id = job.get("job_id")
        if not job_id:
            url_for_id = job.get("url") or ""
            match = re.search(r"/job_detail/([A-Za-z0-9_-]+)\.html", url_for_id)
            if match:
                job_id = match.group(1)
                job["job_id"] = job_id
        if not job_id:
            return "failed"

        if self.db.is_applied(job_id):
            self._set_skip_reason("职位已投递过（job_id 命中）")
            logger.info(f"职位已投递过(job_id): {job.get('title')}")
            return "skipped"

        company = job.get("company", "")
        title = job.get("title", "")
        if self.db.is_applied_by_company_title(company, title):
            self._set_skip_reason("职位已投递过（公司和职位命中）")
            logger.info(f"职位已投递过(公司+职位): {title} - {company}")
            return "skipped"

        if self.db.has_successful_apply_record(
            job.get("url") or "", company, title, job_id
        ):
            self._set_skip_reason("apply_records 中存在成功投递记录")
            logger.info(f"职位已在投递记录中成功处理过: {title} - {company}")
            self.db.log_action(
                job_id, "apply", "skipped", "apply_records中存在成功投递记录"
            )
            return "skipped"

        if self.db.has_contacted_apply_record(
            job.get("url") or "", company, title, job_id
        ):
            self._set_skip_reason("已与招聘方沟通过，避免重复打招呼")
            logger.info(f"职位已与招聘方沟通过，跳过重复联系: {title} - {company}")
            self.db.log_action(
                job_id, "apply", "skipped", "已与招聘方沟通过，避免重复打招呼"
            )
            return "skipped"

        if self._below_score_threshold(job):
            return "skipped"

        url = job.get("url")
        if not url:
            return "failed"

        greeting = self._resolve_greeting(job, allow_ai=False)

        if not self._confirm_before_apply(job, greeting):
            self._set_skip_reason("用户未确认本次投递")
            self.db.log_action(job_id, "apply", "skipped", "用户未确认本次投递")
            return "skipped"

        if self.dry_run:
            logger.info(
                f"[DRY-RUN] 模拟投递: {job.get('title')} - {job.get('company')}"
            )
            self.db.update_status(job_id, "dry_run")
            self.db.log_action(job_id, "apply", "dry_run", f"模拟消息: {greeting}")
            return "dry_run"

        self._report_progress("BOSS投递进度: 进入职位页前等待")
        self._random_pause(20, 40)
        self.browser_actions.run_checked({"action": "navigate", "url": url})
        try:
            page_source = self.browser.get_page_source()
        except Exception:
            page_source = ""
        block_reason = self._detect_access_block(page_source)
        if block_reason:
            self._set_failure_reason(block_reason)
            self.db.log_action(job_id, "apply", "failed", block_reason)
            return "failed"
        if not self._wait_for_manual_verification_if_needed(url, "Boss投递前职位页"):
            reason = self.last_failure_reason or "Boss投递前安全验证未通过"
            self._set_failure_reason(reason)
            self.db.log_action(job_id, "apply", "failed", reason)
            return "failed"

        self._report_progress("BOSS投递进度: 已打开职位页，准备模拟浏览")
        self._random_pause(20, 40)
        self._simulate_human_mouse_behavior()
        self._hover_random_elements()
        self._scroll_page_smoothly("down", random.randint(2, 3))
        self._scroll_page_smoothly("up", random.randint(1, 2))
        self._report_progress("BOSS投递进度: 准备查找沟通按钮")
        self._random_pause(20, 40)

        try:
            wait_result = self.browser_actions.run(
                {
                    "action": "wait",
                    "by": "css",
                    "selector": self.BOSS_CHAT_BUTTON_SELECTOR,
                    "state": "clickable",
                    "timeout": 8,
                }
            )
            if not wait_result.get("ok", False):
                if self._wait_for_manual_verification_if_needed(
                    url, "Boss等待沟通按钮"
                ):
                    wait_result = self.browser_actions.run(
                        {
                            "action": "wait",
                            "by": "css",
                            "selector": self.BOSS_CHAT_BUTTON_SELECTOR,
                            "state": "clickable",
                            "timeout": 8,
                        }
                    )
            if not wait_result.get("ok", False):
                reason = "未找到沟通按钮"
                self._set_failure_reason(reason)
                logger.warning(f"未找到沟通按钮: {job.get('title')}")
                self.db.log_action(job_id, "apply", "failed", reason)
                snapshot = self.browser_actions.run(
                    {"action": "snapshot", "filename": f"apply_fail_{job_id}.png"}
                )
                if snapshot.get("ok", False):
                    self.db.log_action(
                        job_id, "debug", "snapshot", snapshot.get("path", "")
                    )
                return "failed"

            chat_btn = self.browser.wait_for_clickable(
                By.CSS_SELECTOR,
                self.BOSS_CHAT_BUTTON_SELECTOR,
                timeout=8,
            )
            if not chat_btn:
                logger.warning(f"沟通按钮等待成功但元素丢失: {job.get('title')}")
                self.db.log_action(job_id, "apply", "failed", "沟通按钮元素丢失")
                return "failed"

            btn_text = chat_btn.text.strip()
            button_state = classify_chat_button(btn_text)
            if button_state == "contacted":
                reason = "已与招聘方沟通（页面显示继续沟通），避免重复打招呼"
                self._set_skip_reason(reason)
                self.db.update_status(job_id, "chatting")
                self.db.log_action(job_id, "apply", "skipped", reason)
                return "skipped"
            if button_state != "new":
                self._set_skip_reason(f"职位状态不允许沟通: {btn_text}")
                logger.info(f"职位状态不允许沟通: {btn_text}")
                self.db.update_status(job_id, "unavailable")
                self.db.log_action(
                    job_id, "apply", "skipped", f"职位状态不允许沟通: {btn_text}"
                )
                return "skipped"

            self._report_progress("BOSS投递进度: 已找到沟通按钮，准备点击")
            self._random_pause(20, 40)
            click_result = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "css",
                    "selector": self.BOSS_CHAT_BUTTON_SELECTOR,
                    "timeout": 8,
                }
            )
            if not click_result.get("ok", False):
                if self._wait_for_manual_verification_if_needed(
                    url, "Boss点击沟通按钮"
                ):
                    click_result = self.browser_actions.run(
                        {
                            "action": "click",
                            "by": "css",
                            "selector": self.BOSS_CHAT_BUTTON_SELECTOR,
                            "timeout": 8,
                        }
                    )
                if not click_result.get("ok", False):
                    raise RuntimeError(click_result.get("error", "点击沟通按钮失败"))

            wait_after_click = self.human_like_config.get("wait_after_click", 20)
            time.sleep(random.uniform(wait_after_click * 0.8, wait_after_click * 1.5))
            if not self._wait_for_manual_verification_if_needed(
                url, "Boss点击沟通后", navigate_to_target=False
            ):
                reason = self.last_failure_reason or "Boss点击沟通后安全验证未通过"
                self._set_failure_reason(reason)
                self.db.log_action(
                    job_id, "apply", "failed", reason
                )
                return "failed"

            # Opening a chat may already create contact; never retry this job blindly.
            self.db.update_status(job_id, "chatting")
            resume_confirmation_before = self._page_contains_resume_sent_tokens()
            resume_sent_before_greeting = False
            if self.boss_select_resume_before_greeting:
                self._report_progress("BOSS投递进度: 准备先选择并发送简历")
                resume_sent_before_greeting = self._try_send_resume_from_chat()

            greeting = (
                greeting if self.boss_use_common_greeting
                else self._resolve_greeting(job)
            )
            self._report_progress("BOSS投递进度: 已进入沟通页，准备发送招呼语")
            greeting_attempted = self._send_greeting(job, greeting)
            if not greeting_attempted:
                reason = "已进入聊天窗口，招呼语发送状态未确认；请人工检查后再继续"
                self._set_failure_reason(reason)
                self.db.log_action(job_id, "apply", "failed", reason)
                return "failed"

            resume_sent = resume_sent_before_greeting
            if not resume_sent:
                self._report_progress("BOSS投递进度: 准备发送简历")
                resume_sent = self._try_send_resume_from_chat()
            resume_confirmed = (
                resume_sent
                and not resume_confirmation_before
                and self._page_contains_resume_sent_tokens()
            )
            if self.require_configured_resume and not resume_sent:
                self._set_failure_reason("已进入聊天窗口，配置简历文件上传状态未确认；请人工检查")
                self.db.log_action(
                    job_id, "apply", "failed", self.last_failure_reason
                )
                logger.error(
                    f"Boss未完成配置简历文件上传: {job.get('title')} - {job.get('company')}"
                )
                return "failed"
            if not resume_confirmed:
                self._set_failure_reason("已进入聊天窗口，简历发送状态未确认；请人工检查")
                self.db.log_action(
                    job_id, "apply", "failed", self.last_failure_reason
                )
                logger.error(
                    f"Boss开聊后未确认发送简历: {job.get('title')} - {job.get('company')}"
                )
                return "failed"

            self.db.update_status(job_id, "applied")
            self.db.log_action(
                job_id,
                "apply",
                "success",
                f"成功投递: {job.get('title')} | 消息: {greeting}",
            )
            logger.success(f"成功投递: {job.get('title')} - {job.get('company')}")
            return "success"

        except Exception as e:
            self._set_failure_reason(str(e))
            logger.error(f"投递失败: {job.get('title')} - {e}")
            self.db.log_action(job_id, "apply", "failed", str(e))

            if self.boss_agent and self.ai_assistant.client:
                logger.info(f"启用 AI Agent 处理失败任务: {job.get('title')}")
                return self._apply_job_boss_with_ai(job, greeting)

            return "failed"

    def inspect_boss_page(self) -> Dict:
        """Inspect BOSS session and detail-page controls without clicking anything."""
        if self.platform != "boss":
            raise RuntimeError("仅支持检查 BOSS直聘 页面")
        page_source = self.browser.get_page_source() or ""
        current_url = self.browser.get_current_url() or ""
        block_reason = self._detect_access_block(page_source)
        security_required = self._is_security_verification_page(page_source)
        selectors = self.BOSS_CHAT_BUTTON_SELECTOR
        buttons = self.browser.find_elements_safe(By.CSS_SELECTOR, selectors)
        visible_buttons = []
        for button in buttons:
            try:
                if button.is_displayed():
                    visible_buttons.append((button.text or "").strip())
            except Exception:
                continue

        source_lower = page_source.lower()
        logged_in = any(
            token in source_lower
            for token in (
                "nav-avatar",
                "geek-avatar",
                "user-nav",
                "nav-figure",
                "我的在线简历",
                "我的投递",
            )
        )
        return {
            "url": current_url,
            "title": self.browser.driver.title if self.browser.driver else "",
            "logged_in": logged_in,
            "security_required": security_required,
            "blocked": bool(block_reason),
            "block_reason": block_reason or "",
            "chat_button_found": bool(visible_buttons),
            "chat_button_texts": visible_buttons[:5],
        }

    def _apply_job_boss_with_ai(self, job: Dict, greeting: str) -> str:
        """Use AI Agent to handle complex BOSS situations that fixed scripts can't handle."""
        if not self.boss_agent:
            return "failed"

        job_id = job.get("job_id", "")
        url = job.get("url", "")

        task = f"""请帮我完成 BOSS直聘 的简历投递任务：

1. 打开页面: {url}
2. 找到并点击"立即沟通"或"继续沟通"按钮
3. 发送消息: {greeting}
4. 如果有上传简历入口，上传简历: {self.resume_file}
5. 确认简历已发送

注意：
- 操作要自然，像真人一样
- 如果遇到弹窗、验证码或异常情况，自行处理
- 如果无法完成，告诉我具体原因
"""

        try:
            result = self.boss_agent.execute_task(task)

            if result.get("ok"):
                self.db.update_status(job_id, "applied")
                self.db.log_action(
                    job_id, "apply", "success", f"AI Agent 成功投递: {job.get('title')}"
                )
                logger.success(
                    f"AI Agent 成功投递: {job.get('title')} - {job.get('company')}"
                )
                return "success"
            else:
                reason = result.get("reason", "未知原因")
                self.db.log_action(
                    job_id, "apply", "failed", f"AI Agent 失败: {reason}"
                )
                logger.warning(f"AI Agent 投递失败: {job.get('title')} - {reason}")
                return "failed"

        except Exception as e:
            logger.error(f"AI Agent 执行异常: {e}")
            self.db.log_action(job_id, "apply", "failed", f"AI Agent 异常: {str(e)}")
            return "failed"

    def _apply_job_liepin(self, job: Dict) -> str:
        self._report_progress(
            f"猎聘投递进度: 准备打开职位详情页 - {job.get('title', '未知职位')}"
        )
        job_id = job.get("job_id")
        if not job_id:
            job_id = self._extract_liepin_job_id_from_url(job.get("url") or "")
            if job_id:
                job["job_id"] = job_id
        if not job_id:
            return "failed"

        if self.db.is_applied(job_id):
            self._set_skip_reason("职位已投递过（job_id 命中）")
            logger.info(f"职位已投递过(job_id): {job.get('title')}")
            return "skipped"

        company = job.get("company", "")
        title = job.get("title", "")
        if self.db.is_applied_by_company_title(company, title):
            self._set_skip_reason("职位已投递过（公司和职位命中）")
            logger.info(f"职位已投递过(公司+职位): {title} - {company}")
            return "skipped"

        if self.db.has_successful_apply_record(
            job.get("url") or "", company, title, job_id
        ):
            self._set_skip_reason("apply_records 中存在成功投递记录")
            logger.info(f"职位已在投递记录中成功处理过: {title} - {company}")
            self.db.log_action(
                job_id, "apply", "skipped", "apply_records中存在成功投递记录"
            )
            return "skipped"

        if self.db.has_contacted_apply_record(
            job.get("url") or "", company, title, job_id
        ):
            self._set_skip_reason("已与招聘方沟通过，避免重复打招呼")
            logger.info(f"职位已与招聘方沟通过，跳过重复联系: {title} - {company}")
            self.db.log_action(
                job_id, "apply", "skipped", "已与招聘方沟通过，避免重复打招呼"
            )
            return "skipped"

        if self._below_score_threshold(job):
            return "skipped"

        url = job.get("url")
        if not url:
            return "failed"

        greeting = self._resolve_greeting(job)

        if not self._confirm_before_apply(job, greeting):
            self._set_skip_reason("用户未确认本次投递")
            self.db.log_action(job_id, "apply", "skipped", "用户未确认本次投递")
            return "skipped"

        if self.dry_run:
            logger.info(
                f"[DRY-RUN] 模拟投递: {job.get('title')} - {job.get('company')}"
            )
            self.db.update_status(job_id, "dry_run")
            self.db.log_action(job_id, "apply", "dry_run", f"模拟消息: {greeting}")
            return "dry_run"

        self._report_progress("猎聘投递进度: 进入职位页前等待")
        pause_seconds = self._liepin_pause()
        self._report_progress(
            f"猎聘投递进度: 职位页前等待完成（{pause_seconds:.1f} 秒），准备打开职位详情页"
        )
        self.browser_actions.run_checked({"action": "navigate", "url": url})
        self._report_progress("猎聘投递进度: 已发起职位页打开，等待页面稳定")
        detail_ready = self._wait_for_liepin_job_detail_ready()
        if not detail_ready:
            self._report_progress("猎聘投递进度: 职位页首次加载不完整，执行一次谨慎刷新")
            refresh_wait_seconds = self._refresh_with_random_wait(
                "猎聘投递前职位页",
                min_key="liepin_refresh_wait_min",
                max_key="liepin_refresh_wait_max",
                default_min=2,
                default_max=4,
            )
            self._report_progress(
                "猎聘投递进度: 页面已刷新并稳定"
                f"（额外等待 {refresh_wait_seconds:.1f} 秒），准备检查安全验证"
            )
        else:
            self._report_progress("猎聘投递进度: 职位页已完成首轮加载，准备检查安全验证")
        self._report_progress("猎聘投递进度: 正在检查是否出现验证码或安全验证")
        if not self._wait_for_manual_verification_if_needed(url, "猎聘投递前职位页"):
            reason = self.last_failure_reason or "猎聘投递前安全验证未通过"
            self._set_failure_reason(reason)
            self.db.log_action(job_id, "apply", "failed", reason)
            return "failed"
        self._report_progress("猎聘投递进度: 职位页已稳定，准备轻微滚动后查找投递入口")
        self._scroll_page_smoothly("down", random.randint(1, 2))
        self._report_progress("猎聘投递进度: 已打开职位页，准备查找投递入口")

        try:
            source = (self.browser.get_page_source() or "").lower()
        except Exception:
            source = ""

        unavailable_keywords = [
            "已停招",
            "已下线",
            "已关闭",
            "职位已关闭",
            "职位已下线",
            "暂停招聘",
            "停止招聘",
        ]
        if any(kw in source for kw in unavailable_keywords):
            self._set_skip_reason("猎聘职位已停招/下线")
            logger.info(f"猎聘职位已停招/下线: {job.get('title')}")
            self.db.update_status(job_id, "unavailable")
            self.db.log_action(job_id, "apply", "skipped", "猎聘职位已停招/下线")
            return "skipped"

        # 猎聘按钮选择器 - 适配新旧版本
        selector = 'a[data-selector="apply-job"], a[data-selector="chat-chat"], .job-apply, .apply-btn, .chat-btn, button[class*="apply"], a[class*="apply"], button[class*="chat"], a[class*="chat"]'
        wait_result = self.browser_actions.run(
            {
                "action": "wait",
                "by": "css",
                "selector": selector,
                "state": "clickable",
                "timeout": 6,
            }
        )
        if not wait_result.get("ok", False):
            verification_ready = self._wait_for_manual_verification_if_needed(
                url, "猎聘等待投递入口"
            )
            if not verification_ready and self.last_failure_reason:
                self.db.log_action(
                    job_id, "apply", "failed", self.last_failure_reason
                )
                return "failed"
            if verification_ready:
                wait_result = self.browser_actions.run(
                    {
                        "action": "wait",
                        "by": "css",
                        "selector": selector,
                        "state": "clickable",
                        "timeout": 6,
                    }
                )
        if not wait_result.get("ok", False):
            if any(kw in source for kw in ["已投递", "投递成功", "已申请"]):
                self._set_skip_reason("猎聘已投递过")
                logger.info(f"猎聘已投递过: {job.get('title')}")
                self.db.update_status(job_id, "applied")
                self.db.log_action(job_id, "apply", "skipped", "猎聘已投递过")
                return "skipped"
            self.db.log_action(job_id, "apply", "failed", "未找到猎聘投递/沟通按钮")
            self._set_failure_reason("未找到猎聘投递/沟通按钮")
            return "failed"

        target_selector = ""
        action_type = ""
        try:
            # 猎聘流程：先找"聊一聊"按钮，点击后才会出现"投简历"按钮
            chat_selectors = [
                'a[data-selector="chat-chat"]',
                ".chat-btn",
                '//a[contains(., "聊一聊")]',
                '//button[contains(., "聊一聊")]',
            ]

            apply_selectors = [
                'a[data-selector="apply-job"]',
                ".job-apply",
                ".apply-btn",
                '//a[contains(., "投简历")]',
                '//button[contains(., "投简历")]',
                '//a[contains(., "申请")]',
                '//button[contains(., "申请")]',
            ]

            chat_btn = None
            apply_btn = None

            # 先尝试找"聊一聊"按钮
            for sel in chat_selectors:
                try:
                    if sel.startswith("//"):
                        chat_btn = self.browser.find_element_safe(By.XPATH, sel)
                    else:
                        chat_btn = self.browser.find_element_safe(By.CSS_SELECTOR, sel)
                    if chat_btn and chat_btn.is_displayed() and chat_btn.is_enabled():
                        logger.info(f"找到猎聘聊一聊按钮: {sel}")
                        target_selector = sel
                        action_type = "chat"
                        break
                except Exception:
                    continue

            # 如果没有"聊一聊"按钮，尝试找"投简历"按钮
            if not chat_btn:
                for sel in apply_selectors:
                    try:
                        if sel.startswith("//"):
                            apply_btn = self.browser.find_element_safe(By.XPATH, sel)
                        else:
                            apply_btn = self.browser.find_element_safe(
                                By.CSS_SELECTOR, sel
                            )
                        if (
                            apply_btn
                            and apply_btn.is_displayed()
                            and apply_btn.is_enabled()
                        ):
                            text = (apply_btn.text or "").strip()
                            if "已投递" in text or "已申请" in text:
                                self._set_skip_reason("猎聘页面显示已投递")
                                self.db.log_action(
                                    job_id, "apply", "skipped", "猎聘显示已投递"
                                )
                                return "skipped"
                            logger.info(f"找到猎聘投递按钮: {sel}, 文本: {text}")
                            target_selector = sel
                            action_type = "apply"
                            break
                    except Exception:
                        continue

            if not chat_btn and not apply_btn:
                self.db.log_action(job_id, "apply", "failed", "猎聘按钮不可点击")
                self._set_failure_reason("猎聘按钮不可点击")
                return "failed"
        except Exception as e:
            self.db.log_action(job_id, "apply", "failed", f"定位猎聘按钮失败: {e}")
            self._set_failure_reason(f"定位猎聘按钮失败: {e}")
            return "failed"

        # 根据选择器类型设置 by 参数
        by_type = "xpath" if target_selector.startswith("//") else "css"
        target_element = chat_btn if action_type == "chat" else apply_btn
        self._report_progress(
            f"猎聘投递进度: 已识别{'聊一聊' if action_type == 'chat' else '投简历'}入口，准备点击"
        )
        click_ok = self._click_liepin_entry_button(
            target_element,
            target_selector,
            by_type,
            description=f"猎聘{action_type}入口点击",
        )
        if not click_ok:
            verification_ready = self._wait_for_manual_verification_if_needed(
                url, "猎聘点击投递入口"
            )
            if not verification_ready and self.last_failure_reason:
                self.db.log_action(
                    job_id, "apply", "failed", self.last_failure_reason
                )
                return "failed"
            if verification_ready:
                click_ok = self._click_liepin_entry_button(
                    target_element,
                    target_selector,
                    by_type,
                    description=f"猎聘{action_type}入口点击(验证后重试)",
                )
            if not click_ok:
                self.db.log_action(job_id, "apply", "failed", "猎聘入口点击失败")
                self._set_failure_reason("猎聘入口点击失败")
                return "failed"

        # 点击后立即检测弹窗，不要等待太久
        self._liepin_micro_pause()

        success_tokens = ["已投递", "投递成功", "申请成功"]

        if action_type == "chat":
            self._report_progress("猎聘投递进度: 已点击聊一聊入口，等待聊天窗口出现")
            if not self._wait_for_liepin_chat_window_ready():
                self._report_progress("猎聘投递进度: 聊天窗口出现较慢，继续尝试发送招呼语")
            # 点击"聊一聊"后，发送问候语，然后找"投简历"按钮
            self._report_progress("猎聘投递进度: 已进入聊天窗口，准备发送招呼语")
            self.db.update_status(job_id, "chatting")
            self.db.log_action(job_id, "apply", "chatting", "已进入猎聘聊天窗口，准备发送招呼语")
            self._send_greeting(job, greeting)
            self._liepin_micro_pause()

            # 在聊天窗口中找"投简历"按钮
            self._report_progress("猎聘投递进度: 准备在聊天窗口中发送简历")
            apply_in_chat_selectors = [
                '//a[contains(., "投简历")]',
                '//button[contains(., "投简历")]',
                '//a[contains(., "发简历")]',
                '//button[contains(., "发简历")]',
                'a[data-selector="apply-job"]',
                ".job-apply",
                ".apply-btn",
            ]

            apply_found = self._click_first_visible_element(
                apply_in_chat_selectors,
                description="点击聊一聊后，找到并点击了投简历按钮",
                fallback_timeout=1,
            )
            if apply_found:
                self._liepin_micro_pause()

            if apply_found:
                # 处理简历选择弹窗
                dialog_handled = self._handle_liepin_resume_select_dialog()
                if dialog_handled:
                    logger.info("猎聘: 已处理简历选择弹窗")
                    self._liepin_micro_pause()

            # 检查是否成功
            if self._page_contains_liepin_resume_success_tokens():
                self.db.update_status(job_id, "applied")
                self.db.log_action(
                    job_id,
                    "apply",
                    "success",
                    f"猎聘投递成功: {job.get('title')} | 消息: {greeting}",
                )
                logger.success(
                    f"猎聘投递成功: {job.get('title')} - {job.get('company')}"
                )
                return "success"

            # 如果没找到投简历按钮，尝试发送简历
            resume_sent = self._try_liepin_send_resume_from_chat()
            if resume_sent or self._page_contains_liepin_resume_success_tokens():
                self.db.update_status(job_id, "applied")
                self.db.log_action(
                    job_id,
                    "apply",
                    "success",
                    f"猎聘投递成功(发送简历): {job.get('title')} | 消息: {greeting}",
                )
                logger.success(
                    f"猎聘投递成功: {job.get('title')} - {job.get('company')}"
                )
                return "success"

            self.db.log_action(job_id, "apply", "failed", "猎聘聊天中未确认发送简历")
            logger.error(
                f"猎聘聊天中未确认发送简历: {job.get('title')} - {job.get('company')}"
            )
            self._set_failure_reason("猎聘聊天中未确认发送简历")
            return "failed"

        if action_type == "apply":
            # 猎聘直接投递按钮（非聊天窗口）- 尝试发送平台在线简历
            # 点击"投简历"后可能会出现简历选择弹窗，立即处理
            logger.info("猎聘: 点击投简历后，尝试处理简历选择弹窗...")
            dialog_handled = self._handle_liepin_resume_select_dialog()

            if dialog_handled:
                logger.info("猎聘: 已处理简历选择弹窗")
                # 等待页面更新
                self._liepin_micro_pause()
            else:
                # 如果没有弹窗，尝试在聊天窗口发送简历
                resume_sent = self._try_liepin_send_resume_from_chat()
                if not resume_sent:
                    logger.warning("猎聘投递: 未能发送简历，但继续尝试完成投递")

            # 重新获取页面源码检查成功标记
            if self._page_contains_liepin_resume_success_tokens():
                self.db.update_status(job_id, "applied")
                self.db.log_action(
                    job_id,
                    "apply",
                    "success",
                    f"猎聘投递成功: {job.get('title')} | 消息: {greeting}",
                )
                logger.success(
                    f"猎聘投递成功: {job.get('title')} - {job.get('company')}"
                )
                return "success"

            # 如果弹窗处理成功但没有检测到成功标记，也认为是成功
            if dialog_handled:
                self.db.update_status(job_id, "applied")
                self.db.log_action(
                    job_id,
                    "apply",
                    "success",
                    f"猎聘投递成功(通过弹窗): {job.get('title')}",
                )
                logger.success(
                    f"猎聘投递成功(通过弹窗): {job.get('title')} - {job.get('company')}"
                )
                return "success"

            self.db.log_action(
                job_id, "apply", "failed", "点击投简历后未检测到成功标记"
            )
            self._set_failure_reason("点击投简历后未检测到成功标记")
            return "failed"

        # 猎聘部分职位仅开放「聊一聊」入口：先尝试在聊天页发送简历。
        # 猎聘聊天窗口只支持发送平台在线简历（不支持PDF上传）
        # 无论是否配置了本地简历，都尝试发送平台在线简历
        resume_sent = self._try_liepin_send_resume_from_chat()

        if resume_sent or self._page_contains_liepin_resume_success_tokens():
            self.db.update_status(job_id, "applied")
            if resume_sent:
                self.db.log_action(job_id, "apply", "success", "已发起聊一聊并发送简历")
            else:
                self.db.log_action(
                    job_id, "apply", "success", "已发起聊一聊并检测到投递成功标记"
                )
            logger.success(
                f"猎聘沟通/投递成功: {job.get('title')} - {job.get('company')}"
            )
            return "success"

        self.db.log_action(
            job_id,
            "apply",
            "failed",
            "已发起聊一聊，但未检测到发送成功",
        )
        logger.error(
            f"猎聘聊一聊后未确认发送成功: {job.get('title')} - {job.get('company')}"
        )
        self._set_failure_reason("已发起聊一聊，但未检测到发送成功")
        return "failed"

    def _try_send_resume_from_chat(self) -> bool:
        upload_succeeded = False
        if self.require_configured_resume:
            if not self._try_upload_configured_resume():
                logger.warning("配置的简历文件上传失败，尝试发送平台已有简历")
            else:
                upload_succeeded = True
                logger.info("BOSS直聘: 已上传附件简历，准备确认发送")
                time.sleep(random.uniform(0.8, 1.5))
                if self._click_resume_send_button():
                    return True
                if self._page_contains_resume_sent_tokens():
                    return True

        time.sleep(random.uniform(0.5, 1.0))

        candidates = [
            ".send-resume-btn",
            ".btn-send-resume",
            "button[data-selector='send-resume']",
            "button[ka='send_resume']",
            ".resume-attach-btn",
            ".attachment-resume-btn",
            "button[data-selector='send-attachment-resume']",
            "button[ka='send_attach_resume']",
        ]
        for selector in candidates:
            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "css",
                    "selector": selector,
                    "timeout": 3,
                }
            )
            if click.get("ok", False):
                time.sleep(random.uniform(0.8, 1.5))
                if (
                    self.require_configured_resume
                    and self._try_upload_configured_resume()
                ):
                    logger.info("BOSS直聘: 点击发送入口后已上传附件简历")
                    time.sleep(random.uniform(0.8, 1.5))
                self._select_boss_resume_if_visible()
                confirm_clicked = self._click_resume_send_button()
                logger.info("BOSS直聘: 已点击简历发送按钮")
                if confirm_clicked:
                    time.sleep(random.uniform(0.8, 1.5))
                return confirm_clicked or self._page_contains_resume_sent_tokens()

        xpath_candidates = [
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '发送简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '发简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '投递简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '附件简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '发送附件简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '发送附件')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '上传附件简历')]",
            "//*[self::button or self::a or self::span][contains(normalize-space(.), '我的简历')]",
        ]
        for selector in xpath_candidates:
            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "xpath",
                    "selector": selector,
                    "timeout": 3,
                }
            )
            if click.get("ok", False):
                time.sleep(random.uniform(0.8, 1.5))
                if (
                    self.require_configured_resume
                    and self._try_upload_configured_resume()
                ):
                    logger.info("BOSS直聘: 点击发送入口后已上传附件简历")
                    time.sleep(random.uniform(0.8, 1.5))
                self._select_boss_resume_if_visible()
                confirm_clicked = self._click_resume_send_button()
                logger.info("BOSS直聘: 已点击简历发送按钮")
                if confirm_clicked:
                    time.sleep(random.uniform(0.8, 1.5))
                return confirm_clicked or self._page_contains_resume_sent_tokens()

        if upload_succeeded and self._page_contains_resume_sent_tokens():
            return True

        logger.warning("BOSS直聘: 未找到简历发送按钮，且未确认附件简历已发送")
        return False

    def _select_boss_resume_if_visible(self) -> bool:
        try:
            result = self.browser.execute_script(
                """
                const isVisible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  return rect.width > 0 && rect.height > 0;
                };
                const clickNode = (node) => {
                  if (!node || !isVisible(node)) return false;
                  try { node.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
                  try { node.click(); } catch (_) {}
                  try {
                    node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                  } catch (_) {}
                  return true;
                };
                const textOf = (node) => (node.innerText || node.textContent || '').trim();
                const dialogRoots = Array.from(document.querySelectorAll(
                  '[role="dialog"], [class*="modal"], [class*="dialog"], [class*="popup"], [class*="layer"], [class*="resume"]'
                )).filter((node) => isVisible(node) && textOf(node).includes('简历'));
                const roots = dialogRoots.length ? dialogRoots : [document];

                for (const root of roots) {
                  const inputs = Array.from(root.querySelectorAll('input[type="radio"], input[type="checkbox"]')).filter(isVisible);
                  const input = inputs.find((node) => !node.checked) || inputs[0];
                  if (clickNode(input)) {
                    return { ok: true, stage: 'input_selected' };
                  }
                }

                const selectors = [
                  '.resume-item',
                  '.resume-card',
                  '.resume-list li',
                  '[class*="resume"][class*="item"]',
                  '[class*="resume"][class*="card"]',
                  '[class*="resume"][class*="list"] li',
                  'label'
                ];
                for (const root of roots) {
                  for (const selector of selectors) {
                    const nodes = Array.from(root.querySelectorAll(selector)).filter((node) => {
                      if (!isVisible(node)) return false;
                      const text = textOf(node);
                      if (!text || !text.includes('简历')) return false;
                      if (text.includes('发送') || text.includes('确认') || text.includes('上传')) return false;
                      return true;
                    });
                    if (clickNode(nodes[0])) {
                      return { ok: true, stage: 'card_selected' };
                    }
                  }
                }

                return { ok: false, stage: dialogRoots.length ? 'resume_option_not_found' : 'dialog_not_found' };
                """
            )
            if result and result.get("ok"):
                logger.info(f"BOSS直聘: 已选中简历({result.get('stage')})")
                time.sleep(random.uniform(0.4, 0.8))
                return True
            logger.debug(f"BOSS直聘: 未检测到需要选择的简历弹窗: {result}")
        except Exception as exc:
            logger.debug(f"BOSS直聘选择简历失败: {exc}")
        return False

    def _click_resume_send_button(self) -> bool:
        self._select_boss_resume_if_visible()
        send_button_candidates = [
            "//button[contains(normalize-space(.), '发送简历')]",
            "//button[contains(normalize-space(.), '发送附件简历')]",
            "//button[contains(normalize-space(.), '确认投递')]",
            "//button[contains(normalize-space(.), '确认发送')]",
            "//button[contains(normalize-space(.), '立即投递')]",
            "//button[contains(normalize-space(.), '投递简历')]",
            "//button[contains(normalize-space(.), '发送附件')]",
            "//a[contains(normalize-space(.), '发送简历')]",
            "//span[contains(normalize-space(.), '发送简历')]",
            "button.send-resume-btn",
            "button[data-selector='send-resume-confirm']",
        ]
        for selector in send_button_candidates:
            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "xpath" if selector.startswith("//") else "css",
                    "selector": selector,
                    "timeout": 3,
                }
            )
            if click.get("ok", False):
                time.sleep(random.uniform(0.8, 1.5))
                logger.info("已点击简历发送按钮")
                return True
        return False

    def _page_contains_resume_sent_tokens(self) -> bool:
        try:
            evidence = self.browser.execute_script(
                """
                const visible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  return style.display !== 'none' && style.visibility !== 'hidden'
                    && rect.width > 0 && rect.height > 0;
                };
                const read = (selectors) => Array.from(document.querySelectorAll(selectors))
                  .filter(visible).map(node => (node.innerText || '').trim())
                  .filter(Boolean).join(' ');
                return {
                  chat: read('.message-item, .chat-message, .message-list li, .chat-record li'),
                  toast: read('[role="alert"], .toast, .el-message, .message-tip')
                };
                """
            ) or {}
        except Exception:
            return False
        return resume_delivery_confirmed(
            evidence.get("chat", ""), evidence.get("toast", "")
        )

    def _send_boss_common_greeting(self) -> bool:
        """Send the configured BOSS quick reply from the Common tab."""
        try:
            result = self.browser.execute_script(
                """
                const targetIndex = arguments[0] || 0;
                const isVisible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  return rect.width > 0 && rect.height > 0;
                };
                const clickNode = (node) => {
                  if (!node || !isVisible(node)) return false;
                  try { node.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
                  try { node.click(); } catch (_) {}
                  try {
                    node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                  } catch (_) {}
                  return true;
                };
                const nodeText = (node) => (node.innerText || node.textContent || '').trim();
                const candidates = Array.from(document.querySelectorAll('button, a, span, div, li, [role="button"], [role="tab"]'))
                  .filter(isVisible);

                const commonTab = candidates.find((node) => {
                  const text = nodeText(node);
                  return text === '常用' || text === '常用语' || text.includes('常用语');
                });
                if (!clickNode(commonTab)) {
                  return { ok: false, stage: 'common_tab_not_found' };
                }

                return { ok: true, stage: 'tab_clicked' };
                """,
                self.boss_common_greeting_index,
            )
            if not result or not result.get("ok"):
                logger.warning(f"BOSS常用语页签点击失败: {result}")
                return False

            time.sleep(random.uniform(0.4, 0.8))
            phrase_result = self.browser.execute_script(
                """
                const targetIndex = arguments[0] || 0;
                const isVisible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  return rect.width > 0 && rect.height > 0;
                };
                const clickNode = (node) => {
                  if (!node || !isVisible(node)) return false;
                  try { node.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
                  try { node.click(); } catch (_) {}
                  try {
                    node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                  } catch (_) {}
                  return true;
                };
                const textOf = (node) => (node.innerText || node.textContent || '').trim();
                const roots = Array.from(document.querySelectorAll(
                  '[class*="phrase"], [class*="common"], [class*="reply"], [class*="quick"], [class*="template"], [class*="greet"], [class*="chat"]'
                )).filter(isVisible);
                const scope = roots.length ? roots : [document];
                const blocked = ['常用', '常用语', '添加', '新增', '编辑', '删除', '管理', '换一换'];
                const phrases = [];

                for (const root of scope) {
                  const nodes = Array.from(root.querySelectorAll('li, p, div, span, button, a, [role="button"]')).filter(isVisible);
                  for (const node of nodes) {
                    const text = textOf(node);
                    if (!text || text.length < 2) continue;
                    if (blocked.some((token) => text === token || text.includes(token))) continue;
                    if (text.length > 260) continue;
                    if (phrases.some((item) => item.text === text)) continue;
                    phrases.push({ node, text });
                  }
                }

                const picked = phrases[targetIndex] || phrases[0];
                if (!picked || !clickNode(picked.node)) {
                  return { ok: false, stage: 'phrase_not_found', count: phrases.length };
                }
                return { ok: true, stage: 'phrase_clicked', text: picked.text, count: phrases.length };
                """,
                self.boss_common_greeting_index,
            )
            if phrase_result and phrase_result.get("ok"):
                logger.info(
                    f"BOSS直聘: 已点击常用语第 {self.boss_common_greeting_index + 1} 条"
                )
                time.sleep(random.uniform(0.6, 1.0))
                return True
            logger.warning(f"BOSS常用语点击失败: {phrase_result}")
            return False
        except Exception as exc:
            logger.warning(f"BOSS常用语发送失败: {exc}")
            return False

    def _page_contains_liepin_resume_success_tokens(self) -> bool:
        try:
            source = (self.browser.get_page_source() or "").lower()
        except Exception:
            return False
        tokens = [
            "已投递",
            "投递成功",
            "申请成功",
            "简历已发送",
            "已发送简历",
            "已向对方发送简历",
            "已给对方发送简历",
            "发送成功",
            "已申请",
            "附件简历",
            "附件已发送",
            "发送附件简历",
        ]
        return any(token.lower() in source for token in tokens)

    def _click_first_visible_element(
        self,
        selectors: List[str],
        *,
        description: str,
        fallback_timeout: int = 1,
    ) -> bool:
        for selector in selectors:
            by_type = By.XPATH if selector.startswith("//") else By.CSS_SELECTOR
            try:
                elements = self.browser.find_elements_safe(by_type, selector)
            except Exception:
                elements = []

            for element in elements[:3]:
                try:
                    if element and element.is_displayed() and element.is_enabled():
                        self.browser.human_click(element)
                        logger.info(f"{description}: {selector}")
                        return True
                except Exception:
                    continue

            if fallback_timeout <= 0:
                continue

            click = self.browser_actions.run(
                {
                    "action": "click",
                    "by": "xpath" if selector.startswith("//") else "css",
                    "selector": selector,
                    "timeout": fallback_timeout,
                }
            )
            if click.get("ok", False):
                logger.info(f"{description}(等待后): {selector}")
                return True

        return False

    def _click_first_visible_text_match(
        self,
        texts: List[str],
        *,
        description: str,
    ) -> bool:
        try:
            clicked_text = self.browser.execute_script(
                """
                const targets = Array.from(document.querySelectorAll('button, a, div, span, label'));
                const wanted = arguments[0] || [];
                for (const node of targets) {
                    const text = (node.innerText || node.textContent || '').trim();
                    if (!text) continue;
                    if (!wanted.some(token => text.includes(token))) continue;
                    const style = window.getComputedStyle(node);
                    if (style.display === 'none' || style.visibility === 'hidden') continue;
                    const rect = node.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) continue;
                    node.click();
                    return text;
                }
                return null;
                """,
                texts,
            )
            if clicked_text:
                logger.info(f"{description}: {clicked_text}")
                return True
        except Exception as exc:
            logger.debug(f"{description}失败: {exc}")
        return False

    def _wait_for_liepin_chat_window_ready(self, timeout_seconds: float = 12.0) -> bool:
        deadline = time.time() + max(3.0, float(timeout_seconds or 0))
        selectors = [
            "#chat-input",
            ".chat-input",
            ".chat-box",
            ".im-chat",
            ".chat-toolbar",
            ".chat-box-ft",
            'textarea[placeholder*="输入"]',
            'div[contenteditable="true"]',
        ]
        while time.time() < deadline:
            self._raise_if_interrupted("等待猎聘聊天窗口出现")
            for selector in selectors:
                try:
                    elements = self.browser.find_elements_safe(By.CSS_SELECTOR, selector)
                except Exception:
                    elements = []
                for element in elements[:3]:
                    try:
                        if element and element.is_displayed():
                            return True
                    except Exception:
                        continue
            time.sleep(0.25)
        return False

    def _click_liepin_entry_button(
        self,
        element,
        selector: str,
        by_type: str,
        *,
        description: str,
    ) -> bool:
        self._raise_if_interrupted(f"{description}前")
        try:
            if element and element.is_displayed() and element.is_enabled():
                try:
                    self.browser.execute_script(
                        """
                        const node = arguments[0];
                        if (!node) return false;
                        try { node.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
                        try { node.click(); } catch (_) {}
                        try {
                          node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                        } catch (_) {}
                        return true;
                        """,
                        element,
                    )
                    logger.info(f"{description}(元素直点): {selector}")
                    return True
                except Exception as exc:
                    logger.debug(f"{description}元素直点失败: {exc}")
        except Exception:
            pass

        click_result = self.browser_actions.run(
            {
                "action": "click",
                "by": by_type,
                "selector": selector,
                "timeout": 2,
            }
        )
        if click_result.get("ok", False):
            logger.info(f"{description}(动作点击): {selector}")
            return True
        logger.warning(f"{description}失败: {click_result.get('error', '点击失败')}")
        return False

    def _click_liepin_dialog_primary_action(self) -> bool:
        try:
            clicked = self.browser.execute_script(
                """
                const wanted = ['立即投递', '确认投递', '发送简历', '投递'];
                const containers = Array.from(document.querySelectorAll('[class*="modal"], [class*="dialog"], .layer-content'));
                const visibleContainers = containers.filter(node => {
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  if (rect.width <= 0 || rect.height <= 0) return false;
                  const text = (node.innerText || node.textContent || '').trim();
                  return text.includes('选择附件简历') || text.includes('在线简历') || text.includes('附件简历');
                });
                const roots = visibleContainers.length ? visibleContainers : [document];
                for (const root of roots) {
                  const buttons = Array.from(root.querySelectorAll('button, a, [role="button"]'));
                  for (const node of buttons) {
                    const text = (node.innerText || node.textContent || '').trim();
                    if (!wanted.some(token => text.includes(token))) continue;
                    const style = window.getComputedStyle(node);
                    const rect = node.getBoundingClientRect();
                    if (style.display === 'none' || style.visibility === 'hidden') continue;
                    if (rect.width <= 0 || rect.height <= 0) continue;
                    if (node.disabled || node.getAttribute('aria-disabled') === 'true') continue;
                    node.click();
                    return text;
                  }
                }
                return null;
                """
            )
            if clicked:
                logger.info(f"已点击猎聘弹窗主按钮: {clicked}")
                return True
        except Exception as exc:
            logger.debug(f"猎聘弹窗主按钮点击失败: {exc}")
        return False

    def _complete_liepin_resume_dialog_fast(self) -> bool:
        """在可见的猎聘简历弹窗里定向选择第一份简历并点击主按钮。"""
        try:
            result = self.browser.execute_script(
                """
                const dialogTokens = ['选择附件简历', '在线简历', '附件简历'];
                const primaryTokens = ['立即投递', '确认投递', '发送简历', '投递'];

                const isVisible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  return rect.width > 0 && rect.height > 0;
                };

                const dialogRoots = Array.from(
                  document.querySelectorAll('[class*="modal"], [class*="dialog"], .layer-content, [role="dialog"]')
                ).filter((node) => {
                  if (!isVisible(node)) return false;
                  const text = (node.innerText || node.textContent || '').trim();
                  return dialogTokens.some((token) => text.includes(token));
                });

                if (!dialogRoots.length) {
                  return { ok: false, stage: 'dialog_not_found' };
                }

                const root = dialogRoots[dialogRoots.length - 1];

                const clickNode = (node) => {
                  if (!node || !isVisible(node)) return false;
                  try { node.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
                  try { node.click(); } catch (_) {}
                  try {
                    node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                  } catch (_) {}
                  return true;
                };

                let selected = false;
                const radioSelectors = [
                  'input[type="radio"]',
                  '[role="radio"]',
                  '.radio',
                  '.resume-item',
                  '.resume-card',
                  '.resume-list li',
                  '[class*="resume"] [class*="item"]',
                ];

                for (const selector of radioSelectors) {
                  const nodes = Array.from(root.querySelectorAll(selector)).filter(isVisible);
                  if (!nodes.length) continue;
                  const target = nodes[0];
                  if (clickNode(target)) {
                    selected = true;
                    break;
                  }
                }

                const buttons = Array.from(root.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
                for (const button of buttons) {
                  const text = (button.innerText || button.textContent || '').trim();
                  if (!primaryTokens.some((token) => text.includes(token))) continue;
                  if (button.disabled || button.getAttribute('aria-disabled') === 'true') continue;
                  clickNode(button);
                  return { ok: true, stage: 'submit_clicked', text, selected };
                }

                return { ok: false, stage: 'submit_not_found', selected };
                """
            )
            if isinstance(result, dict) and result.get("ok"):
                logger.info(
                    f"猎聘弹窗快速提交流程成功: stage={result.get('stage')}, text={result.get('text')}, selected={result.get('selected')}"
                )
                return True
            logger.debug(f"猎聘弹窗快速提交流程未完成: {result}")
        except Exception as exc:
            logger.debug(f"猎聘弹窗快速提交流程失败: {exc}")
        return False

    def _wait_for_liepin_resume_delivery_confirmation(self, timeout_seconds: float = 8.0) -> bool:
        """等待猎聘发简历后的可见确认。"""
        deadline = time.time() + max(2.0, float(timeout_seconds or 0))
        while time.time() < deadline:
            self._raise_if_interrupted("等待猎聘发送简历确认")
            if self._page_contains_liepin_resume_success_tokens():
                return True
            try:
                state = self.browser.execute_script(
                    """
                    const isVisible = (node) => {
                      if (!node) return false;
                      const style = window.getComputedStyle(node);
                      const rect = node.getBoundingClientRect();
                      if (style.display === 'none' || style.visibility === 'hidden') return false;
                      return rect.width > 0 && rect.height > 0;
                    };

                    const pageText = (document.body?.innerText || '').trim();
                    const dialogRoots = Array.from(
                      document.querySelectorAll('[class*="modal"], [class*="dialog"], .layer-content, [role="dialog"]')
                    ).filter((node) => {
                      if (!isVisible(node)) return false;
                      const text = (node.innerText || node.textContent || '').trim();
                      return text.includes('选择附件简历') || text.includes('在线简历') || text.includes('附件简历');
                    });

                    return {
                      dialogOpen: dialogRoots.length > 0,
                      pageText,
                    };
                    """
                )
                if isinstance(state, dict):
                    page_text = str(state.get("pageText") or "")
                    dialog_open = bool(state.get("dialogOpen"))
                    if any(
                        token in page_text
                        for token in ["已发送简历", "简历已发送", "发送成功", "已投递", "申请成功"]
                    ):
                        return True
                    if not dialog_open and any(
                        token in page_text for token in ["发简历", "附件简历", "在线简历"]
                    ):
                        # 弹窗已消失且页面已进入简历相关状态，给一次短缓冲再复检。
                        time.sleep(0.4)
                        if self._page_contains_liepin_resume_success_tokens():
                            return True
            except Exception:
                pass
            time.sleep(0.35)
        return False

    def _type_liepin_chat_greeting_fast(self, message: str) -> bool:
        try:
            filled = self.browser.execute_script(
                """
                const message = arguments[0] || '';
                const candidates = Array.from(
                  document.querySelectorAll(
                    '#chat-input, .chat-input, textarea[placeholder*="输入"], textarea, div[contenteditable="true"]'
                  )
                );
                for (const node of candidates) {
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') continue;
                  if (rect.width <= 0 || rect.height <= 0) continue;
                  node.focus();
                  if (node.tagName === 'TEXTAREA' || node.tagName === 'INPUT') {
                    node.value = message;
                    node.dispatchEvent(new Event('input', { bubbles: true }));
                    node.dispatchEvent(new Event('change', { bubbles: true }));
                  } else {
                    node.textContent = message;
                    node.dispatchEvent(new InputEvent('input', { bubbles: true, data: message, inputType: 'insertText' }));
                  }
                  return true;
                }
                return false;
                """,
                message,
            )
            return bool(filled)
        except Exception as exc:
            logger.debug(f"猎聘聊天快速填入招呼语失败: {exc}")
            return False

    def _clear_liepin_chat_input(self) -> bool:
        try:
            cleared = self.browser.execute_script(
                """
                const candidates = Array.from(
                  document.querySelectorAll(
                    '#chat-input, .chat-input, textarea[placeholder*="输入"], textarea, div[contenteditable="true"]'
                  )
                );
                for (const node of candidates) {
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') continue;
                  if (rect.width <= 0 || rect.height <= 0) continue;
                  node.focus();
                  if (node.tagName === 'TEXTAREA' || node.tagName === 'INPUT') {
                    node.value = '';
                    node.dispatchEvent(new Event('input', { bubbles: true }));
                    node.dispatchEvent(new Event('change', { bubbles: true }));
                  } else {
                    node.textContent = '';
                    node.dispatchEvent(new InputEvent('input', { bubbles: true, data: null, inputType: 'deleteContentBackward' }));
                  }
                  return true;
                }
                return false;
                """
            )
            return bool(cleared)
        except Exception as exc:
            logger.debug(f"清空猎聘聊天输入框失败: {exc}")
            return False

    def _is_liepin_chat_send_enabled(self) -> bool:
        try:
            state = self.browser.execute_script(
                """
                const wanted = ['发送', '发出'];
                const candidates = Array.from(
                  document.querySelectorAll(".send-btn, button[type='submit'], .btn-send, .chat-box button, .im-chat button")
                );
                for (const node of candidates) {
                  const text = (node.innerText || node.textContent || '').trim();
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') continue;
                  if (rect.width <= 0 || rect.height <= 0) continue;
                  if (text && wanted.some(token => text.includes(token))) {
                    return !(node.disabled || node.getAttribute('aria-disabled') === 'true');
                  }
                }
                return false;
                """
            )
            return bool(state)
        except Exception as exc:
            logger.debug(f"检查猎聘发送按钮状态失败: {exc}")
            return False

    def _click_liepin_chat_resume_button_fast(self) -> bool:
        try:
            clicked = self.browser.execute_script(
                """
                const wanted = ['发简历', '发送简历', '投简历', '附件简历', '发附件'];
                const isVisible = (node) => {
                  if (!node) return false;
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') return false;
                  return rect.width > 0 && rect.height > 0;
                };

                const roots = Array.from(document.querySelectorAll('.chat-box-ft, .chat-toolbar, .chat-input-toolbar, .im-chat-toolbar, .sojob-chat-toolbar, .chat-box, .im-chat'))
                  .filter(isVisible);
                const scopes = roots.length ? roots : [document];

                for (const root of scopes) {
                  const nodes = Array.from(root.querySelectorAll('button, a, div, span, [role="button"]'));
                  for (const node of nodes) {
                    const text = (node.innerText || node.textContent || '').trim();
                    if (!text || !wanted.some((token) => text.includes(token))) continue;
                    if (!isVisible(node)) continue;
                    const disabled = node.disabled || node.getAttribute?.('aria-disabled') === 'true';
                    if (disabled) continue;
                    const target = node.closest?.('button, a, [role="button"]') || node;
                    target.click();
                    try {
                      target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                    } catch (_) {}
                    return text;
                  }
                }
                return null;
                """
            )
            if clicked:
                logger.info(f"已点击猎聘聊天区发简历按钮: {clicked}")
                return True
        except Exception as exc:
            logger.debug(f"猎聘聊天区发简历按钮点击失败: {exc}")
        return False

    def _click_liepin_chat_send_fast(self) -> bool:
        try:
            clicked = self.browser.execute_script(
                """
                const wanted = ['发送', '发出'];
                const candidates = Array.from(
                  document.querySelectorAll(".send-btn, button[type='submit'], .btn-send, .chat-box button, .im-chat button")
                );
                for (const node of candidates) {
                  const text = (node.innerText || node.textContent || '').trim();
                  const style = window.getComputedStyle(node);
                  const rect = node.getBoundingClientRect();
                  if (style.display === 'none' || style.visibility === 'hidden') continue;
                  if (rect.width <= 0 || rect.height <= 0) continue;
                  if (node.disabled || node.getAttribute('aria-disabled') === 'true') continue;
                  if (text && wanted.some(token => text.includes(token))) {
                    node.click();
                    return text;
                  }
                }
                return null;
                """
            )
            if clicked:
                logger.info(f"已点击猎聘发送按钮: {clicked}")
                return True
        except Exception as exc:
            logger.debug(f"猎聘聊天快速点击发送失败: {exc}")
        return False

    def _try_liepin_send_resume_from_chat(self) -> bool:
        """猎聘聊天窗口发送简历 - 点击'发简历'按钮发送平台在线简历"""
        logger.info("正在寻找猎聘聊天窗口的'发简历'按钮...")
        started_at = time.time()
        budget_seconds = float(
            self.search_config.get("liepin_resume_search_timeout_seconds", 9)
        )

        def _budget_exceeded() -> bool:
            return (time.time() - started_at) >= max(3.0, budget_seconds)

        self._report_progress("猎聘投递进度: 正在聊天窗口内查找发简历入口")

        self._raise_if_interrupted("猎聘聊天区定向点击发简历按钮")
        if self._click_liepin_chat_resume_button_fast():
            self._liepin_micro_pause()
            dialog_handled = self._handle_liepin_resume_select_dialog()
            if dialog_handled:
                return self._wait_for_liepin_resume_delivery_confirmation()
            return self._wait_for_liepin_resume_delivery_confirmation(4.0)

        # 第一步：先做无等待快速探测，避免多个 selector 顺序吃满 timeout。
        css_selectors = [
            'button[data-selector="send-resume"]',
            ".btn-send-resume",
            ".send-resume-btn",
            'button[ka="send_resume"]',
            'button[data-selector="send-attachment-resume"]',
            'button[data-selector="send-attach-resume"]',
            ".send-attachment-resume-btn",
            ".attachment-resume-btn",
            ".btn-send-attachment",
            ".chat-toolbar button",
            ".chat-input-toolbar button",
            ".im-chat-toolbar button",
            '[class*="toolbar"] button',
            ".sojob-chat-toolbar button",
            ".chat-box-ft button",
            ".resume-send-btn",
        ]

        self._raise_if_interrupted("猎聘聊天内查找发简历按钮(快速探测)")
        if self._click_first_visible_element(
            css_selectors,
            description="已点击猎聘发简历按钮(CSS)",
            fallback_timeout=0,
        ):
            self._liepin_micro_pause()
            dialog_handled = self._handle_liepin_resume_select_dialog()
            if dialog_handled:
                return self._wait_for_liepin_resume_delivery_confirmation()
            return self._wait_for_liepin_resume_delivery_confirmation(4.0)

        if _budget_exceeded():
            logger.info("猎聘发简历搜索超时(阶段: 快速CSS)，提前结束")
            return False

        # 第二步：文本匹配，优先处理动态 class 场景。
        self._raise_if_interrupted("猎聘聊天内按文本查找发简历按钮")
        if self._click_first_visible_text_match(
            ["发简历", "发送简历", "投简历", "附件简历", "发附件"],
            description="已通过文本匹配点击猎聘发简历按钮",
        ):
            self._liepin_micro_pause()
            dialog_handled = self._handle_liepin_resume_select_dialog()
            if dialog_handled:
                return self._wait_for_liepin_resume_delivery_confirmation()
            return self._wait_for_liepin_resume_delivery_confirmation(4.0)

        if _budget_exceeded():
            logger.info("猎聘发简历搜索超时(阶段: 文本匹配)，提前结束")
            return False

        # 第三步：短等待 XPath/CSS 兜底。
        xpath_selectors = [
            "//button[contains(., '发简历')]",
            "//a[contains(., '发简历')]",
            "//button[contains(., '投简历')]",
            "//a[contains(., '投简历')]",
            "//button[contains(., '发送附件简历')]",
            "//a[contains(., '发送附件简历')]",
            "//button[contains(., '附件简历')]",
            "//a[contains(., '附件简历')]",
            "//button[contains(., '发附件')]",
            "//a[contains(., '发附件')]",
            "//span[contains(., '发简历')]/parent::button",
            "//span[contains(., '发简历')]/parent::a",
            "//div[contains(@class, 'toolbar')]//button[contains(., '发简历')]",
            "//div[contains(@class, 'toolbar')]//a[contains(., '发简历')]",
            "//div[contains(@class, 'chat')]//button[contains(., '发简历')]",
            "//div[contains(@class, 'chat')]//a[contains(., '发简历')]",
            "//*[text()='发简历']",
            "//*[contains(text(), '发简历') and (self::button or self::a or self::div or self::span)]",
            "//*[contains(text(), '简历') and contains(@class, 'toolbar')]",
        ]

        self._raise_if_interrupted("猎聘聊天内查找发简历按钮(兜底)")
        combined_selectors = css_selectors[:6] + xpath_selectors
        if self._click_first_visible_element(
            combined_selectors,
            description="已点击猎聘发简历按钮(兜底)",
            fallback_timeout=1,
        ):
            self._liepin_micro_pause()
            dialog_handled = self._handle_liepin_resume_select_dialog()
            if dialog_handled:
                return self._wait_for_liepin_resume_delivery_confirmation()
            return self._wait_for_liepin_resume_delivery_confirmation(4.0)

        logger.warning("未找到猎聘'发简历'按钮")
        return False

    def _handle_liepin_resume_select_dialog(self) -> bool:
        """处理猎聘'选择附件简历'弹窗 - 自动选择简历并点击立即投递"""
        logger.info("开始处理猎聘简历选择弹窗...")
        started_at = time.time()
        budget_seconds = float(
            self.search_config.get("liepin_dialog_timeout_seconds", 7)
        )

        def _budget_exceeded() -> bool:
            return (time.time() - started_at) >= max(2.0, budget_seconds)

        self._report_progress("猎聘投递进度: 正在处理简历选择弹窗")

        # 快速检测弹窗
        quick_dialog_selectors = [
            '[class*="modal"]',
            '[class*="dialog"]',
            ".layer-content",
        ]

        dialog_found = False
        for selector in quick_dialog_selectors:
            self._raise_if_interrupted("猎聘简历弹窗检测")
            if _budget_exceeded():
                logger.info("简历弹窗处理超时(阶段: 弹窗检测)")
                return False
            try:
                elements = self.browser.find_elements_safe(By.CSS_SELECTOR, selector)
                if any(el.is_displayed() for el in elements):
                    dialog_found = True
                    logger.info(f"检测到弹窗: {selector}")
                    break
            except Exception:
                continue

        if not dialog_found:
            logger.info("未检测到弹窗容器，尝试直接查找投递按钮...")
            direct_submit_selectors = [
                '//button[contains(., "立即投递")]',
                '//button[contains(., "确认投递")]',
                '//a[contains(., "立即投递")]',
            ]
            self._raise_if_interrupted("猎聘简历弹窗直接投递")
            if self._click_first_visible_element(
                direct_submit_selectors,
                description="直接点击投递按钮成功",
                fallback_timeout=1,
            ):
                self._liepin_micro_pause()
                return True
            logger.warning("未检测到简历选择弹窗")
            return False

        # 等待弹窗稳定
        time.sleep(random.uniform(0.2, 0.35))

        self._raise_if_interrupted("猎聘简历弹窗快速提交流程")
        if not _budget_exceeded() and self._complete_liepin_resume_dialog_fast():
            time.sleep(random.uniform(1.0, 1.4))
            return self._wait_for_liepin_resume_delivery_confirmation(6.0)

        # 1. 选择简历（点击第一个简历的radio按钮）
        resume_radio_selectors = [
            '.resume-item input[type="radio"]',
            ".resume-item .radio",
            '.resume-list input[type="radio"]',
            'input[name="resume"]',
            '.dialog-resume-select input[type="radio"]',
            '//input[@type="radio"]',
            ".radio-input",
            'input[type="radio"]',
        ]

        resume_selected = False
        self._raise_if_interrupted("猎聘简历弹窗选择简历")
        if not _budget_exceeded():
            resume_selected = self._click_first_visible_element(
                resume_radio_selectors,
                description="已选择简历",
                fallback_timeout=1,
            )
            if resume_selected:
                time.sleep(random.uniform(0.5, 1))

        if not resume_selected:
            logger.info(
                "未手动选择简历，将直接点击确认按钮（网站通常会自动选择第一份）"
            )

        # 2. 点击弹窗中的"确认/投递"按钮
        submit_btn_selectors = [
            'button[class*="primary"]',
            'button[class*="confirm"]',
            'button[class*="submit"]',
            'button[class*="apply"]',
            '[class*="dialog"] button[class*="primary"]',
            '[class*="dialog"] button[class*="confirm"]',
            '[class*="modal"] button[class*="primary"]',
            '[class*="modal"] button[class*="confirm"]',
            '[class*="layer"] button',
            ".layer-content button",
        ]

        self._raise_if_interrupted("猎聘简历弹窗确认投递")
        if _budget_exceeded():
            logger.info("简历弹窗处理超时(阶段: 投递按钮)")
            return False
        if self._click_liepin_dialog_primary_action() or self._click_first_visible_text_match(
            ["立即投递", "确认投递", "投递", "发送简历"],
            description="已点击投递按钮(文本匹配)",
        ) or self._click_first_visible_element(
            submit_btn_selectors,
            description="已点击投递按钮",
            fallback_timeout=1,
        ):
            time.sleep(random.uniform(1.0, 1.6))
            return self._wait_for_liepin_resume_delivery_confirmation(6.0)

        logger.warning("未能完成简历选择和投递")
        return False

    def _send_greeting(self, job: Dict, greeting: str) -> bool:
        message = (greeting or "").strip()
        if self.platform == "boss" and self.boss_use_common_greeting:
            if self._send_boss_common_greeting():
                return True
            logger.warning("BOSS常用语发送失败，回退到输入配置招呼语")

        if not message:
            return False

        try:
            platform_label = "猎聘" if self.platform == "liepin" else "BOSS"
            self._report_progress(f"{platform_label}投递进度: 正在聊天窗口内填写招呼语")
            self._raise_if_interrupted("发送招呼语前")
            if self.platform == "liepin":
                self._clear_liepin_chat_input()
            type_result = self.browser_actions.run(
                {
                    "action": "type",
                    "by": "css",
                    "selector": '#chat-input, .chat-input, textarea[placeholder*="输入"], textarea, div[contenteditable="true"]',
                    "text": message,
                    "timeout": 4,
                }
            )
            typed = type_result.get("ok", False)
            if not typed:
                typed = self._type_liepin_chat_greeting_fast(message)
            if not typed:
                logger.debug(f"未找到输入框，跳过发送问候语: {job.get('title')}")
                return False

            self._raise_if_interrupted("发送招呼语后准备点击发送")
            time.sleep(0.5)
            self._report_progress(f"{platform_label}投递进度: 招呼语已填写，准备发送")
            if self.platform == "liepin" and not self._is_liepin_chat_send_enabled():
                self._report_progress(f"{platform_label}投递进度: 发送按钮未激活，正在补发输入事件")
                logger.info("猎聘发送按钮仍未激活，尝试用JS输入事件补发一次")
                self._type_liepin_chat_greeting_fast(message)
                time.sleep(0.3)
            click_send_ok = (
                self._click_liepin_chat_send_fast()
                if self.platform == "liepin"
                else False
            )
            if not click_send_ok:
                click_send = self.browser_actions.run(
                    {
                        "action": "click",
                        "by": "css",
                        "selector": ".send-btn, button[type='submit'], .btn-send",
                        "timeout": 2,
                    }
                )
                click_send_ok = click_send.get("ok", False)
            if not click_send_ok:
                self._raise_if_interrupted("发送招呼语后回车发送")
                input_box = self.browser.wait_for_element(
                    By.CSS_SELECTOR,
                    '#chat-input, .chat-input, textarea[placeholder*="输入"], textarea, div[contenteditable="true"]',
                    timeout=2,
                )
                if input_box:
                    # Fallback for chat UI without visible send button.
                    input_box.send_keys(Keys.ENTER)
                    click_send_ok = True

            time.sleep(0.3)
            if self.platform == "liepin" and self._is_liepin_chat_send_enabled():
                logger.warning("猎聘招呼语发送后按钮仍可点击，可能尚未真正发出")
            logger.debug("已发送AI问候语")
            return click_send_ok
        except Exception as e:
            logger.debug(f"发送问候语失败: {e}")
            return False

    def prepare_apply_queue(
        self, jobs: List[Dict], limit: Optional[int] = None
    ) -> List[Dict]:
        """Build a review-first queue with pre-generated messages."""
        queue = []
        enforce_score = not self.require_confirmation
        if limit is None or limit <= 0:
            candidates = jobs
        else:
            candidates = jobs[:limit]

        for idx, job in enumerate(candidates, start=1):
            job_id = job.get("job_id")
            if not job_id:
                continue
            company = str(job.get("company") or "").strip()
            title = str(job.get("title") or "").strip()
            job_url = str(job.get("url") or "").strip()
            if self.db.is_applied(job_id):
                continue
            if company and title and self.db.is_applied_by_company_title(company, title):
                continue
            if self.db.has_successful_apply_record(job_url, company, title, job_id):
                continue
            if self.db.has_contacted_apply_record(job_url, company, title, job_id):
                continue
            if enforce_score and self._below_score_threshold(job):
                continue

            message = self._resolve_greeting(job, allow_ai=False)
            queued = dict(job)
            queued["_ai_message"] = message
            queued["_queue_rank"] = idx
            queued["_queued_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            queue.append(queued)
        return queue

    def run_batch(self, jobs: List[Dict]) -> Dict:
        results = {"success": 0, "failed": 0, "skipped": 0, "dry_run": 0}
        daily_limit = int(self.apply_config.get("daily_limit", 30) or 0)
        hourly_limit = int(self.apply_config.get("hourly_limit", 10) or 0)
        applied_today = self.db.get_today_applied_count()
        remaining = len(jobs) if daily_limit <= 0 else (daily_limit - applied_today)

        if daily_limit > 0 and remaining <= 0:
            logger.warning(f"今日投递已达上限: {daily_limit}")
            return results

        delay = self.apply_config.get("delay_between", {})
        min_delay = delay.get("min", 8)
        max_delay = delay.get("max", 15)

        hourly_count = 0
        hourly_start = time.time()

        for job in jobs[:remaining]:
            if self._check_stopped():
                logger.info("任务已停止，退出投递循环")
                break

            if hourly_limit > 0 and hourly_count >= hourly_limit:
                elapsed = time.time() - hourly_start
                if elapsed < 3600:
                    wait_time = 3600 - elapsed + random.uniform(60, 300)
                    logger.info(
                        f"小时投递达上限 {hourly_limit}，等待 {wait_time / 60:.1f} 分钟..."
                    )

                    stop_wait_start = time.time()
                    while time.time() - stop_wait_start < wait_time:
                        if self._check_stopped():
                            logger.info("任务已停止，退出等待")
                            return results
                        time.sleep(1)

                hourly_count = 0
                hourly_start = time.time()

            status = self.apply_job(job)
            if status not in results:
                status = "failed"
            results[status] += 1

            if status == "success":
                hourly_count += 1
                wait_time = random.uniform(min_delay, max_delay)

                if random.random() < 0.15:
                    extra_wait = random.uniform(30, 90)
                    wait_time += extra_wait
                    logger.info(f"随机长停顿，额外等待 {extra_wait:.0f} 秒")

                logger.info(f"等待 {wait_time:.1f} 秒后继续...")

                stop_wait_start = time.time()
                while time.time() - stop_wait_start < wait_time:
                    if self._check_stopped():
                        logger.info("任务已停止，退出等待")
                        return results
                    time.sleep(0.5)

            elif status == "dry_run":
                time.sleep(random.uniform(0.2, 0.8))

        return results
