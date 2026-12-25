"""Conservative, local-only decisions for BOSS chat and delivery states."""


def classify_chat_button(text: str) -> str:
    label = (text or "").strip()
    if "继续沟通" in label:
        return "contacted"
    if "立即沟通" in label:
        return "new"
    return "unavailable"


def resume_delivery_confirmed(chat_text: str, toast_text: str) -> bool:
    chat_markers = ("已发送简历", "简历已发送", "简历已投递", "附件简历已发送")
    toast_markers = ("简历发送成功", "简历投递成功", "简历已发送", "发送简历成功")
    return any(marker in (chat_text or "") for marker in chat_markers) or any(
        marker in (toast_text or "") for marker in toast_markers
    )
