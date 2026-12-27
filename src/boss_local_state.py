"""Conservative, local-only decisions for BOSS chat and delivery states."""
import re
from pathlib import Path
from urllib.parse import urlsplit


class BossSecurityStop(RuntimeError):
    """A new task requires explicit user action. Never use an alternate search path."""


LOGIN_URL = "https://www.zhipin.com/web/user/"
HOME_URL = "https://www.zhipin.com/"
JOB_ID_PATTERN = r"[A-Za-z0-9_~-]+"
BLANK = "BS 页面未能正常显示，本轮已停止。请用「手动登录」检查页面，确认正常后再恢复任务。"
BLOCKED = "BS 已限制访问，请在 BS 确认账号状态，恢复正常后再试。"
VERIFY = "BS 要求安全验证，请在浏览器中手动完成验证。"
LOGIN = "未能确认 BS 登录状态，请在 BS 登录后再试。"
NO_BUTTON = "未找到沟通按钮"
AMBIGUOUS_BUTTON = "无法确定当前职位的沟通按钮"
WRONG_JOB = "无法确认 BS 职位与所选岗位一致"
MISSING_RESUME = "未找到指定的简历文件，请重新上传简历。"
LEGACY_GREETING = "您好，我对这个职位很感兴趣，欢迎查看我的附件简历。"
DEFAULT_GREETING = "您好，我对这个职位很感兴趣。"
UNCONFIRMED = "请在 BS 聊天中核实招呼语是否已发出，系统不会重复发送。"
LEGACY_UNCONFIRMED = (
    "请在 BS 聊天中核实简历是否已发送，系统不会重复发送。",
    "已进入聊天窗口，招呼语发送状态未确认；请人工检查后再继续",
    "已进入聊天窗口，配置简历文件上传状态未确认；请人工检查",
    "已进入聊天窗口，简历发送状态未确认；请人工检查",
    "Boss点击沟通后安全验证未通过",
)


def greeting_for(message, storage_dir=None):
    """Keep reviewed text fixed, including a locally selected BS common phrase."""
    value = (message or "").strip()
    if value and value not in (DEFAULT_GREETING, LEGACY_GREETING):
        return value
    if storage_dir:
        # A detail popup may not expose the native 常用语 menu. Use the same
        # account's selection in the review preview and in either composer.
        path = Path(storage_dir) / "boss_greeting.txt"
        try:
            if not path.is_symlink():
                selected = path.read_text(encoding="utf-8").strip()
                if 0 < len(selected) <= 500 and len(selected.splitlines()) == 1:
                    return selected
        except FileNotFoundError:
            pass
    return DEFAULT_GREETING


def blocked(text: str) -> bool:
    return any(marker in text for marker in (
        "您暂时无法继续访问", "已暂时被限制访问", "账户存在异常行为", "已暂时被禁止使用",
        "限制访问", "操作过于频繁", "访问过于频繁", "请求过于频繁",
        "/web/common/403", "/web/common/error.html?tip=",
    ))


def stop_kind(reason: str) -> str:
    if reason == BLANK:
        return "unavailable"
    if blocked(reason):
        return "blocked"
    if reason == LOGIN:
        return "login_required"
    if any(marker in reason for marker in ("安全验证", "行为验证", "验证码", "短信验证")):
        return "verification"
    return ""


def job_id_from_url(value: str) -> str:
    """Keep the complete BS identifier, including a trailing ~ on some listings."""
    try:
        path = urlsplit(value or "").path
    except ValueError:
        return ""
    match = re.fullmatch(rf"/job_detail/({JOB_ID_PATTERN})\.html", path)
    return match[1] if match else ""


def matches_job_url(current: str, job_id: str) -> bool:
    if not job_id or job_id_from_url(current) != job_id:
        return False
    url = urlsplit(current)
    return (url.scheme == "https"
            and url.netloc.lower() in ("www.zhipin.com", "zhipin.com", "m.zhipin.com"))


def classify_chat_button(text: str) -> str:
    label = "".join((text or "").split())
    if "继续沟通" in label:
        return "contacted"
    if label == "立即沟通":
        return "new"
    return "unavailable"


# On the desktop detail page, .btn-startchat-wrap and its inner link both
# display "立即沟通". Only the link is actionable. Ignore the sticky header,
# recommendations and inactive layouts when the main job header is present.
_DETAIL_ACTION = r"""
const visible = el => {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && !el.closest('[aria-hidden="true"]') &&
        el.checkVisibility?.({checkOpacity:true, checkVisibilityCSS:true}) !== false &&
        getComputedStyle(el).visibility === 'visible';
};
const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
const headers = all(document, '.job-primary.detail-box, .job-detail-header');
const scopes = headers.length ? headers : [document];
const known = 'a.btn-startchat, button.btn-startchat, .op-btn.op-btn-chat, .start-chat-btn, ' +
    'a[ka="job-detail-start-chat"], button[ka="job-detail-start-chat"], [role="button"].btn-startchat';
const controls = new Set();
for (const scope of scopes) {
    for (const area of all(scope, '.job-op, .job-status, .job-state')) {
        if (/职位已关闭|职位已下线|已停止招聘|停止招聘|已停招|暂停招聘/.test(area.innerText))
            return {state:'unavailable'};
    }
    for (const el of all(scope, known + ', .job-op a, .job-op button, .job-op [role="button"]')) {
        if (el.closest('aside, .job-recommend, .recommend-list, .job-card-wrapper, .job-card-box, .similar-job, .job-list, [role="dialog"]'))
            continue;
        const label = el.innerText.replace(/\s/g, '');
        if (!el.matches(known) && !['立即沟通', '继续沟通'].includes(label)) continue;
        controls.add(el);
    }
}
const targets = [...controls].filter(el => ![...controls].some(inner => inner !== el && el.contains(inner)));
if (!targets.length) return {state:'missing'};
if (targets.length !== 1) return {state:'ambiguous'};
const el = targets[0];
const disabled = el.closest(':disabled, [aria-disabled="true"], .disabled, .btn-disabled, [inert]')
    || getComputedStyle(el).pointerEvents === 'none';
return {state:disabled ? 'unavailable' : 'button', label:el.innerText, element:el};
"""


def read_chat_button(browser):
    """Read the visible detail action without clicking or opening a conversation."""
    item = browser.execute_script(_DETAIL_ACTION)
    if not item:
        return "missing", None
    state = item["state"]
    if state == "button":
        state = classify_chat_button(item["label"])
    return state, item.get("element")
