import argparse
import json
import os
import re
import sys
import time
from typing import Dict, List, Tuple
from urllib.parse import quote_plus

import yaml
from loguru import logger
from selenium.webdriver.common.by import By

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.boss_local_state import (
    AMBIGUOUS_BUTTON, JOB_ID_PATTERN, NO_BUTTON, BossSecurityStop, job_id_from_url, matches_job_url, stop_kind,
)
from src.browser import Browser
from src.database import Database
from src.job_applier import JobApplier
from src.job_filter import JobFilter


KEYWORDS = ["AI产品经理", "产品总监", "产品VP", "产品负责人"]
CITIES: List[Tuple[str, str]] = [("北京", "101010000"), ("上海", "101020000")]
RECOMMEND_URL = "https://www.zhipin.com/web/geek/job-recommend?ka=header-job-recommend"
MAX_CONTACTS = int(os.environ.get("BOSS_MAX_CONTACTS", "80"))


def unsupported_mode(config: dict) -> str:
    """These two unattended scripts cannot provide an interactive review."""
    apply = config.get("apply", {})
    if apply.get("dry_run"):
        return "已开启模拟投递，专用沟通脚本不会发送消息。请在工作台演练。"
    if apply.get("require_confirmation") or config.get("search", {}).get("boss_review_first") is True:
        return "已开启逐项确认，专用沟通脚本已停止。请在工作台确认岗位。"
    return ""


def load_config() -> dict:
    with open("config/config.yaml", "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    config.setdefault("search", {})["platform"] = "boss"
    config.setdefault("browser", {})["browser_type"] = "chrome"
    config["browser"]["use_existing_browser"] = True
    config["browser"]["attach_fallback_to_managed"] = False
    config["browser"]["remote_debugging_port"] = 9333
    config["browser"]["user_data_dir"] = "data/chrome_live_profile"
    config.setdefault("filter", {}).setdefault("salary_range", {})["min"] = 50
    return config


def normalize_job_id(job: Dict) -> str:
    job_id = str(job.get("job_id") or "").strip()
    if job_id:
        return job_id
    return job_id_from_url(job.get("url"))


def normalize_title(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def ai_bonus(job: Dict) -> int:
    combined = normalize_title(
        f"{job.get('title', '')} {job.get('company', '')} {job.get('description', '')}"
    )
    tokens = ["ai", "agent", "aigc", "大模型", "智能", "模型", "算法"]
    return 15 if any(token in combined for token in tokens) else 0


def make_filter_config(base_config: dict, city_name: str, keyword: str) -> dict:
    config = json.loads(json.dumps(base_config))
    config.setdefault("search", {})["city_name"] = city_name
    config["search"]["keywords"] = keyword
    config.setdefault("filter", {}).setdefault("salary_range", {})["min"] = 50
    return config


def collect_search_jobs(
    applier: JobApplier,
    browser: Browser,
    base_config: dict,
    summary: Dict,
) -> List[Dict]:
    collected: List[Dict] = []
    seen_urls = set()

    for city_name, city_code in CITIES:
        for keyword in KEYWORDS:
            url = (
                "https://www.zhipin.com/web/geek/jobs"
                f"?city={city_code}&query={quote_plus(keyword)}"
            )
            logger.info(f"抓取搜索页: {city_name} / {keyword}")
            try:
                applier.ensure_boss_access()
                browser.open_url(url)
                time.sleep(2)
                applier.ensure_boss_access()
                current_url = browser.get_current_url() or ""
                if "/web/geek/jobs" not in current_url:
                    logger.warning(f"搜索页发生跳转，跳过: {current_url}")
                    summary["search_redirects"] += 1
                    continue
                applier._scroll_page_smoothly("down", 2)
                time.sleep(1)
                applier.ensure_boss_access()
                applier._scroll_page_smoothly("up", 1)
                page_source = browser.get_page_source()
                applier.ensure_boss_access(page_source)
                jobs = applier._parse_job_list(page_source)
            except BossSecurityStop:
                raise
            except Exception as exc:
                logger.warning(f"搜索阶段异常，保留已抓取结果并结束搜索: {exc}")
                summary["search_errors"] += 1
                return collected

            job_filter = JobFilter(make_filter_config(base_config, city_name, keyword))
            for job in jobs:
                normalized_url = str(job.get("url") or "").split("?", 1)[0]
                if not normalized_url or normalized_url in seen_urls:
                    continue
                is_valid, reason = job_filter.is_valid_job(job)
                if not is_valid:
                    logger.debug(f"跳过职位 {job.get('title')}: {reason}")
                    continue
                job["job_id"] = normalize_job_id(job)
                if not job["job_id"]:
                    continue
                job["score"] = round(job_filter.calculate_score(job) + ai_bonus(job), 2)
                job["_source"] = f"search:{city_name}:{keyword}"
                seen_urls.add(normalized_url)
                collected.append(job)
            summary["searched_urls"] += 1
            logger.info(f"当前累计候选数: {len(collected)}")

    return collected


def collect_recommended_jobs(
    applier: JobApplier,
    browser: Browser,
    base_config: dict,
    summary: Dict,
    seen_urls: set,
) -> List[Dict]:
    logger.info("抓取推荐职位页")
    applier.ensure_boss_access()
    browser.open_url(RECOMMEND_URL)
    time.sleep(2)
    applier.ensure_boss_access()
    applier._scroll_page_smoothly("down", 3)
    time.sleep(1)
    page_source = browser.get_page_source()
    applier.ensure_boss_access(page_source)
    jobs = applier._parse_job_list(page_source)

    collected: List[Dict] = []
    for city_name, _city_code in CITIES:
        for keyword in KEYWORDS:
            job_filter = JobFilter(make_filter_config(base_config, city_name, keyword))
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
                job["score"] = max(
                    float(job.get("score") or 0),
                    round(job_filter.calculate_score(job) + ai_bonus(job), 2),
                )
                job["_source"] = f"recommend:{city_name}:{keyword}"
                seen_urls.add(normalized_url)
                collected.append(job)

    summary["recommend_processed"] = True
    return collected


def already_contacted(db: Database, job: Dict) -> bool:
    job_id = normalize_job_id(job)
    company = str(job.get("company") or "").strip()
    title = str(job.get("title") or "").strip()
    url = str(job.get("url") or "").strip()
    if db.is_applied(job_id):
        return True
    if company and title and db.is_applied_by_company_title(company, title):
        return True
    if db.has_successful_apply_record(url, company, title, job_id):
        return True
    if db.has_contacted_apply_record(url, company, title, job_id):
        return True
    return False


def job_matches_filters(base_config: dict, job: Dict, city_name: str = "", keyword: str = "") -> bool:
    if city_name and keyword:
        job_filter = JobFilter(make_filter_config(base_config, city_name, keyword))
        is_valid, _reason = job_filter.is_valid_job(job)
        if is_valid:
            job["score"] = round(job_filter.calculate_score(job) + ai_bonus(job), 2)
        return is_valid

    best_score = 0.0
    for candidate_city, _city_code in CITIES:
        for candidate_keyword in KEYWORDS:
            job_filter = JobFilter(
                make_filter_config(base_config, candidate_city, candidate_keyword)
            )
            is_valid, _reason = job_filter.is_valid_job(job)
            if not is_valid:
                continue
            best_score = max(
                best_score,
                round(job_filter.calculate_score(job) + ai_bonus(job), 2),
            )
    if best_score:
        job["score"] = best_score
        return True
    return False


def click_visible_job_card(applier: JobApplier, job: Dict) -> bool:
    job_id = normalize_job_id(job)
    if not re.fullmatch(JOB_ID_PATTERN, job_id):
        return False
    links = applier.browser.find_elements_safe(By.CSS_SELECTOR, f'a[href*="/job_detail/{job_id}.html"]')
    targets = [
        link for link in links
        if link.is_displayed() and matches_job_url(link.get_attribute("href"), job_id)
    ]
    if len(targets) != 1 or applier._check_stopped():
        return False
    applier.ensure_boss_access()
    link = targets[0]
    applier.browser.execute_script("arguments[0].target = '_self';", link)
    link.click()
    time.sleep(2.5)
    return True


class ContactUnconfirmed(RuntimeError):
    """A contact attempt was interrupted and may already have reached the recruiter."""


def contact_job(
    applier: JobApplier,
    db: Database,
    job: Dict,
    summary: Dict,
) -> str:
    job_id = normalize_job_id(job)
    job["job_id"] = job_id

    def failed(message: str) -> str:
        db.log_action(job_id, "apply", "failed", message)
        summary["failed"] += 1
        return "failed"

    if (applier.dry_run or applier.require_confirmation or applier.search_config.get("boss_review_first") is True
            or applier._check_stopped()):
        summary["skipped_state"] += 1
        return "skipped"
    applier.ensure_boss_access()
    if already_contacted(db, job):
        summary["skipped_existing"] += 1
        return "skipped"
    if not job_id or not db.save_job(job):
        return failed("无法保存岗位，已取消本次沟通")
    clicked = click_visible_job_card(applier, job)
    applier.ensure_boss_access()
    if not clicked:
        return failed("当前列表页未找到可点击岗位卡片")

    def wrong_job() -> bool:
        if matches_job_url(applier.browser.get_current_url(), job_id):
            return False
        summary["skipped_state"] += 1
        db.log_action(job_id, "apply", "skipped", "无法确认当前职位，已跳过沟通")
        return True

    if wrong_job():
        return "skipped"
    state, chat_btn = applier.wait_for_boss_button(job_id)
    if wrong_job():
        return "skipped"
    if state == "missing":
        return failed(NO_BUTTON)
    if state == "ambiguous":
        return failed(AMBIGUOUS_BUTTON)
    if state != "new":
        if state == "contacted":
            db.update_status(job_id, "chatting")
            summary["skipped_existing"] += 1
            reason = "已与招聘方沟通，跳过重复联系"
        else:
            summary["skipped_state"] += 1
            reason = "当前职位不可沟通"
        db.log_action(job_id, "apply", "skipped", reason)
        return "skipped"

    # Opening a chat can already contact the recruiter. Persist the no-retry
    # marker before clicking, including when the browser loses the response.
    applier.ensure_boss_access()
    if wrong_job():
        return "skipped"
    if (not applier.remember_boss_detail(job) or not applier.boss_button_still_ready(job_id, chat_btn)
            or not db.reserve_boss_contact(job)):
        summary["skipped_state"] += 1
        return "skipped"
    summary["unconfirmed"] = summary.get("unconfirmed", 0) + 1
    confirmed = False
    reason = "开聊或招呼语发送结果待核实，请查看 BOSS 聊天记录"
    try:
        # Use the verified element once. A second lookup may target another job.
        chat_btn.click()
        applier.ensure_boss_access()
        matched = applier.wait_for_boss_chat(job)
        applier.ensure_boss_access()
        confirmed = (matched and not applier._check_stopped()
                     and applier._send_greeting(job, applier._resolve_greeting(job, allow_ai=False)))
        applier.ensure_boss_access()
    except BossSecurityStop as exc:
        confirmed = False
        reason = f"{exc} {reason}"
        raise
    except Exception as exc:
        confirmed = False
        try:
            applier.ensure_boss_access()
        except BossSecurityStop:
            raise
        except Exception:
            pass
        raise ContactUnconfirmed(reason) from exc
    finally:
        if not confirmed:
            db.log_action(job_id, "apply", "unconfirmed", reason)

    if not confirmed:
        raise ContactUnconfirmed(reason)
    db.update_status(job_id, "applied")
    db.log_action(job_id, "apply", "success", "已确认招呼语发出")
    summary["unconfirmed"] -= 1
    summary["contacted"] = summary.get("contacted", 0) + 1
    return "success"


def restore_page_position(applier: JobApplier, page_url: str, round_index: int):
    applier.ensure_boss_access()
    applier.browser.open_url(page_url)
    time.sleep(1.5)
    applier.ensure_boss_access()
    if round_index <= 0:
        return
    applier.browser.execute_script(
        """
        const y = Math.min(document.body.scrollHeight, arguments[0] * 520);
        window.scrollTo(0, y);
        const scrollables = Array.from(document.querySelectorAll('div, ul, main, section'))
          .filter((node) => node.scrollHeight > node.clientHeight + 80);
        for (const node of scrollables.slice(0, 6)) {
          try { node.scrollTop = Math.min(node.scrollHeight, arguments[0] * 520); } catch (_) {}
        }
        """,
        round_index,
    )
    time.sleep(1)


def scroll_job_list(applier: JobApplier, round_index: int):
    applier.browser.execute_script(
        """
        const amount = 520 + Math.floor(Math.random() * 180);
        window.scrollBy(0, amount);
        const scrollables = Array.from(document.querySelectorAll('div, ul, main, section'))
          .filter((node) => {
            const style = window.getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden') return false;
            const rect = node.getBoundingClientRect();
            return rect.width > 160 && rect.height > 160 && node.scrollHeight > node.clientHeight + 80;
          })
          .sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
        for (const node of scrollables.slice(0, 4)) {
          try { node.scrollTop = Math.min(node.scrollHeight, node.scrollTop + amount); } catch (_) {}
        }
        return { round: arguments[0], scrollableCount: scrollables.length };
        """,
        round_index,
    )
    time.sleep(1.5)


def process_current_job_page(
    applier: JobApplier,
    db: Database,
    base_config: dict,
    summary: Dict,
    page_url: str,
    label: str,
    city_name: str = "",
    keyword: str = "",
    max_scroll_rounds: int = 10,
) -> None:
    seen_on_page = set()
    idle_rounds = 0
    restore_page_position(applier, page_url, 0)

    for round_index in range(max_scroll_rounds):
        if (summary["contacted"] + summary["unconfirmed"]) >= MAX_CONTACTS:
            return

        current_url = applier.browser.get_current_url() or ""
        if "zhipin.com" not in current_url:
            restore_page_position(applier, page_url, round_index)

        page_source = applier.browser.get_page_source()
        applier.ensure_boss_access(page_source)

        jobs = applier._parse_job_list(page_source)
        candidates = []
        for job in jobs:
            job["job_id"] = normalize_job_id(job)
            if not job["job_id"] or job["job_id"] in seen_on_page:
                continue
            if not job_matches_filters(base_config, job, city_name, keyword):
                continue
            candidates.append(job)

        candidates.sort(key=lambda item: -float(item.get("score") or 0))
        if not candidates:
            idle_rounds += 1
        else:
            idle_rounds = 0

        for job in candidates:
            seen_on_page.add(job["job_id"])
            contact_job(applier, db, job, summary)
            if (summary["contacted"] + summary["unconfirmed"]) >= MAX_CONTACTS:
                return
            restore_page_position(applier, page_url, round_index)
            time.sleep(1)

        summary["searched_urls"] += 1 if round_index == 0 else 0
        if idle_rounds >= 3:
            logger.info(f"{label}: 连续多轮未发现新匹配，结束本页")
            return
        applier.ensure_boss_access()
        scroll_job_list(applier, round_index)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run dedicated BOSS greeting automation.")
    parser.add_argument(
        "--keep-open-on-login-failure",
        action="store_true",
        help="Keep the dedicated browser window open if login is not completed.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_config()
    mode = unsupported_mode(config)
    if mode:
        print(json.dumps({"success": False, "message": mode}, ensure_ascii=False))
        return 2
    browser = Browser(config)
    db = Database()
    applier = JobApplier(config, browser, db)
    keep_browser_open = False
    summary = {
        "searched_urls": 0,
        "search_redirects": 0,
        "search_errors": 0,
        "recommend_processed": False,
        "candidates": 0,
        "contacted": 0,
        "unconfirmed": 0,
        "skipped_existing": 0,
        "skipped_state": 0,
        "failed": 0,
        "blocked": False,
        "security_required": False,
        "block_reason": "",
    }

    try:
        if not applier.login():
            keep_browser_open = args.keep_open_on_login_failure
            print(
                json.dumps(
                    {
                        "success": False,
                        "message": "专用浏览器未完成登录，请先在独立窗口中登录 BOSS",
                    },
                    ensure_ascii=False,
                )
            )
            return 2

        for city_name, city_code in CITIES:
            for keyword in KEYWORDS:
                if (summary["contacted"] + summary["unconfirmed"]) >= MAX_CONTACTS:
                    break
                search_url = (
                    "https://www.zhipin.com/web/geek/jobs"
                    f"?city={city_code}&query={quote_plus(keyword)}"
                )
                logger.info(f"处理搜索页: {city_name} / {keyword}")
                process_current_job_page(
                    applier,
                    db,
                    config,
                    summary,
                    search_url,
                    f"搜索页 {city_name}/{keyword}",
                    city_name=city_name,
                    keyword=keyword,
                    max_scroll_rounds=12,
                )

        if (summary["contacted"] + summary["unconfirmed"]) < MAX_CONTACTS:
            logger.info("处理推荐职位页")
            summary["recommend_processed"] = True
            process_current_job_page(
                applier,
                db,
                config,
                summary,
                RECOMMEND_URL,
                "推荐职位页",
                max_scroll_rounds=16,
            )

        summary["success"] = not (summary["unconfirmed"] or summary["failed"])
        if summary["unconfirmed"]:
            summary["message"] = "招呼语发送结果待核实，请查看 BOSS 聊天记录。"
    except (BossSecurityStop, ContactUnconfirmed) as exc:
        keep_browser_open = True
        summary["success"] = False
        summary["message"] = str(exc)
        if isinstance(exc, BossSecurityStop):
            kind = stop_kind(str(exc))
            summary["blocked"] = kind == "blocked"
            summary["security_required"] = kind == "verification"
            summary["block_reason"] = str(exc)
    finally:
        if not keep_browser_open:
            try:
                browser.close()
            except Exception:
                pass
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
