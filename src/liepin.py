from urllib.parse import urlencode


class LiepinSearchUnavailable(RuntimeError):
    """The page did not provide a usable list or an explicit empty result."""


CITY_CODES = {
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


def liepin_search_url(keyword: str, city: str, page: int = 1) -> str:
    query = {"key": keyword, "currentPage": max(0, page - 1)}
    if city in CITY_CODES:
        query["city"] = query["dq"] = CITY_CODES[city]
    return "https://www.liepin.com/zhaopin/?" + urlencode(query)


def public_search_config(config: dict, *, profile_dir: str = "") -> dict:
    """Use a visible, dedicated search profile isolated from the delivery profile."""
    browser = dict(config.get("browser", {}))
    browser.update(
        browser_type="chrome", headless=False, use_existing_browser=False,
        user_data_dir=profile_dir, window_size=[1440, 900],
    )
    browser["profile_directory"] = "Default" if profile_dir else ""
    return {**config, "browser": browser}


class LiepinDeliveryPaused(RuntimeError):
    """Stop before interacting with a job when the page cannot be verified."""

    PAGE = "LP 职位页未能加载，请查看职位原文后再恢复任务。"
    LOGIN = "未能确认 LP 登录状态，请重新登录后再恢复任务。"
    VERIFY = "请先在 LP 完成安全验证，再恢复任务。"


def delivery_config(config: dict, *, visible: bool = True) -> dict:
    """Keep the account's own Chrome profile in a visible window for login and delivery."""
    browser = dict(config.get("browser", {}))
    browser.update(
        browser_type="chrome", headless=not visible, use_existing_browser=False,
        window_size=[1440, 900],
    )
    return {**config, "browser": browser}


# Keep the historical value so previously interrupted conversations are identifiable.
CHAT_NOT_READY = "猎聘聊天窗口未打开，请在职位原文中检查沟通入口"
CHAT_MISMATCH = "未能核对猎聘会话对应的职位"
RESUME_UNCONFIRMED = "未能确认简历投递结果，请先在猎聘查看投递记录"

ACTION_UNCONFIRMED = "未能确认猎聘操作结果，请先在猎聘查看投递记录"

# Only these product messages may be returned to the workbench.
DELIVERY_HINTS = {
    CHAT_NOT_READY: "未能识别 LP 聊天窗口，程序未发送简历。LP 可能已自动打招呼，请先查看聊天记录。",
    CHAT_MISMATCH: "未能确认聊天窗口对应这个职位，已停止发送。请在 LP 核对职位和联系人。",
    RESUME_UNCONFIRMED: "未能确认简历是否送达。请先在 LP 查看投递记录，避免重复投递。",
    ACTION_UNCONFIRMED: "LP 操作中断。请先核对聊天和投递记录，避免重复发送。",
    "未能确认猎聘招呼语已发送，请查看聊天记录": "未能确认招呼语是否发出。请先在 LP 查看聊天记录。",
}
