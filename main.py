import argparse
import json
import os
import sys
import yaml
from loguru import logger
from datetime import datetime
from dotenv import load_dotenv
from threading import Lock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.boss_local_state import BossSecurityStop, LOGIN, stop_kind
from src.database import Database
from src.browser import Browser
from src.job_filter import JobFilter
from src.job_applier import JobApplier
from src.liepin import LiepinDeliveryPaused, delivery_config, public_search_config


def load_config(config_path: str = "config/config.yaml") -> dict:
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def setup_logging(config: dict):
    log_config = config.get('logging', {})
    log_level = log_config.get('level', 'INFO')
    log_file = log_config.get('file', 'logs/boss_auto_apply.log')
    rotation = log_config.get('rotation', '10 MB')
    log_dir = os.path.dirname(log_file)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
    logger.remove()
    logger.add(
        sys.stderr,
        level=log_level,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{message}</cyan>"
    )
    logger.add(
        log_file,
        level=log_level,
        rotation=rotation,
        encoding='utf-8',
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}"
    )


def _is_liepin(config: dict) -> bool:
    return str(config.get("search", {}).get("platform") or "").strip().lower() in {"liepin", "lp"}


def run_once(config: dict, debug: bool = False) -> str | None:
    """Return a stop reason only when future BS runs need manual intervention."""
    logger.info("=" * 50)
    logger.info("启动 MistFold 任务")
    logger.info(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 50)
    db = Database()
    liepin = _is_liepin(config)
    browser = Browser(public_search_config(
        config, profile_dir="data/liepin_search_profile") if liepin else config)
    job_filter = JobFilter(config)
    applier = JobApplier(config, browser, db)
    try:
        if liepin:
            browser.init_driver()
        elif not applier.login():
            raise BossSecurityStop(LOGIN)
        all_jobs = []
        search_config = config.get("search", {})
        max_pages = int(search_config.get("max_pages", 1))
        page_delay_config = search_config.get("page_delay", {})
        page_delay_min = float(page_delay_config.get("min", 45))
        page_delay_max = float(page_delay_config.get("max", 90))

        for page in range(1, max_pages + 1):
            logger.info(f"正在搜索第 {page} 页...")
            jobs = applier.search_jobs(page)
            if not jobs:
                logger.info("没有更多职位了")
                break
            all_jobs.extend(jobs)
            if page < max_pages:
                import random
                page_delay = random.uniform(page_delay_min, page_delay_max)
                logger.info(f"翻页前等待 {page_delay:.1f} 秒...")
                import time
                time.sleep(page_delay)
        logger.info(f"共搜索到 {len(all_jobs)} 个职位")
        filtered_jobs = job_filter.filter_jobs(all_jobs)
        logger.info(f"筛选后剩余 {len(filtered_jobs)} 个职位")
        db.save_jobs(filtered_jobs)
        logger.info(f"今日统计: 已投递 {db.get_today_applied_count()} 个")
        daily_limit = config.get('apply', {}).get('daily_limit', 30)
        remaining = daily_limit - db.get_today_applied_count()
        if remaining <= 0:
            logger.warning(f"今日投递已达上限: {daily_limit}")
            return
        apply_config = config.get("apply", {})
        review_limit = min(int(apply_config.get("review_limit", remaining)), remaining)
        jobs_for_review = filtered_jobs[:review_limit]
        if not liepin:
            logger.info(f"候选队列预处理: 仅抓取前 {len(jobs_for_review)} 个职位详情")
            for job in jobs_for_review:
                job['description'] = applier.get_job_detail(job.get('job_id', ''))
                browser.random_delay(2, 5)

        queue = applier.prepare_apply_queue(jobs_for_review, review_limit)
        if not queue:
            logger.info("可投递队列为空（可能都已投递、低于阈值或被跳过）")
            return

        os.makedirs("logs", exist_ok=True)
        queue_file = f"logs/apply_queue_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        queue_preview = [
            {
                "rank": item.get("_queue_rank"),
                "job_id": item.get("job_id"),
                "title": item.get("title"),
                "company": item.get("company"),
                "score": item.get("score", 0),
                "message": item.get("_ai_message", ""),
                "url": item.get("url", ""),
            }
            for item in queue
        ]
        with open(queue_file, "w", encoding="utf-8") as f:
            json.dump(queue_preview, f, ensure_ascii=False, indent=2)
        logger.info(f"已生成投递队列: {queue_file}（共 {len(queue_preview)} 条）")

        if liepin and queue and not applier.dry_run:
            browser.close()
            browser = Browser(delivery_config(config))
            browser.init_driver()
            applier = JobApplier(config, browser, db)
            if not applier.prepare_liepin_job(queue[0]["url"]):
                browser.close()
                browser = Browser(delivery_config(config, visible=True))
                if not JobApplier(config, browser, db).login():
                    logger.error("请在猎聘完成登录后重试")
                    return
                browser.close()
                browser = Browser(delivery_config(config))
                browser.init_driver()
                applier = JobApplier(config, browser, db)
                if not applier.prepare_liepin_job(queue[0]["url"]):
                    raise LiepinDeliveryPaused(LiepinDeliveryPaused.LOGIN)
        results = applier.run_batch(queue)
        reason = "" if liepin else applier.last_failure_reason
        stopped = bool(stop_kind(reason))
        logger.info("=" * 50)
        logger.info(
            f"{'投递中断' if stopped else '投递完成'}: 成功 {results['success']}, 失败 {results['failed']}, "
            f"待核实 {results.get('unconfirmed', 0)}, 跳过 {results['skipped']}, 模拟 {results.get('dry_run', 0)}"
        )
        logger.info("=" * 50)
        if stopped:
            raise BossSecurityStop(reason)
    except BossSecurityStop as exc:
        logger.warning("BS 已停止当前任务。{}", str(exc))
        return str(exc) or "请在 BS 确认账号状态。"
    except LiepinDeliveryPaused as exc:
        logger.warning(str(exc))
    except KeyboardInterrupt:
        logger.warning("用户中断运行")
    except Exception as e:
        logger.error(f"运行出错: {e}")
        if not liepin and stop_kind(str(e)):
            return str(e)
        if "风控限制访问" in str(e) or "安全验证未通过" in str(e):
            logger.warning("检测到平台风控，已自动停止本轮任务，避免继续触发限制")
            return
        if debug:
            import traceback
            traceback.print_exc()
        input("发生错误，按Enter键退出...")
    finally:
        try:
            browser.close()
        except:
            pass
        logger.info("运行结束")


def run_scheduled(config: dict):
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError:
        logger.error("请安装 APScheduler: pip install apscheduler")
        return
    scheduler = BlockingScheduler()
    # Cron entries are distinct jobs. One may already be queued when another
    # sees a challenge, so pausing the scheduler alone cannot protect the session.
    running = Lock()
    paused = False

    def run_boss_slot(config):
        nonlocal paused
        if not running.acquire(blocking=False):
            return
        try:
            if not paused and run_once(config):
                paused = True
                scheduler.pause()
                logger.warning("BS 定时任务已暂停。请在平台确认账号状态后手动重启定时任务。")
        finally:
            running.release()

    callback = run_once if _is_liepin(config) else run_boss_slot
    schedule_config = config.get('schedule', {})
    times = schedule_config.get('times', ['09:00', '14:00', '18:00'])
    for time_str in times:
        hour, minute = map(int, time_str.split(':'))
        scheduler.add_job(callback, 'cron', hour=hour, minute=minute, args=[config])
        logger.info(f"已添加定时任务: {time_str}")
    logger.info("定时任务已启动，按 Ctrl+C 停止")
    scheduler.start()


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description='MistFold 日常工作台')
    parser.add_argument('--mode', choices=['once', 'scheduled'], default='once',
                        help='运行模式: once(单次) 或 scheduled(定时)')
    parser.add_argument('--config', default='config/config.yaml', help='配置文件路径')
    parser.add_argument('--debug', action='store_true', help='调试模式')
    args = parser.parse_args()
    config = load_config(args.config)
    setup_logging(config)
    if args.mode == 'once':
        run_once(config, debug=args.debug)
    else:
        run_scheduled(config)


if __name__ == '__main__':
    main()
