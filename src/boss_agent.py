import time
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass
from enum import Enum

from loguru import logger


class ActionType(Enum):
    CLICK = "click"
    TYPE = "type"
    SCROLL = "scroll"
    WAIT = "wait"
    SWITCH_FRAME = "switch_frame"
    SWITCH_WINDOW = "switch_window"
    PRESS_KEY = "press_key"
    TAKE_SCREENSHOT = "screenshot"
    EXTRACT = "extract"
    DONE = "done"
    FAIL = "fail"


class RiskLevel(Enum):
    NORMAL = "normal"
    CAPTCHA = "captcha"
    BLOCKED = "blocked"
    LOGIN_REQUIRED = "login_required"


@dataclass
class BrowserTool:
    name: str
    description: str
    parameters: Dict[str, str]


@dataclass
class AgentAction:
    tool: str
    parameters: Dict[str, Any]
    reasoning: str


class BossAgent:
    """AI-driven browser agent for BOSS直聘 to mimic human operation patterns."""

    BOSS_SYSTEM_PROMPT = """你是一个专业的 BOSS直聘 用户，擅长高效浏览职位信息并投递简历。
你的操作非常自然，不会显得像机器人。

核心原则：
1. 每次只执行一个操作，等待页面响应后再决定下一步
2. 操作要有"人味"：随机延迟、偶尔犹豫、自然的鼠标轨迹
3. 遇到弹窗/验证/异常要冷静处理
4. 如果一个操作失败，换个方式尝试，不要放弃

可用工具：click, type, scroll, wait, screenshot, extract, switch_frame, switch_window, press_key

操作指南：
- click: 点击元素，用 css_selector 或 xpath 指定目标
- type: 输入文本到输入框
- scroll: 滚动页面，distance 正数向下负数向上
- wait: 等待元素出现或等待固定时间
- screenshot: 截图保存，用于debug或让AI分析
- extract: 提取页面内容
- switch_frame: 切换到iframe
- switch_window: 切换到新窗口
- press_key: 按键盘按键

重要：当任务完成或确认无法完成时，返回 done 或 fail。

记住：你是在模拟一个真实用户，要像人一样思考和操作。"""

    def __init__(self, browser, ai_client):
        self.browser = browser
        self.ai = ai_client
        self.tools = self._build_tools()
        self.conversation_history: List[Dict] = []
        self.max_iterations = 30
        self.task_description = ""
        self.captcha_keywords = [
            '验证码', 'captcha', 'verify', '安全验证', '图形验证',
            '滑动验证', '点击验证', '人机验证', '安全检测'
        ]
        self.block_keywords = [
            '访问频繁', '操作过于频繁', '请稍后再试', '账号异常',
            '已被限制', '暂时无法访问', '请求过于频繁'
        ]
        self.risk_level = RiskLevel.NORMAL

    def _build_tools(self) -> List[BrowserTool]:
        return [
            BrowserTool(
                name="click",
                description="点击页面元素",
                parameters={"selector": "CSS选择器或XPath", "by": "css|xpath|id"}
            ),
            BrowserTool(
                name="type",
                description="在输入框中输入文本",
                parameters={"selector": "CSS选择器", "text": "要输入的文本", "clear": "是否清空"}
            ),
            BrowserTool(
                name="scroll",
                description="滚动页面",
                parameters={"distance": "滚动像素，正数向下负数向上"}
            ),
            BrowserTool(
                name="wait",
                description="等待元素或等待时间",
                parameters={"selector": "CSS选择器(可选)", "seconds": "秒数(可选)"}
            ),
            BrowserTool(
                name="screenshot",
                description="截图保存",
                parameters={"name": "文件名(可选)"}
            ),
            BrowserTool(
                name="extract",
                description="提取页面内容",
                parameters={"selector": "CSS选择器(可选)"}
            ),
            BrowserTool(
                name="switch_frame",
                description="切换到iframe",
                parameters={"selector": "iframe选择器或索引"}
            ),
            BrowserTool(
                name="switch_window",
                description="切换窗口",
                parameters={"index": "窗口索引"}
            ),
            BrowserTool(
                name="press_key",
                description="按键盘按键",
                parameters={"key": "Enter/Escape/ArrowDown等"}
            ),
        ]

    def _page_state(self) -> Dict[str, Any]:
        """Capture current page state for AI analysis."""
        state = {
            "url": self.browser.get_current_url(),
            "title": self.browser.driver.title if self.browser.driver else "",
            "timestamp": time.time(),
        }
        try:
            state["screenshot"] = self.browser.driver.get_screenshot_as_base64() if self.browser.driver else ""
        except Exception:
            pass
        try:
            interactive_elements = self._get_interactive_elements()
            state["interactive_elements"] = interactive_elements[:15]
            state["element_count"] = len(interactive_elements)
        except Exception as e:
            state["interactive_elements"] = []
            state["element_count"] = 0
            logger.debug(f"获取交互元素失败: {e}")
        return state

    def _get_interactive_elements(self) -> List[Dict[str, str]]:
        """Extract clickable/interactive elements from page."""
        elements = []
        selectors = [
            ("a", "href"),
            ("button", "disabled"),
            ("input", "type"),
            ("div[role='button']", None),
            ("div[onclick]", None),
            (".job-card", None),
            (".job-title-box", None),
            ("[class*='job']", None),
        ]

        for selector, attr in selectors:
            try:
                from selenium.webdriver.common.by import By
                from selenium.webdriver.support.ui import WebDriverWait

                WebDriverWait(self.browser.driver, 3).until(
                    lambda d: d.find_elements(By.CSS_SELECTOR, selector)
                )
                found = self.browser.driver.find_elements(By.CSS_SELECTOR, selector)
                for el in found[:20]:
                    try:
                        if el.is_displayed() and el.rect.get('width', 0) > 0:
                            text = (el.text or "").strip()[:100]
                            tag = el.tag_name
                            if attr and hasattr(el, attr):
                                continue
                            elements.append({
                                "tag": tag,
                                "text": text,
                                "selector": self._get_element_selector(el)
                            })
                    except Exception:
                        continue
            except Exception:
                continue

        return elements[:15]

    def _get_element_selector(self, element) -> str:
        """Generate a unique selector for an element."""
        try:
            if element.id:
                return f"#{element.id}"
        except Exception:
            pass
        try:
            parent = element.find_element("xpath", "..")
            siblings = parent.find_elements("xpath", f"./{element.tag_name}")
            if len(siblings) > 1:
                idx = siblings.index(element) + 1
                return f"{element.tag_name}:nth-of-type({idx})"
        except Exception:
            pass
        try:
            classes = element.get_attribute("class")
            if classes:
                cls = classes.split()[0][:30]
                return f".{cls.replace(' ', '.')}"
        except Exception:
            pass
        return element.tag_name

    def check_captcha(self) -> bool:
        """检测是否出现验证码"""
        try:
            page_source = self.browser.driver.page_source.lower()
            page_text = self.browser.driver.execute_script("return document.body.innerText;") or ""
            
            for keyword in self.captcha_keywords:
                if keyword.lower() in page_source or keyword in page_text:
                    logger.warning(f"检测到验证码关键词: {keyword}")
                    self.risk_level = RiskLevel.CAPTCHA
                    return True
            
            captcha_selectors = [
                'iframe[src*="captcha"]',
                '.captcha-container',
                '#captcha',
                '[class*="captcha"]',
                '[id*="captcha"]',
                '.verify-container',
                '.slide-verify',
                '.geetest'
            ]
            
            from selenium.webdriver.common.by import By
            for selector in captcha_selectors:
                try:
                    elements = self.browser.driver.find_elements(By.CSS_SELECTOR, selector)
                    if elements and any(e.is_displayed() for e in elements):
                        logger.warning(f"检测到验证码元素: {selector}")
                        self.risk_level = RiskLevel.CAPTCHA
                        return True
                except:
                    pass
            
            return False
            
        except Exception as e:
            logger.debug(f"验证码检测失败: {e}")
            return False

    def check_blocked(self) -> bool:
        """检测是否被限制"""
        try:
            page_source = self.browser.driver.page_source.lower()
            page_text = self.browser.driver.execute_script("return document.body.innerText;") or ""
            
            for keyword in self.block_keywords:
                if keyword.lower() in page_source or keyword in page_text:
                    logger.warning(f"检测到限制关键词: {keyword}")
                    self.risk_level = RiskLevel.BLOCKED
                    return True
            
            return False
            
        except Exception as e:
            logger.debug(f"限制检测失败: {e}")
            return False

    def check_login_required(self) -> bool:
        """检测是否需要登录"""
        try:
            page_source = self.browser.driver.page_source.lower()
            current_url = self.browser.driver.current_url.lower()
            
            login_indicators = [
                '请登录', '登录后继续', '立即登录',
                '/login', '/signin', '/auth'
            ]
            
            for indicator in login_indicators:
                if indicator.lower() in page_source or indicator in current_url:
                    self.risk_level = RiskLevel.LOGIN_REQUIRED
                    return True
            
            return False
            
        except Exception as e:
            logger.debug(f"登录检测失败: {e}")
            return False

    def get_risk_level(self) -> RiskLevel:
        """获取当前风险等级"""
        if self.check_blocked():
            return RiskLevel.BLOCKED
        if self.check_captcha():
            return RiskLevel.CAPTCHA
        if self.check_login_required():
            return RiskLevel.LOGIN_REQUIRED
        return RiskLevel.NORMAL

    def wait_for_captcha_resolution(self, timeout: int = 60) -> bool:
        """等待验证码解决"""
        logger.info("等待用户解决验证码...")
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            if not self.check_captcha():
                logger.info("验证码已解决")
                self.risk_level = RiskLevel.NORMAL
                return True
            time.sleep(2)
        
        logger.warning("验证码解决超时")
        return False

    def execute_task(self, task: str) -> Dict[str, Any]:
        """Main entry point: execute a task using AI-driven browser control."""
        self.task_description = task
        self.conversation_history = []
        self.risk_level = RiskLevel.NORMAL

        system_msg = {"role": "system", "content": self.BOSS_SYSTEM_PROMPT}
        task_msg = {
            "role": "user",
            "content": f"任务：{task}\n\n当前页面状态：\n{self._format_page_state()}"
        }

        self.conversation_history.append(system_msg)
        self.conversation_history.append(task_msg)

        logger.info(f"BossAgent 开始执行任务: {task}")

        for iteration in range(self.max_iterations):
            try:
                risk = self.get_risk_level()
                if risk == RiskLevel.CAPTCHA:
                    logger.warning("检测到验证码，等待用户解决...")
                    if not self.wait_for_captcha_resolution(timeout=120):
                        return {"ok": False, "task": task, "reason": "验证码未解决", "iterations": iteration + 1}
                elif risk == RiskLevel.BLOCKED:
                    logger.error("账号被限制，停止执行")
                    return {"ok": False, "task": task, "reason": "账号被风控限制", "iterations": iteration + 1}
                elif risk == RiskLevel.LOGIN_REQUIRED:
                    logger.warning("需要重新登录")
                    return {"ok": False, "task": task, "reason": "需要登录", "iterations": iteration + 1}

                response = self.ai.chat.completions.create(
                    model=self.ai.model,
                    messages=self.conversation_history,
                    temperature=0.3,
                )

                ai_message = response.choices[0].message.content
                self.conversation_history.append({"role": "assistant", "content": ai_message})

                action = self._parse_action(ai_message)
                if action is None:
                    continue

                if action.tool == "done":
                    logger.info(f"BossAgent 任务完成: {task}")
                    return {"ok": True, "task": task, "iterations": iteration + 1}

                if action.tool == "fail":
                    logger.warning(f"BossAgent 任务失败: {action.reasoning}")
                    return {"ok": False, "task": task, "reason": action.reasoning, "iterations": iteration + 1}

                result = self._execute_action(action)

                state_update = self._format_execution_result(action, result)
                self.conversation_history.append({"role": "user", "content": state_update})

                if not result.get("ok"):
                    self.conversation_history.append({
                        "role": "user",
                        "content": f"操作失败: {result.get('error', '未知错误')}，请尝试其他方式或调整策略。"
                    })

                self._random_human_delay()

            except Exception as e:
                logger.error(f"BossAgent 第 {iteration + 1} 次迭代出错: {e}")
                self.conversation_history.append({
                    "role": "user",
                    "content": f"发生错误: {str(e)}，请调整策略重试。"
                })

        return {"ok": False, "task": task, "reason": "达到最大迭代次数", "iterations": self.max_iterations}

    def _format_page_state(self) -> str:
        """Format current page state for AI."""
        state = self._page_state()
        lines = [
            f"URL: {state['url']}",
            f"标题: {state['title']}",
            f"可交互元素数量: {state['element_count']}",
            "",
            "可交互元素:",
        ]
        for i, el in enumerate(state.get("interactive_elements", [])[:10]):
            lines.append(f"  {i+1}. [{el['tag']}] {el['text'][:50]} -> {el['selector']}")

        lines.append("")
        lines.append("(已截取页面截图供分析)")
        return "\n".join(lines)

    def _format_execution_result(self, action: AgentAction, result: Dict) -> str:
        """Format execution result for AI context."""
        status = "✓ 成功" if result.get("ok") else "✗ 失败"
        msg = f"执行: {action.tool}({action.parameters})\n"
        msg += f"结果: {status}\n"
        if result.get("ok"):
            data = result.get("data", "")
            if data:
                msg += f"返回: {str(data)[:200]}\n"
        else:
            msg += f"错误: {result.get('error', '未知错误')}\n"
        msg += f"原因: {action.reasoning}\n"
        return msg

    def _parse_action(self, ai_message: str) -> Optional[AgentAction]:
        """Parse AI response to extract action."""
        import re
        try:
            lines = ai_message.strip().split("\n")
            tool_line = None
            param_lines = []
            reasoning_lines = []
            in_params = False
            in_reasoning = False

            for line in lines:
                line = line.strip()
                if line.startswith("工具:") or line.startswith("tool:"):
                    tool_line = line.split(":", 1)[1].strip().lower()
                    in_params = True
                    continue
                if line.startswith("参数:") or line.startswith("parameters:"):
                    in_params = True
                    in_reasoning = False
                    continue
                if line.startswith("理由:") or line.startswith("reasoning:") or line.startswith("思考:"):
                    in_reasoning = True
                    in_params = False
                    continue

                if in_reasoning:
                    reasoning_lines.append(line)
                elif in_params and ":" in line:
                    param_lines.append(line)

            if not tool_line:
                for line in lines:
                    if any(line.strip().startswith(kw) for kw in ["click", "type", "scroll", "wait", "done", "fail", "screenshot", "extract"]):
                        tool_line = line.strip().split()[0].lower()
                        break

            if not tool_line:
                if "done" in ai_message.lower():
                    return AgentAction(tool="done", parameters={}, reasoning="任务完成")
                if "fail" in ai_message.lower() or "失败" in ai_message:
                    return AgentAction(tool="fail", parameters={}, reasoning="无法完成任务")
                return None

            params = {}
            for pl in param_lines:
                if ":" in pl:
                    key, val = pl.split(":", 1)
                    key = key.strip().lower().replace("-", "_")
                    val = val.strip().strip('"\'')
                    if val.isdigit():
                        val = int(val)
                    params[key] = val

            reasoning = " ".join(reasoning_lines) if reasoning_lines else tool_line

            return AgentAction(tool=tool_line, parameters=params, reasoning=reasoning)
        except Exception as e:
            logger.debug(f"解析AI动作失败: {e}")
            return None

    def _execute_action(self, action: AgentAction) -> Dict[str, Any]:
        """Execute a parsed action on the browser."""
        tool = action.tool
        params = action.parameters

        if tool == "click":
            selector = params.get("selector", params.get("css_selector", ""))
            by = params.get("by", "css")
            return self._click(selector, by)

        elif tool == "type":
            selector = params.get("selector", "")
            text = params.get("text", "")
            clear = params.get("clear", False)
            return self._type(selector, text, clear)

        elif tool == "scroll":
            distance = params.get("distance", 300)
            return self._scroll(distance)

        elif tool == "wait":
            selector = params.get("selector")
            seconds = params.get("seconds", 2)
            return self._wait(selector, seconds)

        elif tool == "screenshot":
            name = params.get("name", f"screenshot_{int(time.time())}.png")
            return self._screenshot(name)

        elif tool == "extract":
            selector = params.get("selector")
            return self._extract(selector)

        elif tool == "switch_frame":
            selector = params.get("selector", params.get("index", 0))
            return self._switch_frame(selector)

        elif tool == "switch_window":
            index = params.get("index", 1)
            return self._switch_window(index)

        elif tool == "press_key":
            key = params.get("key", "Enter")
            return self._press_key(key)

        elif tool == "done":
            return {"ok": True, "data": "任务完成"}

        elif tool == "fail":
            return {"ok": False, "error": action.reasoning}

        return {"ok": False, "error": f"未知工具: {tool}"}

    def _click(self, selector: str, by: str = "css") -> Dict[str, Any]:
        """Human-like click."""
        from selenium.webdriver.common.by import By

        by_map = {"css": By.CSS_SELECTOR, "xpath": By.XPATH, "id": By.ID}
        by_enum = by_map.get(by.lower(), By.CSS_SELECTOR)

        try:
            element = self.browser.wait_for_clickable(by_enum, selector, timeout=5)
            if not element:
                return {"ok": False, "error": f"元素不可点击: {selector}"}
            self.browser.human_click(element)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _type(self, selector: str, text: str, clear: bool = False) -> Dict[str, Any]:
        """Human-like typing."""
        from selenium.webdriver.common.by import By

        try:
            element = self.browser.wait_for_element(By.CSS_SELECTOR, selector, timeout=5)
            if not element:
                return {"ok": False, "error": f"元素不存在: {selector}"}
            if clear:
                try:
                    element.clear()
                except Exception:
                    pass
            self.browser.human_type(element, text)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _scroll(self, distance: int) -> Dict[str, Any]:
        """Human-like scroll."""
        self.browser.human_scroll(distance=distance)
        return {"ok": True}

    def _wait(self, selector: str = None, seconds: int = 2) -> Dict[str, Any]:
        """Wait for element or time."""
        import random
        actual_wait = seconds + random.uniform(0.3, 0.8)

        if selector:
            from selenium.webdriver.common.by import By
            try:
                self.browser.wait_for_element(By.CSS_SELECTOR, selector, timeout=actual_wait)
                return {"ok": True}
            except Exception:
                return {"ok": False, "error": f"等待元素超时: {selector}"}
        else:
            time.sleep(actual_wait)
            return {"ok": True}

    def _screenshot(self, name: str) -> Dict[str, Any]:
        """Take screenshot."""
        try:
            path = self.browser.driver.save_screenshot(name)
            return {"ok": True, "path": path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _extract(self, selector: str = None) -> Dict[str, Any]:
        """Extract content from page."""
        from selenium.webdriver.common.by import By

        try:
            if selector:
                elements = self.browser.driver.find_elements(By.CSS_SELECTOR, selector)
                texts = [el.text.strip() for el in elements if el.is_displayed()]
                return {"ok": True, "data": texts}
            else:
                return {"ok": True, "data": self.browser.driver.page_source[:2000]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _switch_frame(self, selector) -> Dict[str, Any]:
        """Switch to iframe."""
        try:
            if isinstance(selector, int):
                self.browser.driver.switch_to.frame(selector)
            else:
                self.browser.driver.switch_to.frame(selector)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _switch_window(self, index: int) -> Dict[str, Any]:
        """Switch to window by index."""
        try:
            windows = self.browser.driver.window_handles
            if 0 <= index < len(windows):
                self.browser.driver.switch_to.window(windows[index])
                return {"ok": True, "windows": len(windows)}
            return {"ok": False, "error": f"窗口索引 {index} 不存在"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _press_key(self, key: str) -> Dict[str, Any]:
        """Press keyboard key."""
        from selenium.webdriver.common.keys import Keys

        key_map = {
            "enter": Keys.ENTER,
            "escape": Keys.ESCAPE,
            "escape": Keys.ESCAPE,
            "arrowdown": Keys.ARROW_DOWN,
            "arrowup": Keys.ARROW_UP,
            "arrowleft": Keys.ARROW_LEFT,
            "arrowright": Keys.ARROW_RIGHT,
            "tab": Keys.TAB,
            "space": Keys.SPACE,
        }

        key_enum = key_map.get(key.lower())
        if not key_enum:
            return {"ok": False, "error": f"未知按键: {key}"}

        try:
            from selenium.webdriver.common.action_chains import ActionChains
            ActionChains(self.browser.driver).send_keys(key_enum).perform()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _random_human_delay(self):
        """Add random human-like delay between actions."""
        import random
        delay = random.uniform(0.5, 2.0)
        time.sleep(delay)


def create_boss_agent(browser, ai_client) -> BossAgent:
    """Factory function to create a BOSS agent."""
    return BossAgent(browser, ai_client)
