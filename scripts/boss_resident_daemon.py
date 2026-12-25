import argparse
import importlib.util
import json
import os
import signal
import sys
import time
from typing import Dict, List, Set, Tuple
from urllib.parse import quote_plus

import yaml
from loguru import logger

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.browser import Browser
from src.database import Database
from src.job_applier import JobApplier
from src.job_filter import JobFilter


def _load_dedicated_module():
    module_path = os.path.join(PROJECT_ROOT, "scripts", "boss_dedicated_greet.py")
    spec = importlib.util.spec_from_file_location("boss_dedicated_greet", module_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"无法加载脚本模块: {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_dedicated = _load_dedicated_module()
KEYWORDS = _dedicated.KEYWORDS
CITIES = _dedicated.CITIES
RECOMMEND_URL = _dedicated.RECOMMEND_URL
ai_bonus = _dedicated.ai_bonus
already_contacted = _dedicated.already_contacted
contact_job = _dedicated.contact_job
make_filter_config = _dedicated.make_filter_config
normalize_job_id = _dedicated.normalize_job_id
normalize_title = _dedicated.normalize_title


SALARY_PARAM = "407"
RUNTIME_DIR = os.path.join(PROJECT_ROOT, "data", "runtime")
STATE_FILE = os.path.join(RUNTIME_DIR, "boss_resident_state.json")


class DaemonStopped(Exception):
    pass


def load_config(args: argparse.Namespace) -> dict:
    with open(os.path.join(PROJECT_ROOT, "config", "config.yaml"), "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    config.setdefault("search", {})["platform"] = "boss"
    config.setdefault("browser", {})["browser_type"] = "chrome"
    config["browser"]["use_existing_browser"] = True
    config["browser"]["remote_debugging_port"] = args.remote_debugging_port

    if args.use_user_chrome_profile:
        config["browser"]["attach_fallback_to_managed"] = False
        config["browser"]["user_data_dir"] = (
            args.chrome_user_data_dir
            or os.path.expanduser("~/Library/Application Support/Google/Chrome")
        )
        config["browser"]["profile_directory"] = args.chrome_profile_directory
    else:
        config["browser"]["attach_fallback_to_managed"] = True
        config["browser"]["user_data_dir"] = "data/boss_chrome_profile"
        config["browser"]["profile_directory"] = "Default"

    apply_cfg = config.setdefault("apply", {})
    apply_cfg["boss_use_common_greeting"] = True
    apply_cfg["boss_common_greeting_index"] = 0
    apply_cfg["boss_select_resume_before_greeting"] = False
    apply_cfg["auto_greet"] = True

    config.setdefault("filter", {}).setdefault("salary_range", {})["min"] = 50
    return config


def ensure_session(applier: JobApplier, browser: Browser) -> bool:
    if browser.is_session_alive():
        return True
    logger.warning("浏览器会话失效，尝试重建")
    if not browser.ensure_session():
        return False
    return applier.login()


def harvest_jobs_from_page(
    applier: JobApplier,
    browser: Browser,
    base_config: dict,
    city_name: str,
    keyword: str,
    source_label: str,
    max_scroll_rounds: int,
    seen_urls: Set[str],
) -> Tuple[List[Dict], bool, str]:
    collected: List[Dict] = []
    filter_config = make_filter_config(base_config, city_name, keyword)
    job_filter = JobFilter(filter_config)
    stagnant_rounds = 0

    for _ in range(max_scroll_rounds):
        if applier._detect_access_block():
            return collected, True, "BOSS风控限制访问"
        if applier._is_security_verification_page():
            return collected, True, "触发安全验证"

        try:
            page_source = browser.get_page_source()
        except Exception as e:
            logger.warning(f"读取页面源码失败，尝试重建会话后继续: {e}")
            if not ensure_session(applier, browser):
                return collected, True, "浏览器会话失效且重建失败"
            try:
                page_source = browser.get_page_source()
            except Exception as retry_error:
                logger.warning(f"重建会话后仍无法读取页面源码: {retry_error}")
                return collected, True, "浏览器会话失效且页面恢复失败"
        jobs = applier._parse_job_list(page_source)
        before = len(collected)

        for job in jobs:
            normalized_url = str(job.get("url") or "").split("?", 1)[0]
            if not normalized_url or normalized_url in seen_urls:
                continue
            is_valid, _reason = job_filter.is_valid_job(job)
            if not is_valid:
                continue
            job["job_id"] = normalize_job_id(job)
            if not job["job_id"]:
                continue
            job["score"] = round(job_filter.calculate_score(job) + ai_bonus(job), 2)
            job["_source"] = source_label
            seen_urls.add(normalized_url)
            collected.append(job)

        if len(collected) == before:
            stagnant_rounds += 1
        else:
            stagnant_rounds = 0

        if stagnant_rounds >= 4:
            break

        applier._scroll_page_smoothly("down", 2)
        time.sleep(1.2)

    return collected, False, ""


def collect_search_jobs(
    applier: JobApplier,
    browser: Browser,
    base_config: dict,
    max_scroll_rounds: int,
    seen_urls: Set[str],
) -> Tuple[List[Dict], bool, str]:
    collected: List[Dict] = []

    for city_name, city_code in CITIES:
        for keyword in KEYWORDS:
            url = (
                "https://www.zhipin.com/web/geek/jobs"
                f"?city={city_code}&query={quote_plus(keyword)}"
            )
            logger.info(f"抓取搜索页: {city_name} / {keyword}")
            browser.open_url(url)
            time.sleep(2)

            jobs, blocked, reason = harvest_jobs_from_page(
                applier=applier,
                browser=browser,
                base_config=base_config,
                city_name=city_name,
                keyword=keyword,
                source_label=f"search:{city_name}:{keyword}",
                max_scroll_rounds=max_scroll_rounds,
                seen_urls=seen_urls,
            )
            collected.extend(jobs)
            if blocked:
                return collected, True, reason

    return collected, False, ""


def collect_recommend_jobs(
    applier: JobApplier,
    browser: Browser,
    base_config: dict,
    max_scroll_rounds: int,
    seen_urls: Set[str],
) -> Tuple[List[Dict], bool, str]:
    logger.info("抓取推荐职位页")
    browser.open_url(RECOMMEND_URL)
    time.sleep(2)

    collected: List[Dict] = []
    jobs, blocked, reason = harvest_jobs_from_page(
        applier=applier,
        browser=browser,
        base_config=base_config,
        city_name="北京",
        keyword="AI产品经理",
        source_label="recommend",
        max_scroll_rounds=max_scroll_rounds,
        seen_urls=seen_urls,
    )
    collected.extend(jobs)
    return collected, blocked, reason


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BOSS 常驻自动打招呼脚本")
    parser.add_argument("--sleep-seconds", type=int, default=90, help="每轮之间休眠秒数")
    parser.add_argument("--max-contacts-per-round", type=int, default=50, help="每轮最多沟通多少个岗位")
    parser.add_argument("--max-search-scrolls", type=int, default=18, help="每个搜索页最多下拉轮数")
    parser.add_argument("--max-recommend-scrolls", type=int, default=12, help="推荐页最多下拉轮数")
    parser.add_argument("--login-retry-seconds", type=int, default=30, help="未登录时重试间隔秒数")
    parser.add_argument("--blocked-retry-seconds", type=int, default=600, help="风控或安全验证后的重试间隔秒数")
    parser.add_argument("--use-user-chrome-profile", action="store_true", help="直接复用用户本机 Chrome 主资料目录")
    parser.add_argument("--chrome-user-data-dir", default="", help="Chrome user-data-dir 路径")
    parser.add_argument("--chrome-profile-directory", default="Default", help="Chrome profile 名称，如 Default / Profile 1")
    parser.add_argument("--remote-debugging-port", type=int, default=9333, help="接管 Chrome 的远程调试端口")
    parser.add_argument(
        "--keep-open-on-login-failure",
        action="store_true",
        help="登录未完成时保留浏览器窗口",
    )
    return parser.parse_args()


def ensure_runtime_dir() -> None:
    os.makedirs(RUNTIME_DIR, exist_ok=True)


def write_state(payload: Dict) -> None:
    ensure_runtime_dir()
    content = dict(payload)
    content["updated_at"] = int(time.time())
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(content, f, ensure_ascii=False, indent=2)


def sleep_with_stop(stop_flag: Dict[str, bool], seconds: int) -> None:
    deadline = time.time() + max(1, seconds)
    while time.time() < deadline:
        if stop_flag["stop"]:
            raise DaemonStopped()
        time.sleep(min(1.0, max(0.0, deadline - time.time())))


def wait_for_security_clearance(
    applier: JobApplier,
    browser: Browser,
    stop_flag: Dict[str, bool],
    round_index: int,
    reason: str,
    poll_seconds: int = 10,
) -> None:
    logger.warning(f"检测到安全验证，暂停自动导航，等待人工处理: {reason}")
    write_state(
        {
            "status": "blocked",
            "round": round_index,
            "message": reason or "触发安全验证，等待人工处理",
        }
    )

    while True:
        if stop_flag["stop"]:
            raise DaemonStopped()
        try:
            applier._focus_boss_window()
            if browser.is_session_alive():
                if not applier._is_security_verification_page() and not applier._detect_access_block():
                    logger.info("安全验证已解除，继续常驻任务")
                    return
        except Exception as e:
            logger.debug(f"等待安全验证解除时检查失败: {e}")
        sleep_with_stop(stop_flag, poll_seconds)


def main() -> int:
    args = parse_args()
    config = load_config(args)
    browser = Browser(config)
    db = Database()
    applier = JobApplier(config, browser, db)
    keep_browser_open = False
    stop_flag = {"stop": False}

    def _handle_stop(_signum, _frame):
        stop_flag["stop"] = True
        logger.warning("收到停止信号，常驻脚本将在当前步骤结束后退出")

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    try:
        write_state({"status": "starting", "message": "初始化常驻代理"})
        while not applier.login():
            keep_browser_open = True
            write_state(
                {
                    "status": "waiting_login",
                    "message": "等待在专用 BOSS 浏览器窗口完成登录",
                }
            )
            logger.warning("请先在独立 BOSS 浏览器窗口内完成登录，稍后重试")
            sleep_with_stop(stop_flag, args.login_retry_seconds)

        round_index = 0
        while True:
            if stop_flag["stop"]:
                raise DaemonStopped()
            round_index += 1
            logger.info(f"开始常驻轮次: {round_index}")
            write_state(
                {
                    "status": "running",
                    "round": round_index,
                    "message": "开始新一轮搜索与沟通",
                }
            )

            if not ensure_session(applier, browser):
                write_state(
                    {
                        "status": "waiting_login",
                        "round": round_index,
                        "message": "浏览器会话失效，等待重新登录",
                    }
                )
                logger.warning("浏览器会话失效，等待恢复登录后继续")
                sleep_with_stop(stop_flag, args.login_retry_seconds)
                continue

            seen_urls: Set[str] = set()
            search_jobs, blocked, reason = collect_search_jobs(
                applier,
                browser,
                config,
                args.max_search_scrolls,
                seen_urls,
            )
            if blocked:
                wait_for_security_clearance(
                    applier,
                    browser,
                    stop_flag,
                    round_index,
                    reason or "搜索阶段触发风控或安全验证",
                )
                continue

            recommend_jobs, blocked, reason = collect_recommend_jobs(
                applier,
                browser,
                config,
                args.max_recommend_scrolls,
                seen_urls,
            )
            if blocked:
                wait_for_security_clearance(
                    applier,
                    browser,
                    stop_flag,
                    round_index,
                    reason or "推荐页阶段触发风控或安全验证",
                )
                continue

            jobs = search_jobs + recommend_jobs
            jobs.sort(
                key=lambda item: (
                    -float(item.get("score") or 0),
                    0 if "ai" in normalize_title(item.get("title", "")) else 1,
                )
            )

            contacted = 0
            for job in jobs:
                if stop_flag["stop"]:
                    raise DaemonStopped()
                if contacted >= args.max_contacts_per_round:
                    break
                if already_contacted(db, job):
                    continue
                status = contact_job(applier, db, job, {"contacted": 0, "skipped_existing": 0, "skipped_state": 0, "failed": 0, "blocked": False, "security_required": False, "block_reason": ""})
                if status in {"blocked", "security"}:
                    wait_for_security_clearance(
                        applier,
                        browser,
                        stop_flag,
                        round_index,
                        "投递阶段触发风控或安全验证",
                    )
                    break
                if status == "success":
                    contacted += 1
                    write_state(
                        {
                            "status": "running",
                            "round": round_index,
                            "message": "正在持续沟通岗位",
                            "contacted_this_round": contacted,
                        }
                    )
                sleep_with_stop(stop_flag, 2)

            logger.info(f"轮次 {round_index} 完成，新增沟通 {contacted} 个岗位")
            write_state(
                {
                    "status": "sleeping",
                    "round": round_index,
                    "message": f"本轮完成，新增沟通 {contacted} 个岗位",
                    "contacted_this_round": contacted,
                }
            )
            sleep_with_stop(stop_flag, max(10, args.sleep_seconds))
    except DaemonStopped:
        write_state({"status": "stopped", "message": "常驻脚本已停止"})
        logger.info("常驻脚本已停止")
        return 0
    finally:
        if not keep_browser_open:
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
