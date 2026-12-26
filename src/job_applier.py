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
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from .ai_assistant import ApplyAIAssistant
from .browser import Browser
from .browser_actions import BrowserActionExecutor
from . import boss_local_state as boss
from .boss_local_state import BossSecurityStop, classify_chat_button, resume_delivery_confirmed
from .database import Database
from .liepin import (
    ACTION_UNCONFIRMED, CHAT_MISMATCH, CHAT_NOT_READY, RESUME_UNCONFIRMED, LiepinDeliveryPaused,
    LiepinSearchUnavailable, liepin_search_url,
)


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
        self._liepin_target = ""
        self._boss_target = None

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
        if not self.resume_file or not Path(self.resume_file).is_file():
            return False
        # A chat can also contain photo and generic file pickers. A file
        # selection may start the upload immediately, even on a hidden input.
        self._guard_boss_send()
        inputs = self.browser.execute_script("""
            return [...document.querySelectorAll('input[type="file"]')].filter(el => {
                const owner = el.closest('.upload-resume-btn, .btn-upload-resume, '
                    + '[data-selector="upload-resume"], .resume-upload, .upload-resume, label');
                const visible = owner || el;
                if (!visible.getClientRects().length || getComputedStyle(visible).visibility === 'hidden')
                    return false;
                const label = [el.name, el.id, el.getAttribute('aria-label'), owner?.innerText,
                    owner?.className, owner?.dataset.selector].join(' ');
                return /简历|resume/i.test(label);
            });
        """)
        if not inputs:
            return False
        if len(inputs) != 1 or not inputs[0].is_enabled() or inputs[0].get_attribute("value"):
            raise RuntimeError("无法确认唯一的空白简历上传框")
        self._guard_boss_send()
        try:
            inputs[0].send_keys(self.resume_file)
            time.sleep(random.uniform(1, 2))
            logger.info("已选择简历文件")
            return True
        except Exception as exc:
            raise RuntimeError("无法确认上传结果") from exc

    def _try_upload_configured_resume(self) -> bool:
        if not self.require_configured_resume:
            return False
        if not self.resume_file or not Path(self.resume_file).is_file():
            logger.error(f"配置的简历文件不存在: {self.resume_file}")
            return False

        # First try direct file input upload.
        if self._upload_resume_via_file_input():
            return True

        # Never use the site's default attachment when a local file was specified.
        trigger = ".upload-resume-btn, .btn-upload-resume, button[data-selector='upload-resume']"
        if self._click_boss_once(trigger, timeout=2):
            time.sleep(random.uniform(0.6, 1.2))
            return self._upload_resume_via_file_input()
        return False

    def _click_boss_once(self, selector: str, timeout: int = 3) -> bool:
        # A missing element allows another lookup. A failed click is ambiguous
        # and must unwind to the caller, never trigger another click or Enter.
        by = By.XPATH if selector.startswith("//") else By.CSS_SELECTOR
        element = self.browser.wait_for_clickable(by, selector, timeout=timeout, unique=True)
        self._guard_boss_send()
        if not element:
            return False
        element.click()
        return True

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

    @staticmethod
    def _liepin_target_url(url: str) -> str:
        parsed = urlparse(url or "")
        if (parsed.scheme == "https" and parsed.netloc in ("www.liepin.com", "liepin.com")
                and re.fullmatch(r"/(?:job|a)/[0-9]+\.shtml", parsed.path)):
            return "https://www.liepin.com" + parsed.path
        return ""

    def _liepin_job_state(self, target: str):
        current = self.browser.get_current_url()
        session = self._liepin_session_state(current)
        if session == "verification":
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.VERIFY)
        if session == "login" and (self._liepin_target_url(current) == target
                                   or urlparse(current).path.startswith("/user/login")
                                   or urlparse(current).hostname == "passport.liepin.com"):
            return {"action": "login"}
        if session != "signed_in" or self._liepin_target_url(current) != target:
            return None
        return self.browser.execute_script(r"""
            const visible = node => node.getClientRects().length &&
                getComputedStyle(node).visibility !== 'hidden';
            const areas = [...document.querySelectorAll(
                '.job-apply-operate, .job-apply-content, .job-title-box, .job-main-title'
            )].filter(visible);
            const text = areas.map(node => node.innerText).join('\n');
            if (/已停招|已下线|已关闭|暂停招聘|停止招聘/.test(text)) return {action:'closed'};
            if (/已投递|投递成功|已申请/.test(text)) return {action:'applied'};
            if (/继续沟通/.test(text)) return {action:'contacted'};
            const buttons = [...document.querySelectorAll(
                '.job-apply-operate a, .job-apply-operate button, .job-apply-content a, ' +
                '.job-apply-content button, .recruiter-container [data-selector="chat-chat"]'
            )].filter(el => visible(el) && !el.matches(':disabled,.disabled,[aria-disabled="true"]'));
            for (const element of buttons) {
                const label = element.innerText.trim();
                if (label === '继续聊' && element.matches('[data-selector="chat-chat"]'))
                    return {action:'existing_chat', element};
                if (/^(聊一聊|立即沟通|立即聊天)$/.test(label)) return {action:'chat', element};
                if (/^(投简历|投递简历|立即投递|立即申请|申请职位)$/.test(label)) return {action:'apply', element};
            }
            return null;
        """)

    def _wait_for_liepin_job(self, target: str, timeout=12):
        previous = None

        def stable(_):
            nonlocal previous
            self._raise_if_interrupted("等待猎聘职位页")
            try:
                state = self._liepin_job_state(target)
            except LiepinDeliveryPaused:
                raise
            except (WebDriverException, RuntimeError) as exc:
                raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE) from exc
            action = state and state["action"]
            ready = action and action == previous
            previous = action
            return state if ready else False

        try:
            return WebDriverWait(self.browser.driver, timeout).until(stable)
        except TimeoutException as exc:
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE) from exc

    def prepare_liepin_job(self, url: str) -> bool:
        """Open a job once. Only a visible sign-out should trigger manual login."""
        target = self._liepin_target_url(url)
        if not target:
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE)
        if self._liepin_target != target:
            self._raise_if_interrupted("打开猎聘职位页")
            try:
                if not self.browser.is_session_alive():
                    raise RuntimeError("猎聘窗口已关闭")
                self.browser.open_url(target)
            except (RuntimeError, WebDriverException) as exc:
                raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE) from exc
            self._liepin_target = target
        return self._wait_for_liepin_job(target)["action"] != "login"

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

        if self.platform == "liepin":
            self.browser.open_liepin_login()
            if self.liepin_logged_in():
                return True
        elif Browser.is_boss_url(current_url):
            logger.info(f"检测到当前已在BOSS页面，保留现场等待登录: {current_url}")
            if self._check_login_status():
                logger.info("当前BOSS页面已登录")
                return True
        else:
            self.browser.open_url(self.base_url)
            time.sleep(5)

        self._focus_boss_window()

        if self.platform == "boss":
            self.ensure_boss_access(allow_login=True)
        if self.platform == "boss" and self.browser.load_cookies():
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
        if self.platform != "boss":
            return
        try:
            driver = self.browser.driver
            if not driver:
                return
            for handle in driver.window_handles:
                driver.switch_to.window(handle)
                current_url = (driver.current_url or "").lower()
                if Browser.is_boss_url(current_url):
                    self.browser._bind_task_window()
                    return
        except Exception as e:
            logger.debug(f"聚焦 BOSS 标签页失败: {e}")

    def _liepin_session_state(self, current: str) -> str:
        if not Browser.is_liepin_url(current):
            return "unknown"
        parsed = urlparse(current)
        if parsed.hostname == "safe.liepin.com" or parsed.path.endswith(("/verify.html", "/security.html")):
            return "verification"
        return self.browser.execute_script(r"""
            const visible = selector => Array.from(document.querySelectorAll(selector))
                .some(node => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden');
            const text = document.body?.innerText || '';
            if (/安全验证|行为验证|访问异常|请完成验证|请拖动滑块/.test(text)) return 'verification';
            if (visible('.header-quick-menu-not-login') || /登录\s*\/\s*注册|密码登录|扫码登录/.test(text))
                return 'login';
            if (visible('.header-quick-menu-login .header-quick-menu-username, ' +
                        '.header-quick-menu-login .header-quick-menu-user-photo, ' +
                        '.header-quick-menu-user, .header-quick-menu-avatar')) return 'signed_in';
            return 'unknown';
        """)

    def liepin_logged_in(self) -> bool:
        try:
            current = self.browser.get_current_url()
            parsed = urlparse(current)
            if parsed.path.startswith("/user/login") or parsed.hostname == "passport.liepin.com":
                return False
            return self._liepin_session_state(current) == "signed_in"
        except Exception:
            return False

    def _check_login_status(self) -> bool:
        if self.platform == "liepin":
            return self.liepin_logged_in()
        return self.boss_logged_in()

    def boss_logged_in(self) -> bool:
        current = self.ensure_boss_access(allow_login=True)
        if not Browser.is_boss_url(current) or self._boss_sign_in_page(current):
            return False
        # Job cards and recruiter avatars are visible even when signed out.
        return self.browser.execute_script("""
            const visible = selector => [...document.querySelectorAll(selector)]
                .some(node => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden');
            if (visible('.login-box, .login-form, .login-dialog, .qrcode-login')) return false;
            return visible('.nav-figure, .user-nav, .geek-avatar, .nav-avatar, .nav-figure-img')
                || /我的在线简历|我的投递/.test(document.body?.innerText || '');
        """) is True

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

    @staticmethod
    def _boss_sign_in_page(current: str) -> bool:
        path = urlparse(current).path.lower().rstrip("/")
        return path in ("/web/user", "/web/passport") or path.startswith(
            ("/web/user/login", "/web/passport/"))

    def ensure_boss_access(self, page_source: Optional[str] = None, *, allow_login: bool = False) -> str:
        """Read only the current page. A challenge must stop all automatic actions."""
        current = ""
        text = page_source
        if self.browser:
            current = self.browser.get_current_url() or ""
            if getattr(self.browser, "driver", None):
                visible = self.browser.execute_script("return document.body?.innerText || '';")
                if isinstance(visible, str) and visible:
                    text = visible
            if text is None:
                text = self.browser.get_page_source()
        self._check_boss_access(current, text or "")
        if not allow_login and self._boss_sign_in_page(current):
            raise BossSecurityStop(boss.LOGIN)
        return current

    @staticmethod
    def _check_boss_access(current: str, text: str) -> None:
        if boss.blocked(current) or boss.blocked(text):
            raise BossSecurityStop(boss.BLOCKED)
        if any(token in current.lower() for token in (
            "verify.html", "security.html", "/web/passport/zp/verify",
            "/web/user/safe/verify-slider", "/web/common/security-check", "_security_check=",
        )) or any(token in text.lower() for token in (
            "安全验证", "行为验证", "请完成验证", "请拖动滑块", "verifysms",
        )) or re.search("短信验证(?!码)", text):
            raise BossSecurityStop(boss.VERIFY)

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

                self.ensure_boss_access()
                try:
                    self._random_pause(20, 40)
                    self.ensure_boss_access()
                    self.browser_actions.run_checked({"action": "navigate", "url": url})
                    self.ensure_boss_access()
                    logger.info("等待页面加载...")

                    def read_results(driver):
                        self._raise_if_interrupted("等待职位列表")
                        source = driver.page_source
                        self.ensure_boss_access(source)
                        if not Browser.is_boss_url(driver.current_url):
                            raise BossSecurityStop(boss.LOGIN)
                        if "加载中" in source or not is_job_list_ready(driver.current_url, source):
                            return False
                        return source

                    page_source = WebDriverWait(self.browser.driver, 25).until(read_results)
                    if "job-empty" in page_source and "/job_detail/" not in page_source:
                        return []
                    jobs = self._parse_job_list(page_source)
                    if jobs:
                        return jobs
                    raise RuntimeError("职位解析结果为空")
                except BossSecurityStop:
                    raise
                except Exception as e:
                    last_error = e
                    logger.warning(f"搜索URL[{idx}]失败: {e}")
                    if boss.stop_kind(str(e)):
                        raise BossSecurityStop(str(e)) from e
                    self.ensure_boss_access()
                    if self._check_stopped() or "invalid session" in str(e).lower():
                        raise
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
            except BossSecurityStop:
                raise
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
        except BossSecurityStop:
            raise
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
        if not self.browser:
            raise RuntimeError("猎聘抓取需要浏览器实例")

        keyword = self.search_config.get("keywords", "")
        city_name = self.search_config.get("city_name", "北京")
        search_url = liepin_search_url(keyword, city_name, page)
        logger.info(
            f"搜索猎聘职位: {keyword}, 城市: {city_name}, 页码: {page}"
        )

        self._random_pause(3, 6)
        self.browser.open_url(search_url)

        def read_results(driver):
            self._raise_if_interrupted("等待猎聘职位列表")
            current = driver.current_url
            if not Browser.is_liepin_url(current) or "/user/login" in current:
                raise LiepinSearchUnavailable("猎聘职位页未能打开")
            source = driver.page_source or ""
            if self._is_security_verification_page(source):
                raise RuntimeError("猎聘触发安全验证，已停止当前批次，请手动验证后再恢复")
            if "job-card-pc-container" in source or "jobCardPcContainer" in source:
                jobs = self._parse_liepin_job_list(source)
                if jobs:
                    return (jobs,)
            # Only an explicit, visible empty state means there are no matches.
            if driver.execute_script("""
                return !!document.querySelector('.job-empty')?.getClientRects().length ||
                    document.body?.innerText.includes('暂时没有找到符合条件的职位');
            """):
                return ([],)
            return False

        try:
            # Allow redirects to settle before interpreting the first result.
            time.sleep(2)
            results, = WebDriverWait(self.browser.driver, 20, poll_frequency=1).until(read_results)
            return results
        except TimeoutException as exc:
            raise LiepinSearchUnavailable("猎聘职位列表未能加载") from exc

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
                final_url = resp.geturl()
                raw = resp.read()
                encoding = resp.headers.get_content_charset() or "utf-8"
                page_source = raw.decode(encoding, errors="ignore")
        except HTTPError as e:
            if e.code in (403, 429):
                raise BossSecurityStop(boss.BLOCKED) from e
            raise RuntimeError(f"HTTP抓取失败({e.code}): {url}")
        except URLError as e:
            raise RuntimeError(f"HTTP抓取网络异常: {e}")

        self._check_boss_access(final_url, page_source)
        if not Browser.is_boss_url(final_url) or self._boss_sign_in_page(final_url):
            raise BossSecurityStop(boss.LOGIN)
        if not page_source or len(page_source) < 200:
            raise RuntimeError("HTTP抓取内容异常，页面过短")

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
            logger.warning("未找到职位元素")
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
        cards = soup.select("div.job-card-pc-container, div.jobCardPcContainer")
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

    @staticmethod
    def _card_requirements(card):
        # Only use text present on this card. Never navigate away from the search page.
        description = card.select_one('[itemprop="description"], .job-description, .job-desc, .job-detail-section')
        tags = card.select('.job-tags span, .job-labels span, .tag-list li, [class*="skill"] span')
        return {"description": description.get_text(" ", strip=True)[:12000] if description else "",
                "tags": " ".join(t.get_text(strip=True) for t in tags)[:600]}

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
        if not tag_values:
            # The current layout uses generated CSS classes for both tags.
            details = link.find_all("div", recursive=False)
            if len(details) > 1:
                tag_values = [span.get_text(strip=True) for span in details[1].select("span")]
        experience = tag_values[0] if tag_values else ""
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
            **self._card_requirements(item),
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
                **self._card_requirements(scope),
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
        self.ensure_boss_access()
        self.browser_actions.run_checked({"action": "navigate", "url": url})
        self.ensure_boss_access()

        self._random_pause(20, 40)
        source = self.browser.get_page_source()
        self.ensure_boss_access(source)
        soup = BeautifulSoup(source, "html.parser")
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
                "manual_review": status == "unconfirmed" or "人工" in self.last_failure_reason
                or "安全验证" in self.last_failure_reason
                or (self.platform == "boss" and bool(boss.stop_kind(self.last_failure_reason))),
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

        contact_attempted = False

        def incomplete(reason: str) -> str:
            status = "unconfirmed" if contact_attempted else "failed"
            self._set_failure_reason(reason)
            self.db.log_action(job_id, "apply", status, reason)
            return status

        try:
            self.ensure_boss_access()
            if self.require_configured_resume and not Path(self.resume_file).is_file():
                return incomplete(boss.MISSING_RESUME)
            if not boss.matches_job_url(url, str(job_id)):
                return incomplete("无法确认 BS 职位与所选岗位一致")
            self._report_progress("BOSS投递进度: 进入职位页前等待")
            self._random_pause(20, 40)
            self.ensure_boss_access()
            self.browser_actions.run_checked({"action": "navigate", "url": url})
            self.ensure_boss_access()

            self._report_progress("BOSS投递进度: 准备查找沟通按钮")
            self._random_pause(20, 40)
            chat_btn = self.browser.wait_for_clickable(
                By.CSS_SELECTOR, self.BOSS_CHAT_BUTTON_SELECTOR, timeout=8, unique=True
            )
            current = self.ensure_boss_access()
            if not boss.matches_job_url(current, str(job_id)):
                return incomplete("无法确认 BS 职位与所选岗位一致")
            if not chat_btn:
                return incomplete(boss.NO_BUTTON)

            button_state = classify_chat_button(chat_btn.text)
            if button_state == "contacted":
                reason = "已与招聘方沟通（页面显示继续沟通），避免重复打招呼"
                self._set_skip_reason(reason)
                self.db.save_job(job)
                self.db.update_status(job_id, "chatting")
                self.db.log_action(job_id, "apply", "skipped", reason)
                return "skipped"
            if button_state != "new":
                reason = "当前职位不可沟通"
                self._set_skip_reason(reason)
                self.db.log_action(job_id, "apply", "skipped", reason)
                return "skipped"

            self._report_progress("BOSS投递进度: 已找到沟通按钮，准备点击")
            self._random_pause(20, 40)
            current = self.ensure_boss_access()
            self._raise_if_interrupted("开聊前")
            if self.dry_run:
                return "dry_run"
            if not boss.matches_job_url(current, str(job_id)):
                return incomplete("无法确认 BS 职位与所选岗位一致")
            if classify_chat_button(chat_btn.text) != "new":
                self._set_skip_reason("沟通状态已变化，请核对职位")
                return "skipped"

            # Opening a chat may itself send a greeting. Claim the job before
            # the one click, even for Web approvals that have no jobs row yet.
            if not self.db.reserve_boss_contact(job):
                self._set_skip_reason("该岗位已处理，避免重复联系")
                return "skipped"
            self._boss_target = job
            contact_attempted = True
            chat_btn.click()
            self.ensure_boss_access()
            wait = self.human_like_config.get("wait_after_click", 20)
            self._random_pause(wait * .8, wait * 1.5)
            self._guard_boss_send()
            if self._page_contains_resume_sent_tokens():
                return incomplete(boss.UNCONFIRMED)

            def send_resume_once() -> bool:
                self._report_progress("BOSS投递进度: 准备发送简历")
                self._guard_boss_send()
                attempted = self._try_send_resume_from_chat()
                self.ensure_boss_access()
                return attempted and self.boss_chat_matches(job) and self._page_contains_resume_sent_tokens()

            if self.boss_select_resume_before_greeting:
                if not send_resume_once():
                    return incomplete(boss.UNCONFIRMED)

            self._report_progress("BOSS投递进度: 已进入沟通页，准备发送招呼语")
            if not self.boss_use_common_greeting:
                greeting = self._resolve_greeting(job)
            self._guard_boss_send()
            greeted = self._send_greeting(job, greeting)
            self.ensure_boss_access()
            if not greeted:
                return incomplete(boss.UNCONFIRMED)

            if not self.boss_select_resume_before_greeting:
                # A delayed receipt from the chat cannot prove this submission.
                if self._page_contains_resume_sent_tokens() or not send_resume_once():
                    return incomplete(boss.UNCONFIRMED)

            self.db.update_status(job_id, "applied")
            self.db.log_action(job_id, "apply", "success", "已确认简历发送回执")
            return "success"
        except BossSecurityStop as exc:
            return incomplete(str(exc))
        except Exception as exc:
            logger.warning("BS 岗位处理未完成: {}", type(exc).__name__)
            try:
                self.ensure_boss_access()
            except BossSecurityStop as stopped:
                return incomplete(str(stopped))
            except Exception:
                pass
            return incomplete(boss.UNCONFIRMED if contact_attempted else "BS 职位页未能打开，请检查登录状态")
        finally:
            self._boss_target = None

    def boss_chat_matches(self, job: Dict) -> bool:
        """Only a visible, unambiguous conversation header can identify the recipient."""
        current = self.ensure_boss_access()
        if not job or not Browser.is_boss_url(current):
            return False
        header = self.browser.execute_script("""
            const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
            const headers = [...document.querySelectorAll(
                '.chat-header, .chat-job, .chat-job-info, .chat-wrap .job-info, .chat-con .job-info'
            )].filter(visible);
            return {
                links: [...new Set(headers.flatMap(el => [...el.querySelectorAll('a[href*="/job_detail/"]')]
                    .filter(visible).map(a => a.href)))],
                text: headers.map(el => el.innerText.trim()).filter(Boolean)
            };
        """)
        if not isinstance(header, dict):
            return False
        links = header.get("links", [])
        if links:
            return all(boss.matches_job_url(link, str(job.get("job_id") or "")) for link in links)
        title, company = (str(job.get(key) or "").strip() for key in ("title", "company"))
        text = header.get("text", [])
        if not title or not company or len(text) != 1:
            return False
        fields = {line.strip() for line in text[0].splitlines()}
        return title in fields and company in fields

    def _guard_boss_send(self, job=None):
        self._raise_if_interrupted("BS 操作前")
        if self.dry_run:
            raise RuntimeError("已切换到模拟模式")
        if not self.boss_chat_matches(job or self._boss_target):
            raise RuntimeError("未能核对 BS 会话对应的职位")

    def inspect_boss_page(self) -> Dict:
        """Return only the readiness decisions needed by the session check."""
        if self.platform != "boss":
            raise RuntimeError("仅支持检查 BOSS直聘 页面")
        try:
            logged_in = self.boss_logged_in()
        except BossSecurityStop as exc:
            return dict(logged_in=False, security_required=str(exc) == boss.VERIFY,
                        blocked=str(exc) == boss.BLOCKED, chat_button_found=False)
        buttons = self.browser.find_elements_safe(By.CSS_SELECTOR, self.BOSS_CHAT_BUTTON_SELECTOR)
        found = any(el.is_displayed() and el.is_enabled() for el in buttons)
        return dict(logged_in=logged_in, security_required=False, blocked=False, chat_button_found=found)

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

        self._report_progress("正在核对猎聘职位和投递入口")
        self._liepin_pause()
        target = self._liepin_target_url(url)
        if not target or str(job_id) != self._extract_liepin_job_id_from_url(target):
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE)
        if self._liepin_target != target:
            if not self.prepare_liepin_job(url):
                raise LiepinDeliveryPaused(LiepinDeliveryPaused.LOGIN)
        state = self._wait_for_liepin_job(target)
        action_type = state["action"]
        if action_type == "login":
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.LOGIN)
        if action_type == "existing_chat" and not job.get("_retry_liepin_chat"):
            action_type = "contacted"
        if action_type in {"closed", "applied", "contacted"}:
            reason = {"closed": "猎聘职位已停招或下线", "applied": "猎聘已投递过",
                      "contacted": "已与招聘方沟通过，避免重复打招呼"}[action_type]
            self._set_skip_reason(reason)
            if action_type != "contacted":
                self.db.update_status(job_id, "unavailable" if action_type == "closed" else "applied")
            self.db.log_action(job_id, "apply", "skipped", reason)
            return "skipped"

        self._raise_if_interrupted("点击猎聘投递入口")
        try:
            current = self.browser.get_current_url()
        except (WebDriverException, RuntimeError) as exc:
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE) from exc
        if self._liepin_target_url(current) != target:
            raise LiepinDeliveryPaused(LiepinDeliveryPaused.PAGE)
        try:
            # Never replay a click. An interrupted response may already have
            # opened a conversation or submitted the application.
            state["element"].click()
            return self._finish_liepin_application(job, greeting, action_type)
        except (WebDriverException, RuntimeError, TimeoutError):
            return self._liepin_unconfirmed(job_id, ACTION_UNCONFIRMED)

    def _liepin_unconfirmed(self, job_id, reason):
        self._set_failure_reason(reason)
        self.db.log_action(job_id, "apply", "unconfirmed", reason)
        return "unconfirmed"

    def _finish_liepin_application(self, job: Dict, greeting: str, action_type: str) -> str:
        job_id = job["job_id"]
        self._liepin_micro_pause()

        if action_type in {"chat", "existing_chat"}:
            self._report_progress("猎聘投递进度: 等待聊天窗口出现")
            title = job.get("title", "")
            ready = self._wait_for_liepin_chat_window_ready(title=title)
            chat = self._liepin_im_context(title)
            mismatch = (chat is not None and not chat["matched"]) or (
                action_type == "existing_chat" and chat is None and ready
            )
            if not ready or mismatch:
                reason = CHAT_MISMATCH if mismatch else CHAT_NOT_READY
                self.db.log_action(job_id, "apply", "failed", reason)
                self._set_failure_reason(reason)
                return "failed"
            if chat and (chat["priorResume"] or chat.get("toast")):
                reason = "猎聘会话中已有简历记录，请在猎聘核对，避免重复发送"
                self._set_skip_reason(reason)
                self.db.log_action(job_id, "apply", "skipped", reason)
                return "skipped"

            self.db.update_status(job_id, "chatting")
            self.db.log_action(job_id, "apply", "chatting", "已进入猎聘聊天窗口")
            # The current Liepin IM client can post its own greeting on open.
            # Do not add another greeting, including on a user-approved retry.
            if not chat and not job.get("_retry_liepin_chat") and greeting:
                self._report_progress("猎聘投递进度: 准备发送招呼语")
                if not self._send_greeting(job, greeting):
                    reason = "未能确认猎聘招呼语已发送，请查看聊天记录"
                    self.db.log_action(job_id, "apply", "failed", reason)
                    self._set_failure_reason(reason)
                    return "failed"
                self._liepin_micro_pause()
            self._report_progress("正在检查猎聘聊天窗口中的简历投递入口")
            resume_sent = self._try_liepin_send_resume_from_chat(title if chat else None)
        else:
            # A direct application can finish immediately or open a dialog.
            # Never click the page's original entry again as a fallback.
            resume_sent = self._handle_liepin_resume_select_dialog()

        if resume_sent:
            self.db.update_status(job_id, "applied")
            self.db.log_action(job_id, "apply", "success", "猎聘已确认简历投递成功")
            return "success"

        return self._liepin_unconfirmed(job_id, RESUME_UNCONFIRMED)

    def _try_send_resume_from_chat(self) -> bool:
        if self.require_configured_resume:
            if not self._try_upload_configured_resume():
                return False
            self.ensure_boss_access()
            return self._page_contains_resume_sent_tokens() or self._click_resume_send_button()

        entry = (
            ".send-resume-btn, .btn-send-resume, button[data-selector='send-resume'], "
            "button[ka='send_resume'], .resume-attach-btn, .attachment-resume-btn, "
            "button[data-selector='send-attachment-resume'], button[ka='send_attach_resume']"
        )
        if not self._click_boss_once(entry):
            return False
        time.sleep(random.uniform(0.8, 1.5))
        self.ensure_boss_access()
        return self._page_contains_resume_sent_tokens() or self._click_resume_send_button()

    def _click_resume_send_button(self) -> bool:
        # The entry may already have sent the resume. Never click it again.
        # Only confirm a distinct dialog with one explicit attachment choice.
        self._guard_boss_send()
        button = self.browser.execute_script("""
            const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
            const dialogs = [...document.querySelectorAll('[role="dialog"], .dialog-wrap, .modal, .dialog')]
                .filter(el => visible(el) && el.innerText.includes('简历'));
            const roots = dialogs.filter(el => !dialogs.some(other => other !== el && el.contains(other)));
            if (roots.length !== 1) return null;
            const dialog = roots[0];
            const options = [...dialog.querySelectorAll('input[type="radio"], input[type="checkbox"]')];
            const selected = options.filter(el => el.checked);
            if (options.length && selected.length !== 1) return null;
            const cards = [...dialog.querySelectorAll('.resume-item, .resume-card, .resume-list li')].filter(visible);
            if (!options.length && cards.length > 1) return null;
            const file = arguments[0];
            const scope = selected[0]?.closest('label, .resume-item, .resume-card, li') || dialog;
            if (file && !scope.innerText.includes(file)) return null;
            const buttons = [...dialog.querySelectorAll('button, [role="button"]')]
                .filter(el => visible(el) && !el.matches(':disabled,[aria-disabled="true"]')
                    && /^(确认投递|确认发送|发送简历|发送附件简历|投递简历)$/.test(el.innerText.trim()));
            return buttons.length === 1 ? buttons[0] : null;
        """, Path(self.resume_file).name if self.require_configured_resume else "")
        if not button:
            return False
        self._guard_boss_send()
        button.click()
        time.sleep(random.uniform(0.8, 1.5))
        return True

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
                  .filter(Boolean).join('\\n');
                return {
                  chat: read('.message-item, .chat-message, .message-list li, .chat-record li'),
                  toast: read('[role="alert"], .toast, .el-message, .message-tip')
                };
                """
            ) or {}
        except Exception as exc:
            raise RuntimeError("无法读取 BS 聊天回执") from exc
        return resume_delivery_confirmed(
            evidence.get("chat", ""), evidence.get("toast", "")
        )

    def _send_boss_common_greeting(self, job: Dict) -> bool:
        """Send the configured BOSS quick reply from the Common tab."""
        self._guard_boss_send(job)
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
                  node.click();
                  return true;
                };
                const nodeText = (node) => (node.innerText || node.textContent || '').trim();
                const candidates = Array.from(document.querySelectorAll('button, a, span, div, li, [role="button"], [role="tab"]'))
                  .filter(isVisible);

                const commonTab = candidates.find((node) => {
                  const text = nodeText(node);
                  return text === '常用' || text === '常用语';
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
            self._guard_boss_send(job)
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
                  node.click();
                  return true;
                };
                const textOf = (node) => (node.innerText || node.textContent || '').trim();
                const roots = Array.from(document.querySelectorAll(
                  '[class*="phrase"], [class*="common"], [class*="reply"], [class*="quick"], [class*="template"], [class*="greet"]'
                )).filter(isVisible);
                const scope = roots;
                const blocked = ['常用', '常用语', '添加', '新增', '编辑', '删除', '管理', '换一换'];
                const phrases = [];

                for (const root of scope) {
                  const nodes = Array.from(root.querySelectorAll('li, button, [role="button"], [role="option"]')).filter(isVisible);
                  for (const node of nodes) {
                    const text = textOf(node);
                    if (!text || text.length < 2) continue;
                    if (blocked.some((token) => text === token || text.includes(token))) continue;
                    if (text.length > 260) continue;
                    if (phrases.some((item) => item.text === text)) continue;
                    phrases.push({ node, text });
                  }
                }

                const picked = phrases[targetIndex];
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
        except BossSecurityStop:
            raise
        except Exception as exc:
            logger.warning(f"BOSS常用语发送失败: {exc}")
            return False

    def _liepin_target_active(self) -> bool:
        return bool(
            self._liepin_target
            and self._liepin_target_url(self.browser.get_current_url()) == self._liepin_target
            and self.liepin_logged_in()
        )

    def _page_contains_liepin_resume_success_tokens(self) -> bool:
        return bool(self.browser.execute_script("""
            return [...document.querySelectorAll(
                '.job-apply-operate, .job-apply-content, .chat-box, .im-chat, ' +
                '[role="alert"], [role="status"], [role="dialog"]:not(:has(.im-ui-chat-container)), ' +
                '.ant-message, .ant-notification, .ant-im-message'
            )].some(node => node.getClientRects().length && !node.closest('.im-ui-chat-container, .im-ui-contact-list-wrapper') &&
                !/失败|未成功|未投递|发送中|重试|撤回|未发送/.test(node.innerText) &&
                /已投递|投递成功|申请成功|简历已发送|已发送简历|已向对方发送简历|已给对方发送简历|附件已发送|已申请/.test(node.innerText));
        """))

    def _liepin_im_context(self, title: str):
        """Inspect only the active conversation, excluding the contact list and other jobs."""
        return self.browser.execute_script(r"""
            const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
            const boxes = [...document.querySelectorAll('.im-ui-chat-container')].filter(visible);
            if (!boxes.length) return null;
            if (boxes.length !== 1) return {matched:false};
            const box = boxes[0];
            const normalize = text => (text || '').replace(/\s+/g, '').toLowerCase();
            const title = normalize(arguments[0]);
            const header = [...box.querySelectorAll('a, span, h3, h4, [title]')].filter(el =>
                visible(el) && !el.closest('.im-ui-message-list-wrapper, .im-ui-contact-list-wrapper, .im-ui-chat-input'));
            const jobs = header.filter(el => el.matches('a[href]') && /^\/(a|job)\/\d+\.shtml$/.test(el.pathname));
            const matched = jobs.length ? jobs.every(el => el.pathname === location.pathname)
                : !!title && header.some(el => normalize(el.innerText) === title || normalize(el.title) === title);
            const list = box.querySelector('.im-ui-message-list-wrapper');
            const input = box.querySelector('.im-ui-chat-input textarea.im-ui-textarea');
            const resume = box.querySelector('.im-ui-chat-input .im-ui-action-button.action-resume');
            const messages = list ? [...list.querySelectorAll(
                '.im-ui-message-item-send, .im-ui-system-tip'
            )].filter(visible) : [];
            // Only a sent resume in this job's active thread is a receipt.
            // A picker, an inbound card, a generic file or a pending bubble is not.
            const cardSelector = '[class*="resume" i], [data-message-type="resume"], [data-type="resume"]';
            const card = el => el.matches(cardSelector) || [...el.querySelectorAll(cardSelector)].some(visible);
            const receipt = /^(?:你|您)?(?:已(?:向对方|给对方)?发送(?:了)?(?:一份)?(?:在线|附件)?简历|(?:在线|附件)?简历(?:已发送|发送成功|已送达|投递成功)|投递成功|已投递)[！。!]*$/;
            const toast = [...document.querySelectorAll(
                '.ant-message, .ant-im-message, .ant-notification, [role="alert"], [role="status"]'
            )].some(el => visible(el) && !el.closest('.im-ui-chat-container, .im-ui-contact-list-wrapper') &&
                receipt.test(el.innerText.replace(/\s+/g, '')));
            const evidence = el => {
                const text = el.innerText.replace(/\s+/g, '');
                const state = [...el.querySelectorAll('[data-status],[data-send-status]')].filter(visible).concat(el)
                    .map(n => (n.dataset.sendStatus || n.dataset.status || '').toLowerCase());
                if (/失败|未成功|未投递|未发送|发送中|上传中|撤回|重发|重试|未送达/.test(text) ||
                    state.some(x => /^(failed|error|sending|uploading|pending|revoked)$/.test(x)) ||
                    el.querySelector('.sending,.failed,.send-failed,[class*="message-fail"],[aria-busy="true"]')) return false;
                if (receipt.test(text)) return true;
                if (!el.matches('.im-ui-message-item-send')) return false;
                const resume = card(el) || (el.querySelector('[class*="attachment"]') && /简历/.test(text));
                if (!resume) return false;
                return state.some(x => /^(sent|success|delivered|read)$/.test(x)) ||
                    /已发送|发送成功|已送达|已读|未读|对方已(?:查看|接收|下载)/.test(text) ||
                    !!el.querySelector('.is-sent,.send-success,.message-read,[aria-label="已送达"],[title="已读"]');
            };
            const confirmed = messages.some(evidence);
            const priorResume = confirmed || messages.some(el =>
                card(el) || el.querySelector('[class*="attachment"]') ||
                /已发送简历|简历已发送|投递成功|已投递/.test(el.innerText));
            return {
                matched: matched && !!list && visible(list), priorResume, confirmed, toast,
                input: input && visible(input) && !input.disabled && !input.readOnly ? input : null,
                resume: resume && visible(resume) && resume.innerText.trim() === '发简历'
                    && !resume.matches('.disabled,[aria-disabled="true"],[disabled]') ? resume : null
            };
        """, title)

    def _liepin_chat_input(self):
        return self.browser.execute_script("""
            return [...document.querySelectorAll(
                '.im-ui-chat-container .im-ui-chat-input textarea.im-ui-textarea, ' +
                '#chat-input, .chat-input, .chat-input textarea, .chat-input [contenteditable="true"], ' +
                '.chat-box textarea, .im-chat textarea, .chat-box [contenteditable="true"], ' +
                '.im-chat [contenteditable="true"]'
            )].find(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden'
                && !el.disabled && !el.readOnly && (el.matches('input,textarea') || el.isContentEditable)) || null;
        """)

    def _wait_for_liepin_chat_window_ready(self, timeout_seconds: float = 12.0, *, title="") -> bool:
        previous_editor = None

        def ready(_):
            nonlocal previous_editor
            self._raise_if_interrupted("等待猎聘聊天窗口出现")
            if not self._liepin_target_active():
                return False
            chat = self._liepin_im_context(title)
            if chat is None:
                return self._liepin_chat_input()
            # The title, list and editor render separately. Give them time to settle.
            editor = chat.get("input")
            stable = editor and editor == previous_editor
            previous_editor = editor
            return stable and chat["matched"]

        try:
            return bool(WebDriverWait(self.browser.driver, timeout_seconds).until(ready))
        except TimeoutException:
            return False

    def _liepin_resume_dialog_controls(self):
        return self.browser.execute_script("""
            const visible = node => node.getClientRects().length &&
                getComputedStyle(node).visibility !== 'hidden' &&
                !node.matches(':disabled,.disabled,[aria-disabled="true"]');
            for (const root of document.querySelectorAll(
                '[class*="modal"], [class*="dialog"], .layer-content, [role="dialog"]'
            )) {
                if (!visible(root) || root.querySelector('.im-ui-chat-container, .im-ui-chat-input')) continue;
                if (!/选择附件简历|在线简历|附件简历|选择简历|发送简历|投递简历/.test(root.innerText)) continue;
                const option = [...root.querySelectorAll(
                    'input[type="radio"], [role="radio"], .radio, .resume-item, .resume-card, .resume-list li'
                )].find(visible);
                const submit = [...root.querySelectorAll('button, a, [role="button"]')]
                    .find(el => visible(el) && /^(立即投递|确认投递|发送简历|投递|确认发送|发送|确定)$/.test(el.innerText.trim()));
                const selected = root.querySelector('input:checked, [aria-checked="true"], .resume-item.selected');
                if (option || submit) return {option: selected ? null : option, submit};
            }
            return null;
        """)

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

    def _send_liepin_greeting(self, message: str) -> bool:
        # Use the same visible editor that passed the chat readiness check.
        # Never type into unrelated page forms or send an Enter key on retry.
        editor = self._liepin_chat_input()
        if not editor or not self._liepin_target_active():
            return False
        editor.clear()
        editor.send_keys(" ".join(message.splitlines()))

        def send_button(_):
            self._raise_if_interrupted("等待猎聘发送按钮")
            return self.browser.execute_script("""
                const input = arguments[0];
                const root = input.closest('.chat-box, .im-chat, .chat-box-ft, .sojob-chat') || input.parentElement;
                return [...root.querySelectorAll('button, .send-btn, .btn-send, [role="button"]')]
                    .find(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden' &&
                        !el.matches(':disabled,.disabled,[aria-disabled="true"]') &&
                        /^(发送|发出)$/.test(el.innerText.trim())) || null;
            """, editor)

        button = WebDriverWait(self.browser.driver, 4).until(send_button)
        if not self._liepin_target_active():
            return False
        button.click()
        return True

    def _liepin_chat_resume_button(self):
        return self.browser.execute_script("""
            const roots = document.querySelectorAll('.chat-box-ft, .chat-toolbar, .chat-input-toolbar, ' +
                '.im-chat-toolbar, .sojob-chat-toolbar, .chat-box, .im-chat');
            for (const root of roots) {
                for (const el of root.querySelectorAll('button, a, [role="button"], span, div')) {
                    if (!el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') continue;
                    const button = el.closest('button, a, [role="button"]') || el;
                    if (button.matches(':disabled, .disabled, [aria-disabled="true"]')) continue;
                    if (/^(发简历|发送简历|投简历|附件简历|发附件)$/.test(el.innerText.trim()) ||
                        el.matches('[data-selector="send-resume"], .btn-send-resume, .send-resume-btn'))
                        return button;
                }
            }
            return null;
        """)

    def _try_liepin_send_resume_from_chat(self, title: Optional[str] = None) -> bool:
        timeout = float(self.search_config.get("liepin_resume_search_timeout_seconds", 9))

        def find_button(_):
            self._raise_if_interrupted("等待猎聘聊天窗口中的简历入口")
            if not self._liepin_target_active():
                return False
            if title is None:
                return self._liepin_chat_resume_button()
            context = self._liepin_im_context(title)
            if (not context or not context["matched"] or context["priorResume"]
                    or context.get("toast") or not context["input"]):
                return False
            return context["resume"]

        try:
            button = WebDriverWait(self.browser.driver, timeout).until(find_button)
            self._raise_if_interrupted("点击猎聘发简历前")
            self._report_progress("猎聘投递进度: 准备发送简历")
            button.click()
        except TimeoutException:
            return False
        return self._handle_liepin_resume_select_dialog(title)

    def _handle_liepin_resume_select_dialog(self, title: Optional[str] = None) -> bool:
        timeout = float(self.search_config.get("liepin_dialog_timeout_seconds", 7))
        # A single click may send directly, without a confirmation dialog.
        receipt_timeout = max(12, timeout)
        deadline = time.monotonic() + receipt_timeout
        selected = submitted = False
        self._report_progress("正在核对简历发送结果")
        while time.monotonic() < deadline:
            self._raise_if_interrupted("等待猎聘确认投递结果")
            if not self._liepin_target_active():
                return False
            if title is not None:
                chat = self._liepin_im_context(title)
                if not chat and submitted:
                    # A re-render can briefly detach the chat after submission.
                    time.sleep(0.35)
                    continue
                if not chat or not chat["matched"]:
                    return False
                if chat["confirmed"] or chat.get("toast"):
                    return True
                if chat["priorResume"] and not submitted:
                    # A message exists. From this point on only observe its state.
                    submitted = True
                    deadline = time.monotonic() + receipt_timeout
            elif self._page_contains_liepin_resume_success_tokens():
                return True
            if not submitted:
                controls = self._liepin_resume_dialog_controls() or {}
                if not selected and controls.get("option"):
                    controls["option"].click()
                    selected = True
                elif controls.get("submit"):
                    controls["submit"].click()
                    submitted = True
                    deadline = time.monotonic() + receipt_timeout
            time.sleep(0.35)
        return False

    def _send_greeting(self, job: Dict, greeting: str) -> bool:
        message = (greeting or "").strip()
        if self.platform == "boss" and self.boss_use_common_greeting:
            return self._send_boss_common_greeting(job)

        if not message:
            return False

        try:
            platform_label = "猎聘" if self.platform == "liepin" else "BOSS"
            self._report_progress(f"{platform_label}投递进度: 正在聊天窗口内填写招呼语")
            self._raise_if_interrupted("发送招呼语前")
            if self.platform == "liepin":
                return self._send_liepin_greeting(message)
            self._guard_boss_send(job)
            # Never append to a draft, type into another form, or press Enter
            # as a fallback when the send action may already have succeeded.
            box = self.browser.wait_for_clickable(
                By.CSS_SELECTOR, '#chat-input, textarea.chat-input, .chat-input textarea, '
                '.chat-input[contenteditable="true"], .chat-input [contenteditable="true"]',
                timeout=4, unique=True,
            )
            if not box or (box.get_attribute("value") or box.text or "").strip():
                return False
            self._guard_boss_send(job)
            message = " ".join(message.splitlines())
            box.send_keys(message)
            if (box.get_attribute("value") or box.text or "").strip() != message:
                return False
            return self._click_boss_once(".send-btn, .btn-send", timeout=2)
        except BossSecurityStop:
            raise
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
        results = {"success": 0, "failed": 0, "unconfirmed": 0, "skipped": 0, "dry_run": 0}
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
            if self.platform == "boss" and boss.stop_kind(self.last_failure_reason):
                logger.warning("BS 已停止当前批次，请先在平台确认访问状态")
                break

            if status in {"success", "unconfirmed"}:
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
