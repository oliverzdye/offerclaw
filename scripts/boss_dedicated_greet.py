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

from src.browser import Browser
from src.database import Database
from src.job_applier import JobApplier
from src.job_filter import JobFilter


KEYWORDS = ["AI产品经理", "产品总监", "产品VP", "产品负责人"]
CITIES: List[Tuple[str, str]] = [("北京", "101010000"), ("上海", "101020000")]
RECOMMEND_URL = "https://www.zhipin.com/web/geek/job-recommend?ka=header-job-recommend"
MAX_CONTACTS = int(os.environ.get("BOSS_MAX_CONTACTS", "80"))


def load_config() -> dict:
    with open("config/config.yaml", "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    config.setdefault("search", {})["platform"] = "boss"
    config.setdefault("browser", {})["browser_type"] = "chrome"
    config["browser"]["use_existing_browser"] = True
    config["browser"]["attach_fallback_to_managed"] = False
    config["browser"]["remote_debugging_port"] = 9333
    config["browser"]["user_data_dir"] = "data/chrome_live_profile"
    config.setdefault("apply", {})["boss_use_common_greeting"] = True
    config["apply"]["boss_common_greeting_index"] = 0
    config.setdefault("filter", {}).setdefault("salary_range", {})["min"] = 50
    return config


def normalize_job_id(job: Dict) -> str:
    job_id = str(job.get("job_id") or "").strip()
    if job_id:
        return job_id
    match = re.search(r"/job_detail/([A-Za-z0-9_-]+)\.html", str(job.get("url") or ""))
    return match.group(1) if match else ""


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
                browser.open_url(url)
                time.sleep(2)
                current_url = browser.get_current_url() or ""
                if "/web/geek/jobs" not in current_url:
                    logger.warning(f"搜索页发生跳转，跳过: {current_url}")
                    summary["search_redirects"] += 1
                    continue
                if applier._detect_access_block():
                    summary["blocked"] = True
                    summary["block_reason"] = "BOSS风控限制访问"
                    return collected
                if applier._is_security_verification_page():
                    summary["security_required"] = True
                    summary["block_reason"] = "搜索结果触发安全验证"
                    return collected

                applier._scroll_page_smoothly("down", 2)
                time.sleep(1)
                applier._scroll_page_smoothly("up", 1)
                page_source = browser.get_page_source()
                jobs = applier._parse_job_list(page_source)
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
    browser.open_url(RECOMMEND_URL)
    time.sleep(2)
    if applier._detect_access_block():
        summary["blocked"] = True
        summary["block_reason"] = "推荐页触发风控限制"
        return []
    if applier._is_security_verification_page():
        summary["security_required"] = True
        summary["block_reason"] = "推荐页触发安全验证"
        return []

    applier._scroll_page_smoothly("down", 3)
    time.sleep(1)
    page_source = browser.get_page_source()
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
    result = applier.browser.execute_script(
        """
        const jobId = arguments[0] || '';
        const title = (arguments[1] || '').replace(/\\s+/g, '').toLowerCase();
        const company = (arguments[2] || '').replace(/\\s+/g, '').toLowerCase();
        const visible = (node) => {
          if (!node) return false;
          const style = window.getComputedStyle(node);
          const rect = node.getBoundingClientRect();
          if (style.display === 'none' || style.visibility === 'hidden') return false;
          return rect.width > 0 && rect.height > 0;
        };
        const textOf = (node) => (node.innerText || node.textContent || '')
          .replace(/\\s+/g, '')
          .toLowerCase();
        const anchors = Array.from(
          document.querySelectorAll('a[href*="/job_detail/"]')
        ).filter(visible);

        let anchor = null;
        if (jobId) {
          anchor = anchors.find((node) => {
            const href = node.href || node.getAttribute('href') || '';
            return href.includes(jobId);
          });
        }
        if (!anchor && title) {
          anchor = anchors.find((node) => {
            const text = textOf(node);
            return text.includes(title) && (!company || text.includes(company));
          });
        }
        if (!anchor && title) {
          anchor = anchors.find((node) => textOf(node).includes(title));
        }
        if (!anchor) {
          return { ok: false, stage: 'job_card_not_found', anchorCount: anchors.length };
        }

        const card = anchor.closest(
          'li, .sub-li, .job-card-wrapper, .job-card-box, [class*="job-card"], [class*="job-list"]'
        ) || anchor;
        try { anchor.setAttribute('target', '_self'); } catch (_) {}
        try { card.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}

        const clickTarget = card || anchor;
        const rect = clickTarget.getBoundingClientRect();
        const x = Math.max(1, rect.left + Math.min(rect.width / 2, 120));
        const y = Math.max(1, rect.top + Math.min(rect.height / 2, 40));
        const pointTarget = document.elementFromPoint(x, y) || clickTarget;
        for (const type of ['mouseover', 'mousedown', 'mouseup', 'click']) {
          pointTarget.dispatchEvent(new MouseEvent(type, {
            bubbles: true,
            cancelable: true,
            view: window,
            clientX: x,
            clientY: y
          }));
        }
        return { ok: true, stage: 'clicked', href: anchor.href || anchor.getAttribute('href') || '' };
        """,
        job_id,
        str(job.get("title") or ""),
        str(job.get("company") or ""),
    )
    if not result or not result.get("ok"):
        logger.warning(f"列表卡片点击失败: {job.get('title')} - {result}")
        return False
    logger.info(f"已点击列表卡片: {job.get('title')} - {result.get('stage')}")
    time.sleep(2.5)
    try:
        applier.browser._switch_to_latest_window()
    except Exception:
        pass
    return True


def contact_job(
    applier: JobApplier,
    db: Database,
    job: Dict,
    summary: Dict,
    return_url: str = "",
) -> str:
    job_id = normalize_job_id(job)
    job["job_id"] = job_id
    db.save_job(job)

    if already_contacted(db, job):
        summary["skipped_existing"] += 1
        return "skipped"

    logger.info(f"开始沟通: {job.get('title')} - {job.get('company')}")
    if not click_visible_job_card(applier, job):
        db.log_action(job_id, "apply", "failed", "当前列表页未找到可点击岗位卡片")
        summary["failed"] += 1
        return "failed"

    page_source = applier.browser.get_page_source()
    block_reason = applier._detect_access_block(page_source)
    if block_reason:
        summary["blocked"] = True
        summary["block_reason"] = block_reason
        db.log_action(job_id, "apply", "failed", block_reason)
        return "blocked"

    if applier._is_security_verification_page(page_source):
        summary["security_required"] = True
        summary["block_reason"] = "职位详情页触发安全验证"
        db.log_action(job_id, "apply", "failed", summary["block_reason"])
        return "security"

    wait_result = applier.browser_actions.run(
        {
            "action": "wait",
            "by": "css",
            "selector": applier.BOSS_CHAT_BUTTON_SELECTOR,
            "state": "clickable",
            "timeout": 8,
        }
    )
    if not wait_result.get("ok", False):
        db.log_action(job_id, "apply", "failed", "未找到可点击的沟通按钮")
        summary["failed"] += 1
        return "failed"

    chat_btn = applier.browser.wait_for_clickable(
        by=By.CSS_SELECTOR,
        selector=applier.BOSS_CHAT_BUTTON_SELECTOR,
        timeout=6,
    )
    if not chat_btn:
        db.log_action(job_id, "apply", "failed", "沟通按钮元素丢失")
        summary["failed"] += 1
        return "failed"

    btn_text = (chat_btn.text or "").strip()
    if "立即沟通" not in btn_text and "继续沟通" not in btn_text:
        db.log_action(job_id, "apply", "skipped", f"职位按钮状态: {btn_text}")
        summary["skipped_state"] += 1
        return "skipped"

    click_result = applier.browser_actions.run(
        {
            "action": "click",
            "by": "css",
            "selector": applier.BOSS_CHAT_BUTTON_SELECTOR,
            "timeout": 8,
        }
    )
    if not click_result.get("ok", False):
        db.log_action(job_id, "apply", "failed", click_result.get("error", "点击沟通按钮失败"))
        summary["failed"] += 1
        return "failed"

    time.sleep(3)
    try:
        source_after = applier.browser.get_page_source()
    except Exception:
        source_after = ""
    if applier._is_security_verification_page(source_after):
        summary["security_required"] = True
        summary["block_reason"] = "点击沟通后触发安全验证"
        db.log_action(job_id, "apply", "failed", summary["block_reason"])
        return "security"

    sent = False
    for _ in range(2):
        if applier._send_boss_common_greeting():
            sent = True
            break
        time.sleep(1.5)

    if not sent:
        db.log_action(job_id, "apply", "failed", "未能发送常用语第一条")
        summary["failed"] += 1
        return "failed"

    db.update_status(job_id, "chatting")
    db.log_action(job_id, "apply", "success", "已立即沟通并发送常用语第一条")
    summary["contacted"] += 1
    return "success"


def restore_page_position(applier: JobApplier, page_url: str, round_index: int):
    applier.browser.open_url(page_url)
    time.sleep(1.5)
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
        if summary["blocked"] or summary["security_required"]:
            return
        if summary["contacted"] >= MAX_CONTACTS:
            return

        current_url = applier.browser.get_current_url() or ""
        if "zhipin.com" not in current_url:
            restore_page_position(applier, page_url, round_index)

        page_source = applier.browser.get_page_source()
        block_reason = applier._detect_access_block(page_source)
        if block_reason:
            summary["blocked"] = True
            summary["block_reason"] = block_reason
            return
        if applier._is_security_verification_page(page_source):
            summary["security_required"] = True
            summary["block_reason"] = f"{label}触发安全验证"
            return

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
            if summary["contacted"] >= MAX_CONTACTS:
                return
            seen_on_page.add(job["job_id"])
            status = contact_job(applier, db, job, summary, return_url=page_url)
            if status in {"blocked", "security"}:
                return
            restore_page_position(applier, page_url, round_index)
            time.sleep(1)

        summary["searched_urls"] += 1 if round_index == 0 else 0
        if idle_rounds >= 3:
            logger.info(f"{label}: 连续多轮未发现新匹配，结束本页")
            return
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
                if summary["contacted"] >= MAX_CONTACTS:
                    break
                if summary["blocked"] or summary["security_required"]:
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

        if (
            summary["contacted"] < MAX_CONTACTS
            and not summary["blocked"]
            and not summary["security_required"]
        ):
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

        result = {
            "success": not summary["blocked"] and not summary["security_required"],
            "contacted": summary["contacted"],
            "blocked": summary["blocked"],
            "security_required": summary["security_required"],
            "block_reason": summary["block_reason"],
            "searched_urls": summary["searched_urls"],
            "search_redirects": summary["search_redirects"],
            "search_errors": summary["search_errors"],
            "recommend_processed": summary["recommend_processed"],
            "candidates": summary["candidates"],
            "skipped_existing": summary["skipped_existing"],
            "skipped_state": summary["skipped_state"],
            "failed": summary["failed"],
        }
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["success"] else 1
    finally:
        if not keep_browser_open:
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
