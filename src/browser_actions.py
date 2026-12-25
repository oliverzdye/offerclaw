import os
import time
from typing import Any, Dict, List, Optional

from loguru import logger
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from .browser import Browser


class BrowserActionExecutor:
    """OpenClaw-style browser action executor for reusable automation flows."""

    def __init__(self, browser: Browser, stop_checker: callable = None):
        self.browser = browser
        self.stop_checker = stop_checker

    def _normalize_by(self, by: str) -> By:
        mapping = {
            "css": By.CSS_SELECTOR,
            "css_selector": By.CSS_SELECTOR,
            "xpath": By.XPATH,
            "id": By.ID,
            "name": By.NAME,
            "class": By.CLASS_NAME,
            "tag": By.TAG_NAME,
            "link_text": By.LINK_TEXT,
            "partial_link_text": By.PARTIAL_LINK_TEXT,
        }
        return mapping.get((by or "css").lower(), By.CSS_SELECTOR)

    def run(self, action: Dict[str, Any]) -> Dict[str, Any]:
        action_name = (action.get("action") or "").strip().lower()
        started_at = time.time()

        if not action_name:
            return {"ok": False, "error": "missing action"}

        try:
            if self.stop_checker:
                self.stop_checker(f"执行浏览器动作: {action_name}")

            if action_name == "navigate":
                url = action.get("url")
                if not url:
                    return {"ok": False, "error": "missing url"}
                self.browser.open_url(url)
                return {
                    "ok": True,
                    "action": action_name,
                    "url": self.browser.get_current_url(),
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "wait":
                selector = action.get("selector")
                if not selector:
                    return {"ok": False, "error": "missing selector"}
                by = self._normalize_by(action.get("by", "css"))
                timeout = int(action.get("timeout", 10))
                state = (action.get("state") or "presence").lower()

                if state == "clickable":
                    element = self.browser.wait_for_clickable(by, selector, timeout=timeout)
                else:
                    element = self.browser.wait_for_element(by, selector, timeout=timeout)

                return {
                    "ok": element is not None,
                    "action": action_name,
                    "selector": selector,
                    "state": state,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "click":
                selector = action.get("selector")
                if not selector:
                    return {"ok": False, "error": "missing selector"}
                by = self._normalize_by(action.get("by", "css"))
                timeout = int(action.get("timeout", 8))
                element = self.browser.wait_for_clickable(by, selector, timeout=timeout)
                if not element:
                    return {"ok": False, "error": f"element not clickable: {selector}"}
                self.browser.human_click(element)
                return {
                    "ok": True,
                    "action": action_name,
                    "selector": selector,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "type":
                selector = action.get("selector")
                text = str(action.get("text", ""))
                if not selector:
                    return {"ok": False, "error": "missing selector"}
                by = self._normalize_by(action.get("by", "css"))
                timeout = int(action.get("timeout", 8))
                clear = bool(action.get("clear", False))
                submit = bool(action.get("submit", False))

                element = self.browser.wait_for_element(by, selector, timeout=timeout)
                if not element:
                    return {"ok": False, "error": f"element not found: {selector}"}

                if clear:
                    try:
                        element.clear()
                    except Exception:
                        pass

                self.browser.human_type(element, text, interrupt_checker=self.stop_checker)
                if submit:
                    if self.stop_checker:
                        self.stop_checker("提交输入内容")
                    element.send_keys(Keys.ENTER)

                return {
                    "ok": True,
                    "action": action_name,
                    "selector": selector,
                    "chars": len(text),
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "scroll":
                distance = int(action.get("distance", 300))
                self.browser.human_scroll(distance=distance)
                return {
                    "ok": True,
                    "action": action_name,
                    "distance": distance,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "snapshot":
                filename = action.get("filename") or f"snapshot_{int(time.time())}.png"
                output_dir = action.get("output_dir") or getattr(self.browser, "storage_dir", "logs")
                path = filename if os.path.isabs(filename) else os.path.join(output_dir, filename)
                snapshot_dir = os.path.dirname(path)
                if snapshot_dir:
                    os.makedirs(snapshot_dir, exist_ok=True)
                self.browser.driver.save_screenshot(path)
                return {
                    "ok": True,
                    "action": action_name,
                    "path": path,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            if action_name == "extract_text":
                selector = action.get("selector")
                if not selector:
                    return {"ok": False, "error": "missing selector"}
                by = self._normalize_by(action.get("by", "css"))
                multiple = bool(action.get("multiple", False))

                if multiple:
                    elements = self.browser.find_elements_safe(by, selector)
                    values = [el.text.strip() for el in elements if el.text and el.text.strip()]
                    return {
                        "ok": True,
                        "action": action_name,
                        "values": values,
                        "count": len(values),
                        "elapsed_ms": int((time.time() - started_at) * 1000),
                    }

                element = self.browser.find_element_safe(by, selector)
                return {
                    "ok": element is not None,
                    "action": action_name,
                    "value": element.text.strip() if element else "",
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                }

            return {"ok": False, "error": f"unsupported action: {action_name}"}

        except Exception as exc:
            logger.warning(f"浏览器动作执行失败 ({action_name}): {exc}")
            return {
                "ok": False,
                "action": action_name,
                "error": str(exc),
                "elapsed_ms": int((time.time() - started_at) * 1000),
            }

    def run_many(self, actions: List[Dict[str, Any]], stop_on_error: bool = True) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for action in actions:
            if self.stop_checker:
                self.stop_checker("执行批量浏览器动作")
            result = self.run(action)
            results.append(result)
            if stop_on_error and not result.get("ok", False):
                break
        return results

    def run_checked(self, action: Dict[str, Any], required: bool = True) -> Dict[str, Any]:
        result = self.run(action)
        if required and not result.get("ok", False):
            raise RuntimeError(result.get("error") or f"action failed: {action.get('action')}")
        return result
