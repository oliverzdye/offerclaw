"""Conservative, local-only decisions for BOSS chat and delivery states."""
import re
from urllib.parse import urlsplit


class BossSecurityStop(RuntimeError):
    """A new task requires explicit user action. Never use an alternate search path."""


BLOCKED = "BS 已限制访问，请在 BS 确认账号状态，恢复正常后再试。"
VERIFY = "BS 要求安全验证，请在浏览器中手动完成验证。"
LOGIN = "未能确认 BS 登录状态，请在 BS 登录后再试。"
NO_BUTTON = "未找到沟通按钮"
MISSING_RESUME = "未找到指定的简历文件，请重新上传简历。"
UNCONFIRMED = "请在 BS 聊天中核实简历是否已发送，系统不会重复发送。"
LEGACY_UNCONFIRMED = (
    "已进入聊天窗口，招呼语发送状态未确认；请人工检查后再继续",
    "已进入聊天窗口，配置简历文件上传状态未确认；请人工检查",
    "已进入聊天窗口，简历发送状态未确认；请人工检查",
    "Boss点击沟通后安全验证未通过",
)


def blocked(text: str) -> bool:
    return any(marker in text for marker in (
        "您暂时无法继续访问", "已暂时被限制访问", "账户存在异常行为", "已暂时被禁止使用",
        "限制访问", "操作过于频繁", "访问过于频繁", "请求过于频繁",
        "/web/common/403", "/web/common/error.html?tip=",
    ))


def stop_kind(reason: str) -> str:
    if blocked(reason):
        return "blocked"
    if reason == LOGIN:
        return "login_required"
    if any(marker in reason for marker in ("安全验证", "行为验证", "验证码", "短信验证")):
        return "verification"
    return ""


def matches_job_url(current: str, job_id: str) -> bool:
    url = urlsplit(current)
    return bool(job_id and url.scheme == "https" and not url.username and not url.password
                and url.hostname in ("www.zhipin.com", "zhipin.com", "m.zhipin.com")
                and url.path == f"/job_detail/{job_id}.html")


def classify_chat_button(text: str) -> str:
    label = "".join((text or "").split())
    if "继续沟通" in label:
        return "contacted"
    if label == "立即沟通":
        return "new"
    return "unavailable"


def resume_delivery_confirmed(chat_text: str, toast_text: str) -> bool:
    # A question, a quoted phrase or a negative sentence is not a receipt.
    receipt = re.compile(
        r"(?:你|您)?(?:已(?:向对方|给对方)?发送(?:了)?(?:一份)?(?:在线|附件)?简历"
        r"|(?:在线|附件)?简历(?:已发送|已投递|发送成功|投递成功)|发送(?:附件)?简历成功)[！。!]*"
    )
    return any(receipt.fullmatch(line.strip()) for text in (chat_text, toast_text)
               for line in (text or "").splitlines())
