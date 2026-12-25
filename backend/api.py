import asyncio
import json
import os
import random
import sys
import sqlite3
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List
from contextlib import asynccontextmanager, closing
from uuid import uuid4
from zoneinfo import ZoneInfo
from loguru import logger

from fastapi import (
    FastAPI,
    WebSocket,
    WebSocketDisconnect,
    HTTPException,
    UploadFile,
    File,
)
from contextvars import ContextVar
from copy import deepcopy
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.requests import HTTPConnection
from pydantic import BaseModel, Field
from dotenv import load_dotenv
import yaml
from selenium.webdriver.common.by import By

os.environ["WDM_LOCAL"] = "1"

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "workspace"))

from backend import auth

load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / "workspace" / ".env")

try:
    from src.liepin import (
        ACTION_UNCONFIRMED, CHAT_NOT_READY, DELIVERY_HINTS, RESUME_UNCONFIRMED, LiepinDeliveryPaused, delivery_config,
        liepin_search_url, public_search_config,
    )
    from src.browser import Browser
    from src.database import Database
    from src.job_filter import JobFilter
    from src.job_applier import JobApplier

    REAL_APPLY_AVAILABLE = True
except ImportError as e:
    DELIVERY_HINTS = {}
    REAL_APPLY_AVAILABLE = False
    print(f"Warning: Could not import apply modules: {e}")

log_dir = BASE_DIR / "logs"
log_dir.mkdir(exist_ok=True)
logger.remove()
logger.add(
    sys.stderr,
    level="INFO",
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}:{function}:{line}</cyan> - <cyan>{message}</cyan>"
)
logger.add(
    log_dir / "backend.log",
    level="DEBUG",
    rotation="10 MB",
    encoding='utf-8',
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}"
)

INITIAL_STATE = {
    "task_running": False,
    "task_paused": False,
    "task_phase": "idle",
    "task_message": "准备就绪",
    "resume_phase": "idle",
    "phase_after_login": None,
    "current_platform": "liepin",
    "current_task": None,
    "checking_browser": False,
    "logs": [],
    "stats": {
        "total_applied": 0,
        "today_applied": 0,
        "success_count": 0,
        "failed_count": 0,
    },
    "websocket_clients": [],
    "waiting_for_login": False,
    "login_confirmed": False,
    "last_review_session_id": None,
    "current_task_session_id": None,
    "current_applier": None,
    "current_browser": None,
    "last_task_success_count": 0,
    "last_task_config": None,
    "interrupted_task_resumable": False,
    "manual_search_url": None,
}

RETRYABLE_RECORD_STATUSES = ("failed",)
MANUAL_ACTIONABLE_RECORD_STATUSES = ("approved", *RETRYABLE_RECORD_STATUSES)


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: str):
        stale_connections: List[WebSocket] = []
        for connection in list(self.active_connections):
            try:
                if not external_slot and not auth.identify(connection.cookies.get(auth.COOKIE)):
                    await connection.close(code=4401)
                    stale_connections.append(connection)
                    continue
                await connection.send_text(message)
            except Exception:
                stale_connections.append(connection)
        for connection in stale_connections:
            self.disconnect(connection)


class Workspace:
    def __init__(self, uid):
        self.root = auth.ROOT if external_slot else auth.ROOT / "users" / uid
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.config = BASE_DIR / "config/config.yaml" if external_slot else self.root / "config.yaml"
        self.records = self.root / "apply_records.db"
        self.jobs = self.root / "jobs.db"
        self.resumes = self.root / "resumes"
        self.state = deepcopy(INITIAL_STATE)
        self.manager = ConnectionManager()
        self.ready = False
        self.scoring_lock = asyncio.Lock()


# asyncio tasks and to_thread inherit this binding, including after the request ends.
_current = ContextVar("workspace")
workspace = _current.get
workspaces = {}
TEMPLATE = BASE_DIR / "config" / "config.example.yaml"

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def format_shanghai(
    dt: Optional[datetime] = None, pattern: str = "%Y-%m-%d %H:%M:%S"
) -> str:
    current = dt or now_shanghai()
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    return current.strftime(pattern)


def init_db():
    workspace().records.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(workspace().records))
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS apply_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_title TEXT NOT NULL,
            company TEXT NOT NULL,
            salary TEXT,
            location TEXT,
            score REAL,
            status TEXT DEFAULT 'pending',
            message TEXT,
            job_url TEXT,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            error_message TEXT
        )
    """)
    # Online-crawl session tagging to avoid mixing stale historical rows.
    existing_cols = {
        row[1] for row in cursor.execute("PRAGMA table_info(apply_records)").fetchall()
    }
    if "session_id" not in existing_cols:
        cursor.execute("ALTER TABLE apply_records ADD COLUMN session_id TEXT")
    if "target_city" not in existing_cols:
        cursor.execute("ALTER TABLE apply_records ADD COLUMN target_city TEXT")
    if "source" not in existing_cols:
        cursor.execute("ALTER TABLE apply_records ADD COLUMN source TEXT")
    for column in ("match_input", "match_result"):
        if column not in existing_cols:
            cursor.execute(f"ALTER TABLE apply_records ADD COLUMN {column} TEXT")
    # Retire legacy ambiguous results before retry selection becomes available.
    if REAL_APPLY_AVAILABLE:
        cursor.execute("""UPDATE apply_records SET status='unconfirmed'
                          WHERE status='failed' AND error_message IN (?, ?)""",
                       (RESUME_UNCONFIRMED, ACTION_UNCONFIRMED))
    # A completed delivery must never be reclassified as an approval on restart.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS task_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            ended_at TIMESTAMP,
            total_jobs INTEGER DEFAULT 0,
            applied_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'running'
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    conn.commit()
    migrate_apply_record_timestamps_if_needed(conn)
    conn.close()


def migrate_apply_record_timestamps_if_needed(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute(
        "SELECT value FROM app_meta WHERE key = 'apply_records_timezone_migrated'"
    )
    if cursor.fetchone():
        return

    cursor.execute(
        """
        SELECT applied_at
        FROM apply_records
        WHERE applied_at IS NOT NULL AND TRIM(applied_at) != ''
        ORDER BY id DESC
        LIMIT 1
        """
    )
    row = cursor.fetchone()
    if not row or not row[0]:
        cursor.execute(
            "INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)",
            ("apply_records_timezone_migrated", format_shanghai()),
        )
        conn.commit()
        return

    try:
        latest_applied_at = datetime.strptime(str(row[0]), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return

    delta_hours = (
        now_shanghai().replace(tzinfo=None) - latest_applied_at
    ).total_seconds() / 3600
    if 6 <= delta_hours <= 10:
        cursor.execute(
            """
            UPDATE apply_records
            SET applied_at = datetime(applied_at, '+8 hours')
            WHERE applied_at IS NOT NULL AND TRIM(applied_at) != ''
            """
        )
        conn.commit()

    cursor.execute(
        "INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)",
        ("apply_records_timezone_migrated", format_shanghai()),
    )
    conn.commit()


def get_db():
    conn = sqlite3.connect(str(workspace().records))
    conn.row_factory = sqlite3.Row
    return conn


def load_config():
    with open(workspace().config if workspace().config.exists() else TEMPLATE, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    if not workspace().config.exists():
        # Web workspaces must not inherit the example candidate's filters.
        config["apply"]["require_confirmation"] = True
        config["apply"]["greeting"] = "您好，我对这个职位很感兴趣。"
        config["filter"]["keywords"].update(required=[], preferred=[])
        config["filter"]["salary_range"] = {"min": 0, "max": 0}
    constrain_config(config)
    config["_storage_dir"] = str(workspace().root)
    config["browser"]["user_data_dir"] = str(workspace().root / "chrome_profile")
    config["apply"]["ai"]["profile_path"] = str(workspace().root / "applicant_profile.json")
    return config


def constrain_config(config):
    # Paths, browser executable, proxy and model endpoint are server-controlled.
    defaults = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    apply = config.setdefault("apply", {})
    for field in ("dry_run", "require_confirmation"):
        if not isinstance(apply.get(field, False), bool):
            raise HTTPException(400, "投递方式无效，请重新选择")
    ai = apply.setdefault("ai", {})
    ai.pop("api_key", None)
    ai.setdefault("base_url", defaults["apply"]["ai"]["base_url"])
    ai.pop("profile_path", None)
    browser = defaults["browser"]
    browser["headless"] = config.get("browser", {}).get("headless") is True
    browser["user_data_dir"] = str((workspace().root / "chrome_profile").relative_to(BASE_DIR))
    config["browser"] = browser
    resume = apply.get("resume_file")
    if resume:
        target = workspace().resumes / Path(resume).name
        if (str(target.relative_to(BASE_DIR)) != resume or not target.is_file()
                or target.resolve().parent != workspace().resumes.resolve()):
            raise HTTPException(400, "请重新上传当前账号的简历")
    return config


def save_config(config: dict):
    config.pop("_storage_dir", None)
    constrain_config(config)
    path = workspace().config
    temp = path.with_suffix(".tmp")
    temp.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    temp.replace(path)


def normalize_search_keywords_value(raw_keywords) -> str:
    if isinstance(raw_keywords, list):
        text = "\n".join(
            str(item or "").strip() for item in raw_keywords if str(item or "").strip()
        )
    else:
        text = str(raw_keywords or "").strip()

    keywords = parse_keywords(text)
    return "\n".join(keywords) if keywords else ""


def normalize_job_presets(raw_presets, fallback_keywords: str = "") -> List[dict]:
    presets: List[dict] = []
    seen_ids = set()

    if isinstance(raw_presets, list):
        for index, item in enumerate(raw_presets, start=1):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("title") or "").strip()
            keywords = normalize_search_keywords_value(item.get("keywords", ""))
            if not keywords:
                continue
            preset_id = str(item.get("id") or "").strip() or f"job_{index}"
            if preset_id in seen_ids:
                preset_id = f"{preset_id}_{index}"
            seen_ids.add(preset_id)
            presets.append(
                {
                    "id": preset_id,
                    "name": name or keywords.split("\n", 1)[0],
                    "keywords": keywords,
                    "city_name": str(item.get("city_name") or item.get("city") or "北京").strip()
                    or "北京",
                }
            )

    if presets:
        return presets

    fallback_list = parse_keywords(fallback_keywords)
    for index, keyword in enumerate(fallback_list, start=1):
        presets.append(
            {
                "id": f"job_{index}",
                "name": keyword,
                "keywords": keyword,
                "city_name": "北京",
            }
        )
    return presets


def ensure_apply_defaults(config: dict) -> dict:
    search_cfg = config.setdefault("search", {})
    search_cfg["keywords"] = normalize_search_keywords_value(
        search_cfg.get("keywords", "")
    )
    search_cfg["job_presets"] = normalize_job_presets(
        search_cfg.get("job_presets", []),
        search_cfg["keywords"],
    )
    if search_cfg["job_presets"]:
        preset_ids = {preset["id"] for preset in search_cfg["job_presets"]}
        default_preset_id = str(search_cfg.get("default_job_preset_id") or "").strip()
        if default_preset_id not in preset_ids:
            default_preset_id = search_cfg["job_presets"][0]["id"]
        search_cfg["default_job_preset_id"] = default_preset_id
        matched = next(
            (
                preset
                for preset in search_cfg["job_presets"]
                if preset["id"] == default_preset_id
            ),
            None,
        )
        if matched:
            search_cfg["keywords"] = matched["keywords"]
            search_cfg["city_name"] = (
                str(matched.get("city_name") or "北京").strip() or "北京"
            )
            search_cfg["city"] = search_cfg["city_name"]
    else:
        search_cfg["default_job_preset_id"] = ""
    apply_cfg = config.setdefault("apply", {})
    apply_cfg.setdefault("resume_file", "")
    return config


def get_stats_from_db():
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM apply_records WHERE status = 'success'")
    success_count = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM apply_records WHERE status = 'failed'")
    failed_count = cursor.fetchone()[0]

    today = format_shanghai(pattern="%Y-%m-%d")
    cursor.execute(
        "SELECT COUNT(*) FROM apply_records WHERE date(applied_at) = ? AND status = 'success'",
        (today,),
    )
    today_applied = cursor.fetchone()[0]

    unconfirmed_count = cursor.execute("SELECT COUNT(*) FROM apply_records WHERE status='unconfirmed'").fetchone()[0]
    total_applied = success_count + failed_count + unconfirmed_count

    conn.close()

    return {
        "total_applied": total_applied,
        "today_applied": today_applied,
        "success_count": success_count,
        "failed_count": failed_count,
        "unconfirmed_count": unconfirmed_count,
    }


def get_pending_review_count(scope: str = "all") -> int:
    conn = get_db()
    cursor = conn.cursor()
    scope = (scope or "latest").strip().lower()

    if scope == "all":
        cursor.execute("SELECT COUNT(*) FROM apply_records WHERE status = 'pending'")
        count = int(cursor.fetchone()[0] or 0)
        conn.close()
        return count

    session_id = workspace().state.get("last_review_session_id")
    if not session_id:
        cursor.execute(
            """
            SELECT session_id FROM apply_records
            WHERE status = 'pending' AND session_id IS NOT NULL AND session_id != ''
            ORDER BY applied_at DESC
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        session_id = row[0] if row else None

    if not session_id:
        conn.close()
        return 0

    cursor.execute(
        "SELECT COUNT(*) FROM apply_records WHERE status = 'pending' AND session_id = ?",
        (session_id,),
    )
    count = int(cursor.fetchone()[0] or 0)
    conn.close()
    return count


def get_current_session_success_count() -> int:
    session = workspace().state.get("current_task_session_id")
    if not session:
        return 0
    with closing(get_db()) as db:
        return db.execute(
            "SELECT COUNT(*) FROM apply_records WHERE session_id = ? AND status = 'success'",
            (session,),
        ).fetchone()[0]


def get_resumable_approved_count() -> int:
    with closing(get_db()) as db:
        return db.execute("SELECT COUNT(*) FROM apply_records WHERE status='approved'").fetchone()[0]


def build_runtime_stats():
    stats = get_stats_from_db()
    runtime_success_count = int(workspace().state.get("last_task_success_count") or 0)
    session_success_count = get_current_session_success_count()
    stats.update(
        {
            "task_running": workspace().state["task_running"],
            "task_paused": workspace().state["task_paused"],
            "task_phase": workspace().state.get("task_phase", "idle"),
            "task_message": workspace().state.get("task_message", "准备就绪"),
            "manual_search_url": workspace().state.get("manual_search_url"),
            "waiting_for_login": workspace().state["waiting_for_login"],
            "current_platform": workspace().state.get("current_platform", "liepin"),
            "pending_review_count": get_pending_review_count(),
            "current_session_success_count": max(
                runtime_success_count, session_success_count
            ),
            "resumable_approved_count": get_resumable_approved_count(),
            "interrupted_task_resumable": bool(
                workspace().state.get("interrupted_task_resumable")
            ),
        }
    )
    return stats


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not external_slot:
        auth.initialize()
    yield


app = FastAPI(title="AutoFinder", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Existing ECS deployments use a separate OS user and a verified upstream per account.
external_slot = os.getenv("OFFERCLAW_ECS_SLOT") == "1"
if not external_slot:
    app.include_router(auth.router)
else:
    @app.get("/api/auth/me")
    async def slot_identity():
        return {"external": True}


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    # FastAPI's default response echoes the invalid input, including passwords.
    return JSONResponse({"detail": "输入内容不完整或格式有误，请检查后重试"}, status_code=422)


class AccountBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        path = scope["path"]
        ws = scope["type"] == "websocket"

        async def reject():
            if ws:
                return await send({"type": "websocket.close", "code": 4401})
            await JSONResponse({"detail": "请重新登录"}, 401, headers={"Cache-Control": "no-store"})(scope, receive, send)

        async def private_send(message):
            if message["type"] == "http.response.start":
                message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        if not ws and not path.startswith(("/api", "/ws")):
            return await self.app(scope, receive, send)
        if not external_slot and not auth.same_origin(conn):
            return await reject()
        if path in {"/api/auth/login", "/api/auth/register", "/api/auth/logout", "/api/auth/me"} and not ws:
            return await self.app(scope, receive, private_send)
        token = conn.cookies.get(auth.COOKIE)
        user = ("slot", "") if external_slot else auth.identify(token)
        if not user:
            return await reject()
        uid = user[0]
        if uid not in workspaces:
            workspaces[uid] = Workspace(uid)
        space = workspaces[uid]
        binding = _current.set(space)
        try:
            if not space.ready:
                init_db()
                space.state["stats"] = build_runtime_stats()
                space.ready = True
            await self.app(scope, receive, private_send)
        finally:
            _current.reset(binding)


app.add_middleware(AccountBoundary)


class TaskConfig(BaseModel):
    keywords: str
    job_preset_id: str = ""
    city: str = "北京"
    daily_limit: int = 0
    dry_run: bool = False
    review_first: Optional[bool] = None
    min_score: int = 55
    salary_min: int = 0
    salary_max: int = 0
    platform: str = "boss"
    run_approved_only: bool = False
    max_pages: int = 5


class ConfigUpdate(BaseModel):
    config: dict


class ReviewDecisionPayload(BaseModel):
    dry_run: Optional[bool] = None
    record_ids: List[int] = Field(default_factory=list)
    decision: str = Field(default="approved")


class RetryRecordsPayload(BaseModel):
    dry_run: Optional[bool] = None
    record_ids: List[int] = Field(default_factory=list)
    platform: Optional[str] = None


class BossCheckPayload(BaseModel):
    job_url: Optional[str] = None


def configure_boss_chrome_session(config: dict):
    """Use one persistent Chrome profile for BOSS manual login and normal delivery."""
    browser_cfg = config.setdefault("browser", {})
    browser_cfg["browser_type"] = "chrome"
    browser_cfg["use_existing_browser"] = False
    browser_cfg["attach_fallback_to_managed"] = False
    browser_cfg["user_data_dir"] = str(workspace().root / "boss_chrome_profile")
    return browser_cfg


def _run_boss_check_sync(payload: BossCheckPayload) -> dict:
    config = load_config()
    config.setdefault("search", {})["platform"] = "boss"
    configure_boss_chrome_session(config)
    browser = Browser(config)
    try:
        browser.init_driver()
        browser.open_url(payload.job_url or "https://www.zhipin.com/")
        time.sleep(4)
        # Session inspection does not need filters, AI clients, or database setup.
        applier = JobApplier.__new__(JobApplier)
        applier.platform = "boss"
        applier.browser = browser
        result = applier.inspect_boss_page()
        if result["blocked"]:
            result["message"] = "暂时无法访问 BS，请在浏览器中确认账号状态后再试"
        elif result["security_required"]:
            result["message"] = "检测到 BS 安全验证，请在 Chrome 中手动完成后再启动任务"
        elif not result["logged_in"]:
            result["message"] = "请启动 BS 任务并在 Chrome 中登录"
        elif payload.job_url and not result["chat_button_found"]:
            result["message"] = "登录态正常，但当前详情页未找到沟通按钮"
        elif payload.job_url:
            result["message"] = "登录态正常，已找到沟通按钮；本次仅检测，未发送消息"
        else:
            result["message"] = "BS 登录状态正常，本次检查未发送消息"
        ready = bool(
            result["logged_in"]
            and not result["security_required"]
            and not result["blocked"]
            and (not payload.job_url or result["chat_button_found"])
        )
        return {"success": ready, "message": result["message"]}
    finally:
        try:
            browser.close()
        except Exception:
            pass


def save_apply_records(
    records: List[dict], session_id: Optional[str] = None, source: str = "crawler", target_city: Optional[str] = None
) -> int:
    if not records:
        return 0

    conn = get_db()
    cursor = conn.cursor()
    saved = 0
    for rec in records:
        if is_duplicate_or_contacted_record(cursor, rec):
            continue
        applied_at = rec.get("applied_at") or format_shanghai()
        cursor.execute(
            """
            INSERT INTO apply_records
            (job_title, company, salary, location, score, status, message, job_url, applied_at, error_message, session_id, source, target_city, match_input, match_result)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec.get("job_title") or "未知职位",
                rec.get("company") or "未知公司",
                rec.get("salary"),
                rec.get("location"),
                rec.get("score"),
                rec.get("status", "pending"),
                rec.get("message"),
                rec.get("job_url"),
                applied_at,
                rec.get("error_message"),
                session_id,
                source,
                target_city,
                json.dumps(rec["match_input"], ensure_ascii=False) if rec.get("match_input") else None,
                json.dumps(rec["match_result"], ensure_ascii=False) if rec.get("match_result") else None,
            ),
        )
        saved += 1

    conn.commit()
    conn.close()
    return saved


def normalize_record_url(url: str) -> str:
    return str(url or "").strip().split("?", 1)[0]


def is_contacted_record_status(status: str, error_message: str = "") -> bool:
    normalized_status = (status or "").strip().lower()
    if normalized_status in {"success", "unconfirmed"}:
        return True
    if normalized_status in {"failed", "skipped"}:
        return Database._is_contacted_error_message(error_message)
    return False


def is_duplicate_or_contacted_record(
    cursor: sqlite3.Cursor,
    record: dict,
    exclude_record_id: Optional[int] = None,
) -> bool:
    job_url = str(record.get("job_url") or "").strip()
    job_id = extract_job_id_from_url(job_url)
    normalized_url = normalize_record_url(job_url)
    company = str(record.get("company") or "").strip()
    title = str(record.get("job_title") or record.get("title") or "").strip()

    cursor.execute(
        """
        SELECT id, job_url, company, job_title, status, error_message
        FROM apply_records
        WHERE status IN ('success', 'unconfirmed', 'failed', 'skipped', 'pending', 'approved')
        """
    )
    for row in cursor.fetchall():
        row_id = row["id"] if isinstance(row, sqlite3.Row) else row[0]
        if exclude_record_id is not None and int(row_id) == int(exclude_record_id):
            continue
        row_status = row["status"] if isinstance(row, sqlite3.Row) else row[4]
        row_error = row["error_message"] if isinstance(row, sqlite3.Row) else row[5]
        row_is_pending_action = (row_status or "").strip().lower() in {
            "pending",
            "approved",
        }
        row_is_contacted = is_contacted_record_status(row_status, row_error)
        if not row_is_pending_action and not row_is_contacted:
            continue

        row_url = row["job_url"] if isinstance(row, sqlite3.Row) else row[1]
        row_company = row["company"] if isinstance(row, sqlite3.Row) else row[2]
        row_title = row["job_title"] if isinstance(row, sqlite3.Row) else row[3]
        row_job_id = extract_job_id_from_url(str(row_url or ""))

        if job_id and row_job_id and job_id == row_job_id:
            return True
        if normalized_url and normalize_record_url(str(row_url or "")) == normalized_url:
            return True
        if (
            row_is_contacted
            and
            company
            and title
            and company == str(row_company or "").strip()
            and title == str(row_title or "").strip()
        ):
            return True
    return False


def get_records_by_session_and_status(
    session_id: str, status: str, limit: Optional[int] = None
) -> List[dict]:
    conn = get_db()
    cursor = conn.cursor()
    params = [session_id, status]
    query = """
        SELECT * FROM apply_records
        WHERE session_id = ? AND status = ?
        ORDER BY COALESCE(score, 0) DESC, applied_at DESC
    """
    if limit is not None and limit > 0:
        query += " LIMIT ?"
        params.append(limit)
    cursor.execute(query, params)
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return rows


def update_apply_record_status(
    record_id: int, status: str, error_message: Optional[str] = None
):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE apply_records
        SET status = ?, error_message = ?, applied_at = ?
        WHERE id = ?
        """,
        (status, error_message, format_shanghai(), record_id),
    )
    conn.commit()
    conn.close()


def extract_job_id_from_url(url: str) -> str:
    if not url:
        return ""
    match = re.search(r"/job_detail/([A-Za-z0-9_-]+)\.html", url)
    if match:
        return match.group(1)
    match = re.search(r"/(?:job|a)/(\d+)\.shtml", url)
    if match:
        return match.group(1)
    return ""


def parse_keywords(raw_keywords: str) -> List[str]:
    text = (raw_keywords or "").strip()
    if not text:
        return []
    parts = re.split(r"[\n,，、;；]+", text)
    seen = set()
    keywords: List[str] = []
    for part in parts:
        token = (part or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        keywords.append(token)
    return keywords


def normalize_pagination(
    page: int, page_size: int, max_page_size: int = 200
) -> tuple[int, int]:
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(int(page_size or 20), max_page_size))
    return safe_page, safe_size


def dedupe_jobs_by_identity(jobs: List[dict]) -> List[dict]:
    seen = set()
    deduped: List[dict] = []
    for job in jobs:
        keys = job_dedupe_keys(job)
        if not keys or any(key in seen for key in keys):
            continue
        seen.update(keys)
        deduped.append(job)
    return deduped


def _normalize_job_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).lower()


def job_identity_key(job: dict) -> str:
    return (
        (job.get("job_id") or "").strip()
        or (job.get("url") or "").split("?", 1)[0].strip()
        or f"{(job.get('company') or '').strip()}::{(job.get('title') or '').strip()}"
    )


def job_semantic_key(job: dict) -> str:
    company = _normalize_job_text(job.get("company"))
    title = _normalize_job_text(job.get("title") or job.get("job_title"))
    location = _normalize_job_text(job.get("location"))
    if not company or not title:
        return ""
    return f"{company}::{title}::{location}"


def job_dedupe_keys(job: dict) -> List[str]:
    keys: List[str] = []
    identity = job_identity_key(job)
    semantic = job_semantic_key(job)
    if identity:
        keys.append(f"id:{identity}")
    if semantic:
        keys.append(f"sem:{semantic}")
    return keys


def record_identity_key(record: dict) -> str:
    return job_identity_key(
        {
            "job_id": extract_job_id_from_url(str(record.get("job_url") or "").strip()),
            "url": str(record.get("job_url") or "").strip(),
            "company": record.get("company"),
            "title": record.get("job_title") or record.get("title"),
        }
    )


@app.get("/api/stats")
async def get_stats():
    workspace().state["stats"] = build_runtime_stats()
    return workspace().state["stats"]


@app.get("/api/overview")
async def get_overview():
    # Records are stored in Shanghai local time. Capture one date and one
    # read transaction so all three sections agree even across midnight.
    today = now_shanghai().date()
    first_day = today - timedelta(days=6)
    daily_statuses = ("success", "failed", "dry_run", "unconfirmed")
    days = {
        (first_day + timedelta(days=offset)).isoformat(): dict.fromkeys(daily_statuses, 0)
        for offset in range(7)
    }
    totals = dict.fromkeys((*daily_statuses, "pending", "approved"), 0)
    with closing(get_db()) as db:
        db.execute("BEGIN")
        for status, count in db.execute("SELECT status, COUNT(*) FROM apply_records GROUP BY status"):
            if status in totals:
                totals[status] = count
        for date, status, count in db.execute(
            """SELECT date(applied_at), status, COUNT(*) FROM apply_records
               WHERE applied_at >= ? AND applied_at < ? AND status IN (?, ?, ?, ?)
               GROUP BY date(applied_at), status""",
            (first_day.isoformat(), (today + timedelta(days=1)).isoformat(), *daily_statuses),
        ):
            if date in days:
                days[date][status] = count
        recent = db.execute(
            """SELECT id, job_title, company, status, applied_at FROM apply_records
               ORDER BY applied_at DESC, id DESC LIMIT 5"""
        ).fetchall()
    return {
        "today": today.isoformat(),
        "days": [{"date": date, **counts} for date, counts in days.items()],
        "totals": totals,
        "recent": [dict(row) for row in recent],
    }


# Only preferences exposed in the product can be read or changed over HTTP.
# Browser, provider, and automation settings belong to the host.
PREFERENCE_FIELDS = {
    "apply": ("daily_limit", "dry_run", "require_confirmation", "min_score", "delay_between",
              "greeting", "resume_file", "auto_greet"),
    "search": ("keywords", "city", "city_name", "default_job_preset_id", "job_presets",
               "boss_review_first", "max_pages", "platform"),
    "filter": ("keywords", "salary_range", "experience", "education", "blacklist"),
}


def preferences(config: dict) -> dict:
    fields = {
        group: {key: config[group][key] for key in keys if key in config[group]}
        for group, keys in PREFERENCE_FIELDS.items()
    }
    ai = config["apply"]["ai"]
    fields["apply"]["ai"] = {key: ai[key] for key in ("enabled", "max_message_length") if key in ai}
    return fields


@app.get("/api/config")
async def get_config():
    config = preferences(ensure_apply_defaults(load_config()))
    config["apply"]["resume_file"] = Path(config["apply"]["resume_file"] or "").name
    if REAL_APPLY_AVAILABLE and not external_slot:
        for preset in config["search"]["job_presets"]:
            preset["liepin_links"] = [
                liepin_search_url(keyword, preset["city_name"])
                for keyword in parse_keywords(preset["keywords"])
            ]
    return config


class PresetUpdate(BaseModel):
    job_presets: List[dict]
    default_job_preset_id: str


@app.put("/api/config/jobs")
async def update_presets(data: PresetUpdate):
    config = load_config()
    search = config["search"]
    search.update(data.model_dump(), keywords="")
    ensure_apply_defaults(config)
    if len(search["job_presets"]) != len(data.job_presets):
        raise HTTPException(400, "请填写每个岗位的搜索关键词")
    save_config(config)
    return {"success": True}


@app.put("/api/config")
async def update_config(data: ConfigUpdate):
    cfg = data.config
    try:
        for group, fields in (("apply", ("ai", "delay_between")), ("search", ()),
                              ("filter", ("salary_range", "experience", "keywords"))):
            if not isinstance(cfg[group], dict) or any(not isinstance(cfg[group][f], dict) for f in fields):
                raise ValueError
        for key in ("daily_limit", "min_score"):
            value = cfg["apply"][key]
            if type(value) is not int or value < 0 or (key == "min_score" and value > 100):
                raise ValueError
        ai = cfg["apply"]["ai"]
        for group, key in ((ai, "enabled"), (cfg["apply"], "auto_greet"), (cfg["search"], "boss_review_first")):
            if key in group and type(group[key]) is not bool:
                raise ValueError
        if "max_message_length" in ai and (
            type(ai["max_message_length"]) is not int or ai["max_message_length"] < 1
        ):
            raise HTTPException(400, "请填写大于 0 的招呼语字数上限")
        for pair in (cfg["filter"]["salary_range"], cfg["filter"]["experience"], cfg["apply"]["delay_between"]):
            if any(type(pair[k]) is not int or pair[k] < 0 for k in ("min", "max")):
                raise ValueError
            if pair["max"] and pair["min"] > pair["max"]:
                raise HTTPException(400, "下限不能高于上限，请检查筛选条件和投递间隔")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "配置不完整，请刷新后重试")
    cfg = preferences(cfg)
    current = load_config()
    original_filter = current["filter"].copy()
    original_resume = current["apply"].get("resume_file")
    original_min = current["apply"].get("min_score")
    resume = cfg["apply"].get("resume_file")
    if resume:
        if not isinstance(resume, str) or Path(resume).name != resume:
            raise HTTPException(400, "请重新上传当前账号的简历")
        cfg["apply"]["resume_file"] = str((workspace().resumes / resume).relative_to(BASE_DIR))
    current["apply"]["ai"].update(cfg["apply"].pop("ai"))
    for group, fields in cfg.items():
        current[group].update(fields)
    save_config(ensure_apply_defaults(current))
    state = workspace().state
    task = state.get("last_task_config")
    if current["apply"].get("dry_run") and state["task_running"] and task and not task["dry_run"]:
        # A running or paused task may become simulated, but switching back
        # to real delivery requires a new task and confirmation.
        task["dry_run"] = True
        if state["current_applier"] is not None:
            state["current_applier"].dry_run = True
        await broadcast_log("投递", "已切换到模拟模式，后续岗位不会实际投递")
    if (current["filter"] != original_filter or current["apply"].get("resume_file") != original_resume
            or current["apply"].get("min_score") != original_min):
        await refresh_scores()
    return {"success": True, "message": "配置已更新"}


@app.post("/api/resume/upload")
async def upload_resume(file: UploadFile = File(...)):
    filename = (file.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="文件名为空")

    suffix = Path(filename).suffix.lower()
    allowed = {".pdf", ".doc", ".docx"}
    if suffix not in allowed:
        raise HTTPException(status_code=400, detail="仅支持 pdf/doc/docx 简历文件")

    max_size = 10 * 1024 * 1024
    data = await file.read(max_size + 1)
    if not data:
        raise HTTPException(400, "请选择有内容的简历文件")
    if len(data) > max_size:
        raise HTTPException(status_code=400, detail="文件过大，请控制在 10MB 内")

    workspace().resumes.mkdir(parents=True, exist_ok=True)
    safe_stem = (
        re.sub(r"[^\w.-]+", "_", Path(filename).stem).strip("._") or "resume"
    )
    saved_name = f"{uuid4().hex}_{safe_stem[:80]}{suffix}"
    saved_path = workspace().resumes / saved_name
    with open(saved_path, "wb") as f:
        f.write(data)

    config = ensure_apply_defaults(load_config())
    config["apply"]["resume_file"] = str(saved_path.relative_to(BASE_DIR))
    save_config(config)
    await refresh_scores()

    return {
        "success": True,
        "message": "简历上传成功",
        "resume_file": saved_name,
        "filename": filename,
    }


# Arbitrary browser commands can read host files. Keep them off the web API.
@app.post("/api/boss/check")
async def check_boss_session(payload: BossCheckPayload):
    if payload.job_url and not re.fullmatch(r"https://www\.zhipin\.com/job_detail/[a-zA-Z0-9_-]+\.html(?:\?[^\s]*)?", payload.job_url):
        raise HTTPException(400, "请使用 BS 岗位详情链接")
    require_idle()
    workspace().state["checking_browser"] = True
    try:
        result = await asyncio.to_thread(_run_boss_check_sync, payload)
        return {"success": result["success"], "message": result["message"]}
    except Exception:
        logger.exception("登录检测失败")
        raise HTTPException(503, "无法打开浏览器，请关闭正在使用的浏览器窗口后重试")
    finally:
        workspace().state["checking_browser"] = False


def public_record(row):
    record = dict(row)
    record.pop("match_input", None)
    result = record.pop("match_result", None)
    if result:
        record["match"] = json.loads(result)
    record.pop("target_city", None)
    reason = record.pop("error_message", None)
    if record.get("status") in {"failed", "unconfirmed"} and record_platform(record) == "liepin":
        hint = DELIVERY_HINTS.get(reason)
        if hint:
            record["failure_hint"] = hint
    record.pop("source", None)
    record.pop("session_id", None)
    if not record_platform(record):
        record["job_url"] = None
    return record


def rescore_pending(config, record_id=None, description=None, *, include_legacy=False):
    """Score only pending items. Keep original queries when the active preset changes."""
    scorer = JobFilter(config)
    with closing(get_db()) as db, db:
        sql = "SELECT * FROM apply_records WHERE status='pending'"
        if record_id is not None:
            rows = db.execute(sql + " AND id=?", (record_id,)).fetchall()
        else:
            rows = db.execute(sql if include_legacy else sql + " AND match_input IS NOT NULL").fetchall()
        updates = []
        for row in rows:
            fields = json.loads(row["match_input"] or "{}")
            fields.setdefault("keywords", config["search"].get("keywords", ""))
            if description is not None:
                fields["description"] = description
            result = scorer.evaluate(dict(title=row["job_title"], company=row["company"],
                                          salary=row["salary"], **fields))
            updates.append((result["score"], json.dumps(fields, ensure_ascii=False),
                            json.dumps(result, ensure_ascii=False), row["id"]))
        db.executemany("""UPDATE apply_records SET score=?, match_input=?, match_result=?
                          WHERE id=? AND status='pending'""", updates)
        return db.total_changes


async def refresh_scores(record_id=None, description=None):
    async with workspace().scoring_lock:
        config = ensure_apply_defaults(load_config())
        return await asyncio.to_thread(rescore_pending, config, record_id, description)


class JobDescription(BaseModel):
    description: str = Field(max_length=12000)


@app.get("/api/records/{record_id}/description")
async def job_description(record_id: int):
    with closing(get_db()) as db:
        row = db.execute("SELECT match_input FROM apply_records WHERE id=? AND status='pending'",
                         (record_id,)).fetchone()
        if not row:
            raise HTTPException(404, "岗位已不在待确认列表，请刷新")
        return {"description": json.loads(row["match_input"] or "{}").get("description", "")}


@app.put("/api/records/{record_id}/description")
async def update_description(record_id: int, data: JobDescription):
    require_idle()
    if not await refresh_scores(record_id, data.description.strip()):
        raise HTTPException(409, "岗位已不在待确认列表，请刷新")
    return await get_record_detail(record_id)


@app.get("/api/records")
async def get_records(
    page: int = 1,
    page_size: int = 20,
    status: Optional[str] = None,
    date: Optional[str] = None,
    platform: Optional[str] = None,
):
    page, page_size = normalize_pagination(page, page_size)
    conn = get_db()
    cursor = conn.cursor()

    offset = (page - 1) * page_size
    query = "SELECT * FROM apply_records WHERE 1=1"
    params = []

    if status:
        status_norm = (status or "").strip().lower()
        if status_norm == "retriable":
            placeholders = ",".join("?" for _ in RETRYABLE_RECORD_STATUSES)
            query += f" AND status IN ({placeholders})"
            params.extend(RETRYABLE_RECORD_STATUSES)
        else:
            query += " AND status = ?"
            params.append(status)

    if date:
        query += " AND date(applied_at) = ?"
        params.append(date)

    if platform:
        platform_norm = (platform or "").strip().lower()
        if platform_norm == "liepin":
            query += " AND (LOWER(COALESCE(source, '')) LIKE '%liepin%' OR LOWER(COALESCE(job_url, '')) LIKE '%liepin.com%')"
        elif platform_norm == "boss":
            query += (
                " AND (LOWER(COALESCE(source, '')) LIKE '%boss%'"
                " OR LOWER(COALESCE(job_url, '')) LIKE '%zhipin.com%'"
                " OR LOWER(COALESCE(job_url, '')) LIKE '%/job_detail/%')"
            )

    count_query = query.replace("SELECT *", "SELECT COUNT(*)")
    cursor.execute(count_query, params)
    total = cursor.fetchone()[0]

    query += " ORDER BY applied_at DESC, id DESC LIMIT ? OFFSET ?"
    params.extend([page_size, offset])

    cursor.execute(query, params)
    records = [public_record(row) for row in cursor.fetchall()]

    conn.close()

    return {
        "records": records,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }


@app.get("/api/records/{record_id}")
async def get_record_detail(record_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM apply_records WHERE id = ?", (record_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")

    return public_record(row)


@app.get("/api/records_retryable_ids")
async def get_retryable_record_ids(
    date: Optional[str] = None,
    include_status: Optional[str] = None,
    platform: Optional[str] = None,
):
    conn = get_db()
    cursor = conn.cursor()
    params: List[object] = []
    query = "SELECT id FROM apply_records WHERE 1=1"

    if date:
        query += " AND date(applied_at) = ?"
        params.append(date)

    if platform:
        platform_norm = (platform or "").strip().lower()
        if platform_norm == "liepin":
            query += " AND (LOWER(COALESCE(source, '')) LIKE '%liepin%' OR LOWER(COALESCE(job_url, '')) LIKE '%liepin.com%')"
        elif platform_norm == "boss":
            query += (
                " AND (LOWER(COALESCE(source, '')) LIKE '%boss%'"
                " OR LOWER(COALESCE(job_url, '')) LIKE '%zhipin.com%'"
                " OR LOWER(COALESCE(job_url, '')) LIKE '%/job_detail/%')"
            )

    if include_status:
        status_norm = (include_status or "").strip().lower()
        if status_norm == "retriable":
            placeholders = ",".join("?" for _ in RETRYABLE_RECORD_STATUSES)
            query += f" AND status IN ({placeholders})"
            params.extend(RETRYABLE_RECORD_STATUSES)
        elif status_norm in MANUAL_ACTIONABLE_RECORD_STATUSES:
            query += " AND status = ?"
            params.append(status_norm)
        else:
            conn.close()
            return {"record_ids": [], "total": 0}
    else:
        placeholders = ",".join("?" for _ in RETRYABLE_RECORD_STATUSES)
        query += f" AND status IN ({placeholders})"
        params.extend(RETRYABLE_RECORD_STATUSES)

    query += " ORDER BY applied_at DESC"
    cursor.execute(query, params)
    ids = [int(row[0]) for row in cursor.fetchall()]
    conn.close()
    return {"record_ids": ids, "total": len(ids)}


def require_idle():
    state = workspace().state
    task = state["current_task"]
    cleanup = state.get("driver_cleanup")
    if cleanup and not cleanup.done():
        raise HTTPException(409, "正在关闭上次的浏览器，请稍后重试")
    if state["task_running"] or state["checking_browser"] or (task and not task.done()):
        raise HTTPException(409, "已有任务正在处理，请结束后再试")
    if not REAL_APPLY_AVAILABLE:
        raise HTTPException(503, "投递暂不可用，请稍后重试")


def queue_task(config, batch=None, *, restart=False):
    # Reserve the workspace before yielding to another request. An explicit
    # selection always has its own batch, including when resumed after failure.
    state = workspace().state
    state.update(task_running=True, task_paused=False, waiting_for_login=False,
                 login_confirmed=False, resume_phase="starting", phase_after_login=None,
                 interrupted_task_resumable=False, manual_search_url=None, current_platform=config.platform,
                 task_phase="starting", task_message="正在恢复上次任务" if restart else "任务准备启动",
                 logs=[], last_task_config=config.model_dump(), last_batch=batch,
                 current_task_session_id=batch, last_task_success_count=0)
    state["current_task"] = asyncio.create_task(run_apply_task(config, batch))


def record_platform(row):
    from urllib.parse import urlsplit
    url = row["job_url"] or ""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    for platform, domain in (("boss", "zhipin.com"), ("liepin", "liepin.com")):
        if host == domain or host.endswith("." + domain):
            return platform
    return None


def process_selection(payload, action):
    ids = list(dict.fromkeys(payload.record_ids))
    if not ids:
        raise HTTPException(400, "请先选择岗位")
    if action != "rejected":
        require_idle()
    marks = ",".join("?" for _ in ids)
    with closing(get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(f"SELECT id,status,job_url FROM apply_records WHERE id IN ({marks})", ids).fetchall()
        eligible = MANUAL_ACTIONABLE_RECORD_STATUSES if action == "retry" else ("pending",)
        if len(rows) != len(ids) or any(row["status"] not in eligible for row in rows):
            raise HTTPException(409, "岗位状态已变化，请刷新后重新选择")
        if action == "rejected":
            db.execute(f"UPDATE apply_records SET status='rejected' WHERE id IN ({marks})", ids)
            return {"success": True, "updated": len(ids), "status": action}
        platforms = {record_platform(row) for row in rows}
        if None in platforms:
            raise HTTPException(400, "有岗位缺少有效的招聘平台链接，请重新选择")
        if len(platforms) != 1 or (getattr(payload, "platform", None) and payload.platform not in platforms):
            raise HTTPException(400, "请分平台选择岗位后投递")
        platform = platforms.pop()
        cfg = load_config()
        apply = cfg["apply"]
        dry = bool(apply.get("dry_run", False))
        if payload.dry_run is not None and payload.dry_run != dry:
            raise HTTPException(409, "投递模式已变化，请重新确认")
        task = TaskConfig(keywords="", platform=platform, run_approved_only=True,
                          city=cfg["search"].get("city_name") or "北京",
                          daily_limit=int(apply.get("daily_limit", 0)), dry_run=dry,
                          min_score=int(apply.get("min_score", 55)))
        batch = "selected_" + uuid4().hex
        # Keep only the pre-send chat timeout for an explicitly approved retry.
        db.execute(f"""UPDATE apply_records SET status='approved',session_id=?,
                    error_message=CASE WHEN status IN ('failed','approved') AND error_message=?
                                      THEN error_message ELSE NULL END
                    WHERE id IN ({marks})""", [batch, CHAT_NOT_READY, *ids])
    queue_task(task, batch)
    label = "模拟投递" if dry else "投递"
    return {"success": True, "updated": len(ids), "status": "approved", "platform": platform,
            "auto_apply_started": True, "message": f"已开始{label} {len(ids)} 条岗位，可在工作台查看进度"}


@app.post("/api/records/{record_id}/confirm-delivery")
async def confirm_delivery(record_id: int):
    # This action never queues work or changes the original application time.
    with closing(get_db()) as db, db:
        changed = db.execute("""UPDATE apply_records SET status='success', error_message=NULL
                                WHERE id=? AND status='unconfirmed'""", (record_id,))
        if not changed.rowcount:
            raise HTTPException(409, "岗位状态已变化，请刷新后重新选择")
    await publish_stats_update()
    await broadcast_log("投递", "已根据你的核实更新 1 条投递记录，未重复发送。", "success")
    return {"success": True}


@app.post("/api/records/retry")
async def retry_records(payload: RetryRecordsPayload):
    result = process_selection(payload, "retry")
    await publish_stats_update()
    return result


@app.get("/api/review/pending")
async def get_pending_review_jobs(limit: Optional[int] = None, scope: str = "all"):
    conn = get_db()
    cursor = conn.cursor()
    scope = (scope or "latest").strip().lower()

    if scope == "all":
        params: List[object] = []
        query = """
            SELECT * FROM apply_records
            WHERE status = 'pending'
            ORDER BY COALESCE(score, 0) DESC, applied_at DESC
        """
        if limit is not None and limit > 0:
            query += " LIMIT ?"
            params.append(limit)
        cursor.execute(query, params)
        rows = [public_record(row) for row in cursor.fetchall()]
        conn.close()
        return {"records": rows, "total": len(rows)}

    session_id = workspace().state.get("last_review_session_id")
    if not session_id:
        cursor.execute(
            """
            SELECT session_id FROM apply_records
            WHERE status = 'pending' AND session_id IS NOT NULL AND session_id != ''
            ORDER BY applied_at DESC
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        session_id = row[0] if row else None

    if not session_id:
        conn.close()
        return {"records": [], "total": 0}

    params = [session_id]
    query = """
        SELECT * FROM apply_records
        WHERE status = 'pending' AND session_id = ?
        ORDER BY COALESCE(score, 0) DESC, applied_at DESC
    """
    if limit is not None and limit > 0:
        query += " LIMIT ?"
        params.append(limit)
    cursor.execute(query, params)
    rows = [public_record(row) for row in cursor.fetchall()]
    conn.close()
    return {"records": rows, "total": len(rows)}


@app.post("/api/review/decision")
async def decide_review_jobs(payload: ReviewDecisionPayload):
    if payload.decision not in ("approved", "rejected"):
        raise HTTPException(400, "请选择通过或忽略")
    result = process_selection(payload, payload.decision)
    if payload.decision == "rejected" and workspace().state["task_phase"] == "review_pending":
        remaining = get_pending_review_count()
        if remaining:
            await set_task_phase("review_pending", f"还有 {remaining} 个岗位待确认")
        else:
            await set_task_phase("completed", "已处理全部待确认岗位")
    else:
        await publish_stats_update()
    return result


@app.get("/api/charts/daily")
async def get_daily_chart(days: int = 7):
    days = max(1, min(days, 30))
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT date(applied_at) as date, COUNT(*) as count
        FROM apply_records
        WHERE applied_at >= ?
        AND status = 'success'
        GROUP BY date(applied_at)
        ORDER BY date
    """,
        (((now_shanghai() - timedelta(days=days - 1)).strftime("%Y-%m-%d 00:00:00")),),
    )

    raw_rows = cursor.fetchall()
    conn.close()

    count_map = {row[0]: row[1] for row in raw_rows}
    today = now_shanghai().date()
    result = []
    for offset in range(days - 1, -1, -1):
        d = today - timedelta(days=offset)
        ds = d.strftime("%Y-%m-%d")
        result.append({"date": ds, "count": int(count_map.get(ds, 0))})

    return result


@app.get("/api/charts/companies")
async def get_top_companies(limit: int = 10):
    limit = max(1, min(limit, 100))
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT company, COUNT(*) as count
        FROM apply_records
        WHERE status = 'success'
        GROUP BY company
        ORDER BY count DESC
        LIMIT ?
    """,
        (limit,),
    )

    result = [{"company": row[0], "count": row[1]} for row in cursor.fetchall()]
    conn.close()

    return result


def validate_task(config):
    if config.platform not in ("boss", "liepin"):
        raise HTTPException(400, "请选择招聘平台")
    cfg = ensure_apply_defaults(load_config())
    if not config.run_approved_only:
        if config.job_preset_id:
            preset = next((p for p in cfg["search"]["job_presets"] if p["id"] == config.job_preset_id), None)
            if not preset or preset["keywords"] != config.keywords or preset["city_name"] != config.city:
                raise HTTPException(409, "岗位配置已变化，请刷新后重新选择")
        if not parse_keywords(config.keywords):
            raise HTTPException(400, "请先添加岗位和搜索关键词")
        review = needs_review(cfg, config.platform)
        if config.review_first is not None and config.review_first != review:
            raise HTTPException(409, "投递方式已变化，请刷新后重新确认")
        config.review_first = review
    config.dry_run = config.dry_run or bool(cfg["apply"].get("dry_run", False))


def needs_review(cfg, platform):
    return bool(cfg["apply"].get("require_confirmation", True) or
                (platform == "boss" and cfg["search"].get("boss_review_first", True)))


@app.post("/api/task/start")
async def start_task(config: TaskConfig):
    require_idle()
    if config.run_approved_only:
        raise HTTPException(400, "请在投递记录中勾选待投递岗位")
    validate_task(config)
    queue_task(config)
    await publish_stats_update()
    return {"success": True, "message": "任务已启动"}


@app.post("/api/task/restart-last")
async def restart_last_task():
    require_idle()
    state = workspace().state
    if not state["interrupted_task_resumable"] or not state["last_task_config"]:
        raise HTTPException(409, "没有可恢复的中断任务")
    config = TaskConfig(**state["last_task_config"])
    validate_task(config)
    if config.run_approved_only and not get_records_by_session_and_status(state.get("last_batch"), "approved", 1):
        state["interrupted_task_resumable"] = False
        await publish_stats_update()
        raise HTTPException(409, "上次选择的岗位已处理，请查看投递记录")
    queue_task(config, state.get("last_batch"), restart=True)
    await publish_stats_update()
    return {"success": True, "message": "正在恢复上次中断任务"}


@app.post("/api/task/pause")
async def pause_task():
    if not workspace().state["task_running"]:
        return {"success": False, "message": "没有运行中的任务"}

    if workspace().state["waiting_for_login"]:
        return {"success": False, "message": "请先完成登录，或停止当前任务"}
    workspace().state["task_paused"] = True
    current_phase = str(workspace().state.get("task_phase") or "").strip() or "running"
    if current_phase not in {"paused", "waiting_login", "stopped", "completed", "idle"}:
        workspace().state["resume_phase"] = current_phase
    await set_task_phase("paused", "任务已暂停")
    await broadcast_log("系统", "任务已暂停")
    return {"success": True, "message": "任务已暂停"}


@app.post("/api/task/resume")
async def resume_task():
    if not workspace().state["task_running"] or not workspace().state["task_paused"]:
        return {"success": False, "message": "没有可恢复的任务"}

    workspace().state["task_paused"] = False
    restore_phase = str(workspace().state.get("resume_phase") or "").strip() or "running"
    await set_task_phase(restore_phase, "任务已恢复")
    await broadcast_log("系统", "任务已恢复")
    return {"success": True, "message": "任务已恢复"}


@app.post("/api/task/stop")
async def stop_task():
    had_running_task = bool(
        workspace().state.get("task_running")
        or workspace().state.get("task_paused")
        or workspace().state.get("waiting_for_login")
        or workspace().state.get("current_task")
        or workspace().state.get("current_browser")
        or workspace().state.get("current_applier")
    )
    workspace().state["task_phase"] = "stopped"

    workspace().state["task_running"] = False
    workspace().state["task_paused"] = False
    workspace().state["waiting_for_login"] = False
    workspace().state["login_confirmed"] = False
    workspace().state["resume_phase"] = "idle"
    workspace().state["phase_after_login"] = None
    workspace().state["manual_search_url"] = None
    workspace().state["interrupted_task_resumable"] = False

    if workspace().state.get("current_applier"):
        try:
            workspace().state["current_applier"].stop()
        except Exception:
            pass
        finally:
            workspace().state["current_applier"] = None

    if workspace().state.get("current_browser"):
        try:
            workspace().state["current_browser"].close()
        except Exception:
            pass
        finally:
            workspace().state["current_browser"] = None

    task = workspace().state.get("current_task")
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if workspace().state["current_task"] is task:
            workspace().state["current_task"] = None

    await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))
    await set_task_phase("stopped", "任务已停止")
    await broadcast_log("系统", "任务已停止")
    return {
        "success": True,
        "message": "任务已停止" if had_running_task else "已执行停止清理",
    }


@app.get("/api/task/status")
async def get_task_status():
    return {
        "running": workspace().state["task_running"],
        "paused": workspace().state["task_paused"],
        "logs": workspace().state["logs"][-100:],
        "waiting_for_login": workspace().state["waiting_for_login"],
    }


@app.post("/api/task/confirm-login")
async def confirm_login():
    if not workspace().state["waiting_for_login"]:
        return {"success": False, "message": "当前不在等待登录状态"}

    workspace().state["login_confirmed"] = True
    workspace().state["waiting_for_login"] = False
    restore_phase = (
        str(workspace().state.get("phase_after_login") or "").strip()
        or str(workspace().state.get("resume_phase") or "").strip()
        or "running"
    )
    await set_task_phase(restore_phase, "登录已确认，任务继续执行")
    await broadcast_log("系统", "用户已确认登录成功")
    return {"success": True, "message": "登录已确认"}


async def publish_stats_update():
    workspace().state["stats"] = build_runtime_stats()
    await workspace().manager.broadcast(
        json.dumps({"type": "stats_update", "data": workspace().state["stats"]})
    )


async def set_task_phase(
    phase: str, message: Optional[str] = None, platform: Optional[str] = None
):
    workspace().state["task_phase"] = phase
    if phase not in {"paused", "waiting_login"}:
        workspace().state["resume_phase"] = phase
    if message is not None:
        workspace().state["task_message"] = message
    if platform:
        workspace().state["current_platform"] = platform
    await publish_stats_update()


async def broadcast_log(source: str, message: str, level: str = "info"):
    log_entry = {
        "time": format_shanghai(pattern="%H:%M:%S"),
        "source": source,
        "message": message,
        "level": level,
    }
    workspace().state["logs"].append(log_entry)

    if len(workspace().state["logs"]) > 1000:
        workspace().state["logs"] = workspace().state["logs"][-500:]

    await workspace().manager.broadcast(json.dumps({"type": "log", "data": log_entry}))


def is_security_verification_reason(reason: str) -> bool:
    text = str(reason or "").strip()
    return any(
        marker in text
        for marker in (
            "安全验证",
            "短信验证",
            "验证码",
            "行为验证",
            "verifysms",
            "safe.liepin.com",
            "security.html",
            "verify.html",
            "_security_check=",
            "403.html",
            "限制访问",
            "账户存在异常行为",
            "已暂时被禁止使用",
        )
    )


PLATFORM_LABELS = {"liepin": "LP", "boss": "BS"}


def get_platform_apply_policy(full_config: dict, platform: str) -> dict:
    apply_cfg = full_config.get("apply", {})
    if platform == "boss":
        delay_cfg = apply_cfg.get("boss_delay_between", {})
        delay_min = max(1, int(delay_cfg.get("min", 90) or 90))
        delay_max = max(delay_min, int(delay_cfg.get("max", 180) or 180))
        platform_limit = max(1, int(apply_cfg.get("boss_daily_limit", 30) or 30))
        user_limit = int(apply_cfg.get("daily_limit", 0) or 0)
        return {
            "platform": "boss",
            "label": PLATFORM_LABELS["boss"],
            "daily_limit": min(platform_limit, user_limit) if user_limit > 0 else platform_limit,
            "hourly_limit": max(
                1, int(apply_cfg.get("boss_hourly_limit", 10) or 10)
            ),
            "batch_limit": max(1, int(apply_cfg.get("boss_batch_limit", 5) or 5)),
            "delay_min": delay_min,
            "delay_max": delay_max,
            "max_consecutive_failures": max(
                1, int(apply_cfg.get("boss_max_consecutive_failures", 2) or 2)
            ),
        }

    delay_cfg = apply_cfg.get("delay_between", {})
    delay_min = max(1, int(delay_cfg.get("min", 60) or 60))
    delay_max = max(delay_min, int(delay_cfg.get("max", 120) or 120))
    return {
        "platform": "liepin",
        "label": PLATFORM_LABELS["liepin"],
        "daily_limit": max(1, int(apply_cfg.get("daily_limit", 50) or 50)),
        "hourly_limit": max(1, int(apply_cfg.get("hourly_limit", 4) or 4)),
        "batch_limit": max(1, int(apply_cfg.get("liepin_batch_limit", 4) or 4)),
        "delay_min": delay_min,
        "delay_max": delay_max,
        "max_consecutive_failures": max(
            1, int(apply_cfg.get("liepin_max_consecutive_failures", 2) or 2)
        ),
    }


def get_platform_successful_apply_count_since(platform: str, start_at: str) -> int:
    conn = get_db()
    cursor = conn.cursor()
    domain = "liepin.com" if platform == "liepin" else "zhipin.com"
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM apply_records
        WHERE status IN ('success','unconfirmed') AND applied_at >= ?
          AND (
            LOWER(COALESCE(source, '')) LIKE ?
            OR LOWER(COALESCE(job_url, '')) LIKE ?
          )
        """,
        (start_at, f"%{platform}%", f"%{domain}%"),
    )
    count = int(cursor.fetchone()[0] or 0)
    conn.close()
    return count


def get_platform_apply_gate(policy: dict, batch_processed: int) -> tuple[bool, str]:
    if batch_processed >= policy["batch_limit"]:
        return False, f"本批已达到 {policy['batch_limit']} 个岗位，剩余岗位保留到下批"

    today_start = format_shanghai(pattern="%Y-%m-%d 00:00:00")
    if (
        get_platform_successful_apply_count_since(policy["platform"], today_start)
        >= policy["daily_limit"]
    ):
        return False, f"今日已达到 {policy['daily_limit']} 个岗位上限"

    hour_start = format_shanghai(now_shanghai() - timedelta(hours=1))
    if (
        get_platform_successful_apply_count_since(policy["platform"], hour_start)
        >= policy["hourly_limit"]
    ):
        return False, f"最近一小时已达到 {policy['hourly_limit']} 个岗位上限"

    return True, ""


async def wait_for_next_platform_apply(policy: dict) -> bool:
    wait_seconds = random.uniform(policy["delay_min"], policy["delay_max"])
    await broadcast_log(
        "系统",
        f"{policy['label']} 将在 {wait_seconds:.0f} 秒后处理下一个岗位",
    )
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while asyncio.get_running_loop().time() < deadline:
        if not workspace().state["task_running"]:
            return False
        await asyncio.sleep(
            min(1.0, deadline - asyncio.get_running_loop().time())
        )
    return True


async def stop_platform_task_for_security(platform: str, reason: str):
    platform_name = PLATFORM_LABELS[platform]
    batch = workspace().state.get("last_batch")
    resumable = not batch or bool(get_records_by_session_and_status(batch, "approved", 1))
    workspace().state["interrupted_task_resumable"] = resumable
    next_step = "恢复任务" if resumable else "到投递记录中重试"
    message = f"{platform_name} 要求安全验证，请在浏览器中完成验证后{next_step}"
    await set_task_phase("interrupted", message, platform)
    await broadcast_log("系统", message, "error")


def make_progress_callback(loop: asyncio.AbstractEventLoop, source: str = "投递"):
    # Only map product milestones. Worker messages can contain URLs, page
    # fragments, internal details, and text from a third-party website.
    milestones = {
        "检测到安全验证页": "请在招聘平台完成安全验证",
        "准备打开职位详情页": "正在查看岗位详情",
        "等待聊天窗口出现": "正在核对聊天窗口和职位",
        "正在检查猎聘聊天窗口中的简历投递入口": "正在检查简历投递入口",
        "准备发送招呼语": "正在发送招呼语",
        "准备发送简历": "正在发送简历",
        "正在核对简历发送结果": "正在核对简历发送结果",
        "准备在聊天窗口中发送简历": "正在发送简历",
        "准备先选择并发送简历": "正在发送简历",
    }
    owner = workspace().state["current_task"]

    def callback(message: str):
        public = next((text for marker, text in milestones.items() if marker in message), None)
        if public:
            async def publish():
                state = workspace().state
                if state["task_running"] and state["current_task"] is owner:
                    await broadcast_log(source, public)

            loop.call_soon_threadsafe(asyncio.create_task, publish())

    return callback


async def run_apply_job_with_heartbeat(applier, job: dict, company: str, title: str):
    # A task may have been searching or waiting for login when the user
    # switched to simulation, before its worker had even been created.
    task_config = workspace().state.get("last_task_config") or {}
    if task_config.get("dry_run") or load_config()["apply"].get("dry_run"):
        task_config["dry_run"] = True
        applier.dry_run = True
    task = asyncio.create_task(asyncio.to_thread(applier.apply_job, job))
    heartbeat_seconds = 30
    start = asyncio.get_running_loop().time()

    while True:
        try:
            return await asyncio.wait_for(
                asyncio.shield(task), timeout=heartbeat_seconds
            )
        except asyncio.TimeoutError:
            if task.done():
                return await task
            elapsed = int(asyncio.get_running_loop().time() - start)
            await broadcast_log(
                "投递",
                f"正在处理{job_label(company, title)}，已等待 {elapsed} 秒",
                "warning",
            )


def get_apply_failure_reason(applier) -> str:
    reason = (getattr(applier, "last_failure_reason", "") or "").strip()
    return reason or "投递动作执行失败"


def get_apply_skip_reason(applier) -> str:
    reason = (getattr(applier, "last_skip_reason", "") or "").strip()
    return reason or "未记录具体跳过原因"


def delivery_failure_message(platform, company, title, reason):
    hint = DELIVERY_HINTS.get(reason) if platform == "liepin" else None
    return f"投递未完成 {job_label(company, title)}。{hint or '请核对平台状态后再重试。'}"


def job_label(company, title) -> str:
    label = f"{company} · {title}"
    if len(label) > 100 or re.search(r"[:/<>\n\r{}]|www\.", label, re.I):
        return "当前岗位"
    return label


async def report_skipped_job(company, title, status, reason):
    label = job_label(company, title)
    if status == "dry_run":
        await broadcast_log("投递", f"已模拟投递 {label}，未发送消息", "info")
        return
    if "已投递" in reason or "成功投递" in reason:
        suffix = "，已投递过"
    elif "会话中已有简历记录" in reason:
        suffix = "，请在 LP 核对已有的简历记录"
    elif "沟通" in reason:
        suffix = "，请在平台查看沟通记录"
    elif "停招" in reason or "下线" in reason:
        suffix = "，岗位已停止招聘"
    else:
        suffix = ""
    await broadcast_log("投递", f"已跳过 {label}{suffix}", "warning")


def validate_record_against_runtime_filters(
    full_config: dict,
    row: dict,
    min_score: int = 0,
) -> tuple[bool, str]:
    fields = json.loads(row.get("match_input") or "{}")
    job = {
        "title": row.get("job_title") or "",
        "company": row.get("company") or "",
        "salary": row.get("salary") or "",
        "location": row.get("location") or "",
        "description": fields.get("description", ""),
        "education": fields.get("education", ""),
        "experience": fields.get("experience", ""),
        "score": row.get("score") or 0,
    }
    job_filter = JobFilter(full_config)
    if row.get("target_city"):
        job_filter.target_city = row["target_city"]
    is_valid, reason = job_filter.is_valid_job(job)
    if not is_valid:
        return False, reason

    try:
        score = float(row.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    threshold = max(0, int(min_score or 0))
    if threshold > 0 and score < threshold:
        return False, f"分数低于阈值: {score:.1f} < {threshold}"

    return True, "符合当前投递筛选规则"


async def start_browser(config, *, public_search=False):
    if public_search:
        # Search public listings in a temporary profile. Never copy or save
        # the user's signed-in browser state in the search session.
        config = public_search_config(config)
        await broadcast_log("系统", "正在准备搜索公开职位")
    elif config.get("browser", {}).get("headless"):
        await broadcast_log("系统", "正在后台准备投递")
    else:
        await broadcast_log("系统", "正在打开浏览器，请稍候")
    browser = Browser(config)
    state = workspace().state
    # Cancelling a coroutine cannot stop an in-flight WebDriver startup.
    # Keep this account busy until the background thread releases its profile.
    worker = asyncio.create_task(asyncio.to_thread(browser.init_driver))
    try:
        await asyncio.wait_for(asyncio.shield(worker), timeout=180)
    except (Exception, asyncio.CancelledError):
        async def release_late_driver():
            try:
                await worker
            except Exception:
                logger.exception("浏览器启动失败")
            finally:
                await asyncio.to_thread(browser.close)

        state["driver_cleanup"] = asyncio.create_task(release_late_driver())
        raise
    state["current_browser"] = browser
    if not public_search and not config.get("browser", {}).get("headless"):
        await broadcast_log("系统", "浏览器已打开")
    return browser


async def run_apply_task(config: TaskConfig, batch=None):
    if not REAL_APPLY_AVAILABLE:
        await broadcast_log("错误", "暂时无法投递，请稍后再试", "error")
        workspace().state["task_running"] = False
        return

    async def run_real_apply():
        interrupted_reason: Optional[str] = None
        try:
            platform = (config.platform or "boss").strip().lower()
            if platform not in {"boss", "liepin"}:
                platform = "boss"
            platform_name = PLATFORM_LABELS[platform]
            boss_home_url = "https://www.zhipin.com/"

            outcomes = dict(success=0, dry_run=0, unconfirmed=0, failed=0, skipped=0)

            async def record_unconfirmed(record_id, applier, company, title):
                reason = get_apply_failure_reason(applier)
                update_apply_record_status(record_id, "unconfirmed", reason)
                await broadcast_log("投递", f"待核实 {job_label(company, title)}。请在 LP 核对投递记录，系统不会重复发送。", "warning")

            async def finish_delivery():
                pending = get_pending_review_count()
                labels = {"success": "已投递", "dry_run": "已模拟", "failed": "失败", "unconfirmed": "待核实", "skipped": "已跳过"}
                parts = [f"{labels[key]} {count} 个" for key, count in outcomes.items() if count]
                if pending:
                    parts.append(f"待确认 {pending} 个")
                summary = "，".join(parts) or "没有需要继续处理的岗位"
                await set_task_phase("review_pending" if pending else "completed", summary, platform)
                await broadcast_log("投递", summary, "warning" if outcomes["failed"] or outcomes["unconfirmed"] else "info")

            async def wait_for_login(applier, next_phase, login_panel_opened=False) -> bool:
                state = workspace().state
                state.update(phase_after_login=next_phase, waiting_for_login=True, login_confirmed=False)
                message = f"请在浏览器中登录 {platform_name}"
                await set_task_phase("waiting_login", message, platform)
                await broadcast_log("系统", message, "warning")
                if login_panel_opened:
                    await broadcast_log("系统", "已自动打开 BS 登录面板，请直接扫码或完成登录验证")
                hint = ("登录后将自动继续，也可点击「已登录，继续」" if platform == "liepin"
                        else "完成登录或扫码验证后，请点击「已登录，继续」")
                await broadcast_log("系统", hint, "warning")
                await workspace().manager.broadcast(
                    json.dumps({"type": "login_required", "data": {"message": message}})
                )
                try:
                    for elapsed in range(1, 301):
                        await asyncio.sleep(1)
                        if not state["task_running"]:
                            return False
                        if state["login_confirmed"]:
                            await broadcast_log("系统", "已收到手动确认登录，继续执行", "success")
                            return True
                        if platform == "liepin" and elapsed % 3 == 0:
                            if await asyncio.to_thread(applier.liepin_logged_in):
                                state["login_confirmed"] = True
                                await broadcast_log("系统", "检测到已登录，自动继续执行", "success")
                                return True
                        if elapsed % 30 == 0:
                            await broadcast_log("系统", f"等待登录中... ({elapsed}/300秒)")
                finally:
                    state["waiting_for_login"] = False
                    await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))

                await broadcast_log("系统", "登录等待超时，请重新启动任务", "warning")
                await set_task_phase("stopped", "登录等待超时，任务已停止", platform)
                return False

            async def prepare_delivery(full_config, db, url, next_phase):
                async def open_session(visible=False):
                    cfg = delivery_config(full_config, visible=visible)
                    browser = await start_browser(cfg)
                    applier = JobApplier(cfg, browser, db)
                    applier.set_progress_callback(make_progress_callback(asyncio.get_running_loop()))
                    workspace().state["current_applier"] = applier
                    return browser, applier

                await set_task_phase("authenticating", "正在检查 LP 职位和登录状态", platform)
                browser, applier = await open_session()
                if config.dry_run or await asyncio.to_thread(applier.prepare_liepin_job, url):
                    return browser, applier

                # Only a confirmed sign-out needs a foreground window. Release
                # the profile before changing modes, even on manual confirmation.
                await asyncio.to_thread(browser.close)
                browser, applier = await open_session(visible=True)
                await asyncio.to_thread(browser.open_liepin_login)
                if not await wait_for_login(applier, next_phase):
                    return None
                await asyncio.to_thread(browser.close)
                browser, applier = await open_session()
                if not await asyncio.to_thread(applier.prepare_liepin_job, url):
                    raise LiepinDeliveryPaused(LiepinDeliveryPaused.LOGIN)
                return browser, applier

            async def apply_approved_records(full_config: dict, rows: List[dict]):
                if not rows:
                    return

                valid_rows: List[dict] = []
                skipped_count = 0
                for row in rows:
                    rid = row.get("id")
                    title = row.get("job_title") or "未知职位"
                    company = row.get("company") or "未知公司"
                    is_valid, reason = validate_record_against_runtime_filters(
                        full_config,
                        row,
                        config.min_score,
                    )
                    if is_valid:
                        valid_rows.append(row)
                        continue

                    skipped_count += 1
                    outcomes["skipped"] += 1
                    if rid:
                        update_apply_record_status(rid, "skipped", reason)
                    await broadcast_log(
                        "投递",
                        f"已跳过 {job_label(company, title)}，不符合当前筛选条件",
                        "warning",
                    )

                if skipped_count > 0:
                    await broadcast_log(
                        "系统",
                        f"已跳过 {skipped_count} 条不符合当前筛选规则的岗位",
                        "warning",
                    )

                rows = valid_rows
                if not rows:
                    await set_task_phase(
                        "completed", "所选岗位均不符合筛选条件，请检查设置", platform
                    )
                    await broadcast_log("系统", "没有可继续投递的已确认岗位", "warning")
                    return

                await set_task_phase(
                    "applying_approved",
                    f"正在投递已确认岗位（共 {len(rows)} 条）",
                    platform,
                )
                active_session = next(
                    (row.get("session_id") for row in rows if row.get("session_id")),
                    None,
                )
                if active_session:
                    workspace().state["current_task_session_id"] = active_session
                await broadcast_log(
                    "系统",
                    f"开始投递已通过岗位，共 {len(rows)} 条（平台: {platform_name}）",
                )
                # For approved queue, we already have human confirmation.
                full_config["apply"]["require_confirmation"] = False
                full_config["apply"]["dry_run"] = config.dry_run
                if int(config.daily_limit or 0) > 0:
                    full_config["apply"]["daily_limit"] = config.daily_limit
                full_config["apply"]["min_score"] = config.min_score

                db = Database(str(workspace().jobs))
                if platform == "liepin":
                    session = await prepare_delivery(
                        full_config, db, rows[0].get("job_url"), "applying_approved"
                    )
                    if not session:
                        return
                    browser, applier = session
                    await set_task_phase("applying_approved", "正在处理已确认岗位", platform)
                else:
                    browser = await start_browser(full_config)

                    try:
                        if browser.is_session_alive():
                            browser.driver.maximize_window()
                    except Exception as e:
                        logger.warning("窗口最大化失败: {}", e)
                        if not browser.is_session_alive():
                            await broadcast_log(
                                "系统", "浏览器窗口已关闭，请勿手动关闭浏览器窗口", "error"
                            )
                            browser.close()
                            workspace().state["task_running"] = False
                            return

                    applier = JobApplier(full_config, browser, db)
                    applier.set_progress_callback(
                        make_progress_callback(asyncio.get_running_loop())
                    )
                    workspace().state["current_applier"] = applier

                    if boss_attach_existing_mode:
                        await broadcast_log(
                            "系统",
                            "正在打开招聘平台",
                        )
                    else:
                        await broadcast_log("系统", f"正在打开 {platform_name}...")

                    if not browser.is_session_alive():
                        await broadcast_log(
                            "系统", "浏览器会话已失效，请重新启动任务", "error"
                        )
                        browser.close()
                        workspace().state["task_running"] = False
                        return

                    if not boss_attach_existing_mode:
                        await asyncio.to_thread(browser.open_url, boss_home_url)
                        await asyncio.sleep(4)

                platform_policy = get_platform_apply_policy(full_config, platform)
                batch_processed = 0
                consecutive_failures = 0
                batch_stop_reason = ""
                security_stop = False

                for index, rec in enumerate(rows):
                    if not workspace().state["task_running"]:
                        break
                    while workspace().state["task_paused"]:
                        await asyncio.sleep(1)
                        if not workspace().state["task_running"]:
                            break

                    if platform_policy:
                        can_apply, gate_reason = get_platform_apply_gate(
                            platform_policy, batch_processed
                        )
                        if not can_apply:
                            batch_stop_reason = gate_reason
                            break

                    rid = rec.get("id")
                    title = rec.get("job_title") or "未知职位"
                    company = rec.get("company") or "未知公司"
                    job_url = rec.get("job_url") or ""

                    if not job_url:
                        outcomes["failed"] += 1
                        update_apply_record_status(
                            rid, "failed", "缺少 job_url，无法执行自动投递"
                        )
                        await broadcast_log(
                            "投递",
                            f"投递失败 {job_label(company, title)}：缺少职位链接",
                            "error",
                        )
                        continue

                    job = {
                        "job_id": extract_job_id_from_url(job_url),
                        "title": title,
                        "company": company,
                        "salary": rec.get("salary"),
                        "location": rec.get("location"),
                        "score": rec.get("score"),
                        "url": job_url,
                        "_ai_message": rec.get("message") or "",
                        "_retry_liepin_chat": platform == "liepin" and rec.get("error_message") == CHAT_NOT_READY,
                    }

                    await broadcast_log("投递", f"正在处理 {job_label(company, title)}")
                    status = await run_apply_job_with_heartbeat(
                        applier, job, company, title
                    )
                    batch_processed += 1
                    outcomes[status if status in outcomes else "failed"] += 1
                    if status == "success":
                        consecutive_failures = 0
                        workspace().state["last_task_success_count"] = (
                            int(workspace().state.get("last_task_success_count") or 0) + 1
                        )
                        update_apply_record_status(rid, "success")
                        await broadcast_log(
                            "投递", f"已成功投递 {job_label(company, title)}", "success"
                        )
                    elif status == "unconfirmed":
                        await record_unconfirmed(rid, applier, company, title)
                    elif status in {"skipped", "dry_run"}:
                        skip_reason = (
                            get_apply_skip_reason(applier)
                            if status == "skipped"
                            else "模拟投递"
                        )
                        update_apply_record_status(
                            rid, status, skip_reason if status == "skipped" else None
                        )
                        await report_skipped_job(company, title, status, skip_reason)
                    else:
                        failure_reason = get_apply_failure_reason(applier)
                        update_apply_record_status(rid, "failed", failure_reason)
                        await broadcast_log(
                            "投递",
                            delivery_failure_message(platform, company, title, failure_reason),
                            "error",
                        )
                        consecutive_failures += 1
                        if platform_policy and is_security_verification_reason(
                            failure_reason
                        ):
                            batch_stop_reason = failure_reason
                            security_stop = True
                            break
                        if (
                            platform_policy
                            and consecutive_failures
                            >= platform_policy["max_consecutive_failures"]
                        ):
                            batch_stop_reason = (
                                f"连续失败 {consecutive_failures} 次，已停止当前批次"
                            )
                            break

                    await publish_stats_update()
                    if platform_policy and index + 1 < len(rows):
                        can_continue, gate_reason = get_platform_apply_gate(
                            platform_policy, batch_processed
                        )
                        if not can_continue:
                            batch_stop_reason = gate_reason
                            break
                        if not await wait_for_next_platform_apply(platform_policy):
                            break

                browser.close()
                if batch_stop_reason:
                    if security_stop:
                        await stop_platform_task_for_security(platform, batch_stop_reason)
                    else:
                        await set_task_phase("completed", batch_stop_reason, platform)
                        await broadcast_log("系统", batch_stop_reason, "warning")
                    return
                await finish_delivery()

            task_label = (
                "已确认岗位投递任务" if config.run_approved_only else
                "岗位搜索任务" if config.review_first else "搜索并投递任务"
            )
            await set_task_phase(
                "starting",
                f"开始执行{task_label}",
                platform,
            )
            await broadcast_log("系统", f"开始执行{task_label}，平台: {platform_name}")
            if config.dry_run:
                await broadcast_log(
                    "系统", "模拟投递不会发送消息或简历", "warning"
                )

            full_config = load_config()
            full_config["apply"]["dry_run"] = config.dry_run
            if int(config.daily_limit or 0) > 0:
                full_config["apply"]["daily_limit"] = config.daily_limit
            full_config["apply"]["min_score"] = config.min_score
            full_config["apply"]["require_confirmation"] = bool(config.review_first)
            job_preset_id = str(config.job_preset_id or "").strip()
            selected_preset = None
            if job_preset_id:
                for preset in full_config.get("search", {}).get("job_presets", []):
                    if str(preset.get("id") or "").strip() == job_preset_id:
                        selected_preset = preset
                        break

            preset_keywords = ""
            if selected_preset:
                preset_keywords = str(selected_preset.get("keywords") or "").strip()
            selected_city = str(
                (selected_preset or {}).get("city_name") or config.city or "北京"
            ).strip() or "北京"

            search_keywords = parse_keywords(preset_keywords or config.keywords)
            if not search_keywords:
                if not config.run_approved_only:
                    raise ValueError("请先配置岗位")
                search_keywords = [""]
            full_config["search"]["match_keywords"] = search_keywords
            full_config["search"]["keywords"] = search_keywords[0]
            if selected_preset:
                full_config["search"]["default_job_preset_id"] = str(
                    selected_preset.get("id") or ""
                )
            full_config["search"]["city"] = selected_city
            full_config["search"]["city_name"] = selected_city
            full_config["search"]["platform"] = platform
            runtime_max_pages = max(1, int(config.max_pages or 1))
            if platform == "boss":
                runtime_max_pages = min(
                    runtime_max_pages,
                    max(
                        1,
                        int(
                            full_config.get("search", {}).get(
                                "boss_max_pages_per_run", 3
                            )
                            or 3
                        ),
                    ),
                )
            full_config["search"]["max_pages"] = runtime_max_pages
            salary_min = max(0, int(config.salary_min or 0))
            salary_max = max(0, int(config.salary_max or 0))
            salary_cfg = full_config.setdefault("filter", {}).setdefault(
                "salary_range", {}
            )
            if salary_min > 0:
                salary_cfg["min"] = salary_min
            if salary_max > 0:
                salary_cfg["max"] = max(salary_max, salary_min)
            # Keep a dedicated persistent browser profile for each platform.
            browser_cfg = full_config.setdefault("browser", {})
            if platform == "boss":
                configure_boss_chrome_session(full_config)
            elif platform == "liepin":
                browser_cfg["browser_type"] = "chrome"
                browser_cfg["use_existing_browser"] = False
                browser_cfg["user_data_dir"] = str(workspace().root / "chrome_profile")
            boss_attach_existing_mode = platform == "boss" and bool(
                browser_cfg.get("use_existing_browser", False)
            )
            require_confirmation = bool(
                full_config.get("apply", {}).get("require_confirmation", True)
            )
            boss_http_stable_mode = bool(
                full_config.get("search", {}).get("boss_http_stable_mode", False)
            )

            if config.run_approved_only:
                approved_rows = get_records_by_session_and_status(batch, "approved")
                approved_rows = [row for row in approved_rows if record_platform(row) == platform]
                if approved_rows:
                    await broadcast_log(
                        "系统",
                        f"检测到已确认岗位 {len(approved_rows)} 条，直接开始投递，不再重新搜索职位",
                        "info",
                    )
                    await apply_approved_records(full_config, approved_rows)
                    return
                await broadcast_log(
                    "系统", "未找到已通过岗位，本次自动投递已结束", "warning"
                )
                workspace().state["interrupted_task_resumable"] = False
                await set_task_phase("completed", "未找到可投递的已确认岗位", platform)
                return

            review_session_id = (
                f"review_{format_shanghai(pattern='%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
            )
            workspace().state["last_review_session_id"] = review_session_id
            workspace().state["current_task_session_id"] = review_session_id
            pending_seen_keys = set()
            pending_saved_total = 0

            async def stage_pending_jobs(page_jobs: List[dict], page: int):
                nonlocal pending_saved_total
                if not page_jobs:
                    return
                filtered_page_jobs = await asyncio.to_thread(
                    job_filter.filter_jobs, page_jobs
                )
                if not filtered_page_jobs:
                    await broadcast_log(
                        "筛选",
                        f"第 {page} 页没有符合筛选条件的岗位",
                        "warning",
                    )
                    return
                page_queue = await asyncio.to_thread(
                    applier.prepare_apply_queue, filtered_page_jobs, None
                )
                new_records = []
                for job in page_queue:
                    keys = job_dedupe_keys(job)
                    if not keys or any(key in pending_seen_keys for key in keys):
                        continue
                    pending_seen_keys.update(keys)
                    new_records.append(
                        {
                            "job_title": job.get("title") or job.get("job_title"),
                            "company": job.get("company"),
                            "salary": job.get("salary"),
                            "location": job.get("location"),
                            "score": job.get("score", 0),
                            "match_input": job.get("match_input"),
                            "match_result": job.get("match_result"),
                            "status": "pending",
                            "message": job.get("_ai_message", ""),
                            "job_url": job.get("url"),
                        }
                    )
                if not new_records:
                    return
                saved_now = save_apply_records(
                    new_records,
                    session_id=review_session_id,
                    source=f"crawler_{platform}", target_city=selected_city,
                )
                pending_saved_total += saved_now
                await broadcast_log(
                    "筛选",
                    f"第 {page} 页新增 {saved_now} 个匹配岗位，累计 {pending_saved_total} 个",
                )
                if saved_now:
                    await publish_stats_update()

            async def finish_review_search():
                pending = get_pending_review_count()
                if pending:
                    text = f"本次新增 {pending_saved_total} 个岗位，共 {pending} 个待确认"
                    await set_task_phase("review_pending", text, platform)
                else:
                    text = ("已处理全部待确认岗位" if pending_saved_total else
                            "没有新增匹配的岗位，可以调整关键词或筛选条件后再试")
                    await set_task_phase("completed", text, platform)
                await broadcast_log("搜索", text, "success" if pending else "info")

            if require_confirmation and platform == "boss" and boss_http_stable_mode:
                await set_task_phase("searching", f"正在搜索 {platform_name} 岗位", platform)
                db = Database(str(workspace().jobs))
                job_filter = JobFilter(full_config)
                applier = JobApplier(full_config, None, db)

                max_pages = int(full_config.get("search", {}).get("max_pages", 1) or 1)
                loaded_pages = 0
                for keyword_index, keyword in enumerate(search_keywords, start=1):
                    if not workspace().state["task_running"]:
                        break
                    applier.search_config["keywords"] = keyword
                    full_config["search"]["keywords"] = keyword
                    await broadcast_log(
                        "搜索",
                        f"正在搜索第 {keyword_index} 个关键词，共 {len(search_keywords)} 个",
                    )
                    for page in range(1, max_pages + 1):
                        if not workspace().state["task_running"]:
                            break

                        while workspace().state["task_paused"]:
                            await asyncio.sleep(1)
                            if not workspace().state["task_running"]:
                                return

                        await broadcast_log("搜索", f"正在搜索第 {page} 页...")
                        try:
                            jobs = await asyncio.to_thread(
                                applier.search_jobs, page, False
                            )
                            loaded_pages += 1
                        except RuntimeError as e:
                            await broadcast_log(
                                "搜索", f"第 {page} 页搜索中止，请检查登录状态", "warning"
                            )
                            if is_security_verification_reason(str(e)):
                                await stop_platform_task_for_security(platform, str(e))
                                return
                            jobs = []
                        except Exception as e:
                            await broadcast_log(
                                "搜索", f"第 {page} 页加载失败，请检查网络", "error"
                            )
                            jobs = []
                        if not jobs:
                            await broadcast_log(
                                "搜索",
                                f"第 {page} 页暂无职位",
                                "warning",
                            )
                        else:
                            await broadcast_log(
                                "搜索", f"第 {page} 页找到 {len(jobs)} 个职位"
                            )
                            await stage_pending_jobs(jobs, page)

                        if page < max_pages:
                            import random

                            page_delay_cfg = full_config.get("search", {}).get(
                                "page_delay", {}
                            )
                            page_delay = random.uniform(
                                float(page_delay_cfg.get("min", 45) or 45),
                                float(page_delay_cfg.get("max", 90) or 90),
                            )
                            await broadcast_log(
                                "系统", f"翻页前等待 {page_delay:.1f} 秒..."
                            )
                            await asyncio.sleep(page_delay)

                if not loaded_pages:
                    interrupted_reason = "未能加载招聘页面，请检查网络与登录状态后重试"
                    await broadcast_log("搜索", interrupted_reason, "error")
                    return
                await finish_review_search()
                return

            if require_confirmation:
                await broadcast_log("系统", "搜索结束后，请先确认要投递的岗位")

            try:
                browser_type = str(
                    full_config.get("browser", {}).get("browser_type") or ""
                ).strip().lower()
                browser_label = (
                    "Safari"
                    if browser_type == "safari"
                    else "Edge"
                    if browser_type == "edge"
                    else "Chrome"
                )
                browser = await start_browser(full_config, public_search=platform == "liepin")
                if platform == "boss" and browser.is_session_alive():
                    try:
                        browser.driver.maximize_window()
                    except Exception as e:
                        logger.warning("窗口最大化失败: {}", e)

            except asyncio.TimeoutError:
                interrupted_reason = f"{browser_label} 打开超时，请关闭窗口后重试"
                await broadcast_log("错误", interrupted_reason, "error")
                return
            except Exception:
                interrupted_reason = "无法启动浏览器，请关闭求职窗口后重试"
                await broadcast_log("错误", interrupted_reason, "error")
                logger.exception("浏览器启动失败")
                return

            db = Database(str(workspace().jobs))
            job_filter = JobFilter(full_config)
            applier = JobApplier(full_config, browser, db)
            applier.set_progress_callback(
                make_progress_callback(asyncio.get_running_loop())
            )
            workspace().state["current_applier"] = applier

            if platform == "boss":
                if boss_attach_existing_mode:
                    await broadcast_log(
                        "系统",
                        "请在已打开的浏览器窗口中完成登录",
                    )
                else:
                    await broadcast_log("系统", f"正在打开 {platform_name} 登录页面...")
                await set_task_phase(
                    "authenticating", f"正在准备登录 {platform_name}", platform
                )

            if not browser.is_session_alive():
                await broadcast_log("系统", "浏览器会话已失效，请重新启动任务", "error")
                try:
                    browser.close()
                except:
                    pass
                workspace().state["task_running"] = False
                return

            def open_boss_login_panel() -> bool:
                if platform != "boss":
                    return False
                if boss_attach_existing_mode:
                    return False
                browser_type = str(
                    full_config.get("browser", {}).get("browser_type") or ""
                ).strip().lower()
                if browser_type not in {"safari", "edge", "chrome"} or not browser.is_session_alive():
                    return False
                login_panel_markers = [
                    "qrcode-login",
                    "login-dialog",
                    "login-box",
                    "login-container",
                    "扫码登录",
                    "二维码登录",
                ]
                qr_tab_texts = ["扫码登录", "二维码登录", "扫码", "二维码"]

                def page_text() -> str:
                    try:
                        return (
                            browser.execute_script(
                                "return document.body ? (document.body.innerText || '') : '';"
                            )
                            or ""
                        )
                    except Exception:
                        return ""

                def panel_is_open() -> bool:
                    try:
                        source = (browser.get_page_source() or "").lower()
                    except Exception:
                        source = ""
                    text = page_text()
                    return any(marker.lower() in source for marker in login_panel_markers) or any(
                        marker in text for marker in ["扫码登录", "二维码登录", "请输入手机号", "短信验证码"]
                    )

                def click_by_xpath(xpath: str) -> bool:
                    try:
                        elements = browser.find_elements_safe(By.XPATH, xpath)
                    except Exception:
                        elements = []
                    for element in elements:
                        try:
                            if not element.is_displayed():
                                continue
                        except Exception:
                            continue
                        try:
                            browser.human_click(element)
                            return True
                        except Exception:
                            try:
                                browser.execute_script("arguments[0].click();", element)
                                return True
                            except Exception:
                                continue
                    return False

                def click_login_trigger() -> bool:
                    xpaths = [
                        "//*[self::a or self::button][contains(@href,'login') or contains(@href,'passport')]",
                        "//*[self::a or self::button or self::span or self::div][contains(normalize-space(.), '登录/注册')]",
                        "//*[self::a or self::button or self::span or self::div][normalize-space(.)='登录']",
                        "//*[self::a or self::button or self::span or self::div][contains(normalize-space(.), '立即登录')]",
                    ]
                    for xpath in xpaths:
                        if click_by_xpath(xpath):
                            return True
                    try:
                        return bool(
                            browser.execute_script(
                                """
                                const normalize = (value) => (value || '').replace(/\\s+/g, '').trim();
                                const selectors = [
                                  'a[href*="login"]',
                                  'a[href*="passport"]',
                                  '.btn-sign',
                                  '.btn-login',
                                  '.header-login-btn'
                                ];
                                for (const selector of selectors) {
                                  const node = document.querySelector(selector);
                                  if (node) {
                                    node.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                                    return true;
                                  }
                                }
                                const allNodes = Array.from(document.querySelectorAll('a,button,span,div'));
                                const target = allNodes.find((node) => {
                                  const text = normalize(node.innerText || node.textContent || '');
                                  return text.includes('登录/注册') || text === '登录' || text.includes('立即登录');
                                });
                                if (target) {
                                  target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                                  return true;
                                }
                                return false;
                                """
                            )
                        )
                    except Exception:
                        return False

                def click_qr_tab() -> bool:
                    for text in qr_tab_texts:
                        if click_by_xpath(
                            f"//*[self::a or self::button or self::span or self::div][contains(normalize-space(.), '{text}')]"
                        ):
                            return True
                    try:
                        return bool(
                            browser.execute_script(
                                """
                                const normalize = (value) => (value || '').replace(/\\s+/g, '').trim();
                                const allNodes = Array.from(document.querySelectorAll('a,button,span,div,li'));
                                const target = allNodes.find((node) => {
                                  const text = normalize(node.innerText || node.textContent || '');
                                  return text.includes('扫码登录') || text.includes('二维码登录') || text === '扫码' || text === '二维码';
                                });
                                if (target) {
                                  target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                                  return true;
                                }
                                return false;
                                """
                            )
                        )
                    except Exception:
                        return False

                clicked_any = False
                for _ in range(4):
                    if panel_is_open():
                        break
                    clicked_any = click_login_trigger() or clicked_any
                    time.sleep(1.0)

                if not panel_is_open():
                    return clicked_any

                click_qr_tab()
                time.sleep(0.8)
                return True

            if platform == "boss" and not boss_attach_existing_mode:
                current_url = browser.get_current_url()
                is_already_on_boss = "zhipin.com" in current_url or "boss" in current_url.lower()
                if is_already_on_boss:
                    await broadcast_log(
                        "系统",
                        "已打开招聘页面，将继续使用当前页面",
                        "info",
                    )
                else:
                    await asyncio.to_thread(browser.open_url, boss_home_url)
                    await asyncio.sleep(5)

            login_panel_opened_early = await asyncio.to_thread(open_boss_login_panel)
            if login_panel_opened_early:
                await broadcast_log(
                    "系统",
                    "已自动打开 BS 登录面板，请直接扫码或完成登录验证",
                    "info",
                )


            def detect_boss_login() -> bool:
                if not browser.is_session_alive():
                    return False
                try:
                    source = browser.driver.page_source or ""
                    source_lower = source.lower()
                except Exception:
                    source = ""
                    source_lower = ""
                try:
                    current = (browser.driver.current_url or "").lower()
                except Exception:
                    current = ""

                # BOSS login detection - be more strict
                if any(
                    token in current
                    for token in [
                        "/web/passport/",
                        "/web/common/error",
                        "/web/common/403",
                        "security.html",
                        "verify.html",
                        "_security_check=",
                    ]
                ):
                    return False

                login_box_indicators = [
                    "login-box",
                    "login-form",
                    "login-dialog",
                    "login-container",
                    "pwd-login",
                    "qrcode-login",
                    "pop-login",
                ]
                for indicator in login_box_indicators:
                    if indicator in source_lower and (
                        "登录" in source or "注册" in source
                    ):
                        return False

                avatar_indicators = [
                    ("user-avatar", "geek-avatar"),
                    (".nav-avatar", ".avatar"),
                    (".header-avatar", ".user-avatar"),
                ]
                logged_in_indicators = [
                    "nav-avatar",
                    "geek-avatar",
                    "user-nav",
                    "nav-figure",
                    "沟通过",
                    "我的在线简历",
                    "我的投递",
                ]
                has_user_element = any(
                    token in source_lower for token in logged_in_indicators
                )

                try:
                    avatar_elem = browser.driver.find_elements(
                        "css selector",
                        ".header-avatar, .user-avatar, .nav-avatar, .avatar, .geek-nav, .user-nav, .nav-figure, .nav-figure-img",
                    )
                    has_avatar_element = bool(avatar_elem)
                except Exception:
                    has_avatar_element = False

                if not has_user_element and not has_avatar_element:
                    return False

                try:
                    cookie_names = {
                        c.get("name", "") for c in browser.driver.get_cookies()
                    }
                    has_stoken = "__zp_stoken__" in cookie_names
                    has_auth = "zp_at" in cookie_names or "bst" in cookie_names
                    if has_stoken and has_auth:
                        return True
                    if has_stoken and has_avatar_element:
                        return True
                except Exception:
                    pass

                if "/web/geek/job" in current or "/web/geek/jobs" in current:
                    if ('class="job-info"' in source_lower) or (
                        "new_list_job_" in source_lower
                    ):
                        return True
                return False

            if platform == "liepin":
                await set_task_phase("searching", "正在搜索 LP 公开职位", platform)
                await broadcast_log("搜索", "正在搜索 LP 公开职位，无需登录")
            else:
                is_logged_in = await asyncio.to_thread(detect_boss_login)

                if not is_logged_in:
                    login_panel_opened = login_panel_opened_early or await asyncio.to_thread(
                        open_boss_login_panel
                    )
                    if not await wait_for_login(applier, "searching", login_panel_opened):
                        return
                await set_task_phase("searching", "已登录，正在搜索岗位", platform)

                try:
                    if not await asyncio.to_thread(browser.is_session_alive):
                        await broadcast_log(
                            "系统", "正在重新连接招聘平台", "warning"
                        )
                        rebuilt = await asyncio.to_thread(browser.ensure_session)
                        if not rebuilt:
                            raise RuntimeError("浏览器会话重建失败")
                        if not boss_attach_existing_mode:
                            await asyncio.to_thread(browser.open_url, boss_home_url)
                            await asyncio.sleep(2)
                        else:
                            await broadcast_log(
                                "系统",
                                "已重新连接现有 Chrome，会沿用当前页面继续执行",
                                "info",
                            )
                    await asyncio.to_thread(browser.save_cookies)
                except Exception:
                    logger.exception("保存浏览器会话失败")

                await broadcast_log("系统", f"{platform_name} 登录成功，正在搜索职位...")
            max_pages = int(full_config.get("search", {}).get("max_pages", 3) or 3)
            max_pages = max(1, max_pages)
            all_jobs = []
            loaded_pages = 0
            for keyword_index, keyword in enumerate(search_keywords, start=1):
                if not workspace().state["task_running"]:
                    break
                applier.search_config["keywords"] = keyword
                full_config["search"]["keywords"] = keyword
                await broadcast_log(
                    "搜索",
                    f"正在搜索第 {keyword_index} 个关键词，共 {len(search_keywords)} 个",
                )
                for page in range(1, max_pages + 1):
                    if not workspace().state["task_running"]:
                        break

                    while workspace().state["task_paused"]:
                        await asyncio.sleep(1)
                        if not workspace().state["task_running"]:
                            browser.close()
                            return

                    if not await asyncio.to_thread(browser.is_session_alive):
                        await broadcast_log(
                            "系统", "浏览器会话已失效，任务终止", "error"
                        )
                        workspace().state["task_running"] = False
                        try:
                            browser.close()
                        except:
                            pass
                        return

                    await broadcast_log("搜索", f"正在搜索第 {page} 页...")
                    try:
                        jobs = await asyncio.to_thread(applier.search_jobs, page)
                        loaded_pages += 1
                    except Exception as e:
                        if isinstance(e, RuntimeError) and is_security_verification_reason(str(e)):
                            await stop_platform_task_for_security(platform, str(e))
                            browser.close()
                            return
                        if platform == "liepin":
                            logger.warning("猎聘搜索未完成: {}", type(e).__name__)
                            interrupted_reason = "LP 职位页未能打开。请在 LP 查看本页，或稍后恢复任务。"
                            workspace().state["manual_search_url"] = liepin_search_url(keyword, selected_city, page)
                            await broadcast_log("搜索", interrupted_reason, "warning")
                            return
                        await broadcast_log(
                            "搜索", f"第 {page} 页加载失败，请检查网络与登录状态", "error"
                        )
                        if (
                            "invalid session" in str(e).lower()
                            or "browser has closed" in str(e).lower()
                        ):
                            await broadcast_log(
                                "系统", "浏览器会话已失效，任务终止", "error"
                            )
                            workspace().state["task_running"] = False
                            try:
                                browser.close()
                            except:
                                pass
                            return
                        jobs = []

                    if platform == "liepin" and not jobs:
                        # A verified empty page ends this keyword. Never advance
                        # through an unloaded page or process a partial delivery.
                        await broadcast_log("搜索", f"第 {page} 页暂无职位")
                        break

                    if not jobs:
                        await broadcast_log(
                            "搜索", f"第 {page} 页暂无职位", "warning"
                        )
                    else:
                        all_jobs.extend(jobs)
                        await broadcast_log(
                            "搜索", f"第 {page} 页找到 {len(jobs)} 个职位"
                        )
                        await stage_pending_jobs(jobs, page)

                    if page < max_pages:
                        import random

                        page_delay_cfg = full_config.get("search", {}).get(
                            "page_delay", {}
                        )
                        page_delay = random.uniform(
                            float(page_delay_cfg.get("min", 45) or 45),
                            float(page_delay_cfg.get("max", 90) or 90),
                        )
                        await broadcast_log(
                            "系统", f"翻页前等待 {page_delay:.1f} 秒..."
                        )
                        await asyncio.sleep(page_delay)

            if not loaded_pages:
                interrupted_reason = "未能加载招聘页面，请检查网络与登录状态后重试"
                await broadcast_log("搜索", interrupted_reason, "error")
                return
            if require_confirmation:
                await finish_review_search()
                return

            all_jobs = dedupe_jobs_by_identity(all_jobs)
            await broadcast_log("搜索", f"共搜索到 {len(all_jobs)} 个职位")

            if not all_jobs:
                await broadcast_log("系统", "没有搜索结果，请检查登录状态或调整关键词", "warning")

            if platform == "liepin":
                full_config["search"]["keywords"] = search_keywords
            filtered_jobs = await asyncio.to_thread(job_filter.filter_jobs, all_jobs)
            await broadcast_log("筛选", f"筛选后剩余 {len(filtered_jobs)} 个职位")
            queue = await asyncio.to_thread(
                applier.prepare_apply_queue, filtered_jobs, None
            )
            pending_rows = get_records_by_session_and_status(
                review_session_id, "pending", None
            )
            pending_record_ids_by_key = {
                record_identity_key(row): int(row["id"])
                for row in pending_rows
                if record_identity_key(row)
            }

            queue = [job for job in queue if job_identity_key(job) in pending_record_ids_by_key]
            if not queue:
                await finish_review_search()
                return
            if platform == "liepin" and not applier.dry_run:
                await asyncio.to_thread(browser.close)
                session = await prepare_delivery(full_config, db, queue[0]["url"], "applying")
                if not session:
                    return
                browser, applier = session
            await set_task_phase("applying", f"正在处理 {len(queue)} 个岗位", platform)
            platform_policy = get_platform_apply_policy(full_config, platform)
            batch_processed = 0
            consecutive_failures = 0
            batch_stop_reason = ""
            security_stop = False
            for index, job in enumerate(queue):
                if not workspace().state["task_running"]:
                    break

                while workspace().state["task_paused"]:
                    await asyncio.sleep(1)
                    if not workspace().state["task_running"]:
                        break

                if platform_policy:
                    can_apply, gate_reason = get_platform_apply_gate(
                        platform_policy, batch_processed
                    )
                    if not can_apply:
                        batch_stop_reason = gate_reason
                        break

                # Recheck immediately before dispatch. A user can dismiss a
                # candidate while earlier jobs in the same batch are running.
                record_id = pending_record_ids_by_key.pop(job_identity_key(job), None)
                if not record_id:
                    continue
                with closing(get_db()) as db, db:
                    claimed = db.execute(
                        """UPDATE apply_records SET status = 'approved'
                           WHERE id = ? AND session_id = ? AND status = 'pending'""",
                        (record_id, review_session_id),
                    ).rowcount
                if not claimed:
                    continue
                company = job.get("company") or "未知公司"
                title = job.get("title") or "未知职位"
                await broadcast_log("投递", f"正在处理 {job_label(company, title)}")
                status = await run_apply_job_with_heartbeat(applier, job, company, title)
                batch_processed += 1
                outcomes[status if status in outcomes else "failed"] += 1
                if status == "success":
                    consecutive_failures = 0
                    workspace().state["last_task_success_count"] = (
                        int(workspace().state.get("last_task_success_count") or 0) + 1
                    )
                    update_apply_record_status(record_id, "success")
                    await broadcast_log(
                        "投递",
                        f"已成功投递 {job_label(company, title)}",
                        "success",
                    )
                elif status == "unconfirmed":
                    await record_unconfirmed(record_id, applier, company, title)
                elif status in {"skipped", "dry_run"}:
                    skip_reason = (
                        get_apply_skip_reason(applier)
                        if status == "skipped"
                        else "模拟投递"
                    )
                    update_apply_record_status(
                        record_id,
                        status,
                        skip_reason if status == "skipped" else None,
                    )
                    await report_skipped_job(company, title, status, skip_reason)
                else:
                    failure_reason = get_apply_failure_reason(applier)
                    update_apply_record_status(record_id, "failed", failure_reason)
                    await broadcast_log(
                        "投递",
                        delivery_failure_message(platform, company, title, failure_reason),
                        "error",
                    )
                    consecutive_failures += 1
                    if platform_policy and is_security_verification_reason(
                        failure_reason
                    ):
                        batch_stop_reason = failure_reason
                        security_stop = True
                        break
                    if (
                        platform_policy
                        and consecutive_failures
                        >= platform_policy["max_consecutive_failures"]
                    ):
                        batch_stop_reason = (
                            f"连续失败 {consecutive_failures} 次，已停止当前批次"
                        )
                        break

                await publish_stats_update()
                if platform_policy and index + 1 < len(queue):
                    can_continue, gate_reason = get_platform_apply_gate(
                        platform_policy, batch_processed
                    )
                    if not can_continue:
                        batch_stop_reason = gate_reason
                        break
                    if not await wait_for_next_platform_apply(platform_policy):
                        break

            browser.close()
            if batch_stop_reason:
                if security_stop:
                    await stop_platform_task_for_security(platform, batch_stop_reason)
                else:
                    await set_task_phase("completed", batch_stop_reason, platform)
                    await broadcast_log("系统", batch_stop_reason, "warning")
                return
            await finish_delivery()

        except asyncio.CancelledError:
            interrupted_reason = "用户主动停止任务"
            raise
        except LiepinDeliveryPaused as exc:
            interrupted_reason = str(exc)
            await broadcast_log("投递", interrupted_reason, "warning")
        except Exception as e:
            logger.exception("任务执行失败")
            interrupted_reason = ("页面未能打开，请检查网络，确认能在浏览器访问招聘平台后重试"
                                  if "about:blank" in str(e) else "请检查网络及招聘平台登录状态后重试")
            await broadcast_log("错误", interrupted_reason, "error")
        finally:
            workspace().state["task_running"] = False
            workspace().state["task_paused"] = False
            workspace().state["waiting_for_login"] = False
            workspace().state["login_confirmed"] = False
            workspace().state["current_applier"] = None
            managed = workspace().state.get("current_browser")
            workspace().state["current_browser"] = None
            if managed and managed.driver is not None:
                try:
                    await asyncio.to_thread(managed.close)
                except Exception:
                    logger.exception("关闭浏览器失败")
            if workspace().state.get("task_phase") not in {
                "interrupted",
                "review_pending",
                "completed",
                "stopped",
            }:
                final_reason = (
                    interrupted_reason
                    or "任务已中断，请检查网络和招聘平台登录状态后重试"
                )
                if not interrupted_reason:
                    await broadcast_log("系统", final_reason, "error")
                workspace().state["task_phase"] = "interrupted"
                workspace().state["task_message"] = final_reason
                workspace().state["interrupted_task_resumable"] = True
            await publish_stats_update()

    try:
        await run_real_apply()
    finally:
        if workspace().state["current_task"] is asyncio.current_task():
            workspace().state["current_task"] = None


@app.websocket("/ws/logs")
async def websocket_endpoint(websocket: WebSocket):
    await workspace().manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        workspace().manager.disconnect(websocket)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
