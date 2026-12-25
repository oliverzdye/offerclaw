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
    from src.browser import Browser
    from src.database import Database
    from src.job_filter import JobFilter
    from src.job_applier import JobApplier

    REAL_APPLY_AVAILABLE = True
except ImportError as e:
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
    ai["base_url"] = defaults["apply"]["ai"]["base_url"]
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

    total_applied = success_count + failed_count

    conn.close()

    return {
        "total_applied": total_applied,
        "today_applied": today_applied,
        "success_count": success_count,
        "failed_count": failed_count,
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
    conn = get_db()
    cursor = conn.cursor()

    session_id = workspace().state.get("current_task_session_id") or workspace().state.get(
        "last_review_session_id"
    )
    if not session_id:
        cursor.execute(
            """
            SELECT session_id FROM apply_records
            WHERE session_id IS NOT NULL AND session_id != '' AND status = 'success'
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
        "SELECT COUNT(*) FROM apply_records WHERE status = 'success' AND session_id = ?",
        (session_id,),
    )
    count = int(cursor.fetchone()[0] or 0)
    conn.close()
    return count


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


app = FastAPI(title="Dayfold", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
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
            result["message"] = result["block_reason"]
        elif result["security_required"]:
            result["message"] = "检测到 BOSS 安全验证，请在 Chrome 中手动完成后再启动任务"
        elif not result["logged_in"]:
            result["message"] = "尚未检测到 BOSS 登录态，请启动 BOSS 任务并在 Chrome 中手动登录"
        elif payload.job_url and not result["chat_button_found"]:
            result["message"] = "登录态正常，但当前详情页未找到沟通按钮"
        elif payload.job_url:
            result["message"] = "登录态正常，已找到沟通按钮；本次仅检测，未发送消息"
        else:
            result["message"] = "BOSS Chrome 登录态正常；本次仅检测，未发送消息"
        ready = bool(
            result["logged_in"]
            and not result["security_required"]
            and not result["blocked"]
            and (not payload.job_url or result["chat_button_found"])
        )
        return {"success": ready, **result}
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
            (job_title, company, salary, location, score, status, message, job_url, applied_at, error_message, session_id, source, target_city)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    if normalized_status == "success":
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
        WHERE status IN ('success', 'failed', 'skipped', 'pending', 'approved')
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
    parts = re.split(r"[\n,，;；]+", text)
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


@app.get("/api/metrics/automation")
async def get_automation_metrics():
    return Database(str(workspace().jobs)).get_automation_metrics()


@app.get("/api/config")
async def get_config():
    config = ensure_apply_defaults(load_config())
    config = {key: config[key] for key in ("apply", "search", "filter")}
    config["apply"]["ai"].pop("base_url", None)
    config["apply"]["ai"].pop("profile_path", None)
    config["apply"]["resume_file"] = Path(config["apply"]["resume_file"] or "").name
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
        for pair in (cfg["filter"]["salary_range"], cfg["filter"]["experience"], cfg["apply"]["delay_between"]):
            if any(type(pair[k]) is not int or pair[k] < 0 for k in ("min", "max")):
                raise ValueError
            if pair["max"] and pair["min"] > pair["max"]:
                raise HTTPException(400, "下限不能高于上限，请检查筛选条件和投递间隔")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "配置不完整，请刷新后重试")
    # Keep host-only settings out of web writes.
    cfg = {key: cfg[key] for key in ("apply", "search", "filter")}
    current = load_config()
    current.update(cfg)
    config = ensure_apply_defaults(current)
    resume = config["apply"].get("resume_file")
    if resume:
        if not isinstance(resume, str) or Path(resume).name != resume:
            raise HTTPException(400, "请重新上传当前账号的简历")
        config["apply"]["resume_file"] = str((workspace().resumes / resume).relative_to(BASE_DIR))
    save_config(config)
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
        raise HTTPException(400, "请使用 BOSS 直聘岗位详情链接")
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
    record.pop("target_city", None)
    record.pop("error_message", None)
    record.pop("source", None)
    record.pop("session_id", None)
    if not record_platform(record):
        record["job_url"] = None
    return record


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

    query += " ORDER BY applied_at DESC LIMIT ? OFFSET ?"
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
                 interrupted_task_resumable=False, current_platform=config.platform,
                 task_phase="starting", task_message="正在恢复上次任务" if restart else "任务准备启动",
                 logs=[], last_task_config=config.model_dump(), last_batch=batch,
                 current_task_session_id=batch)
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
        db.execute(f"UPDATE apply_records SET status='approved',session_id=?,error_message=NULL WHERE id IN ({marks})",
                   [batch, *ids])
    queue_task(task, batch)
    label = "模拟投递" if dry else "投递"
    return {"success": True, "updated": len(ids), "status": "approved", "platform": platform,
            "auto_apply_started": True, "message": f"已开始{label} {len(ids)} 条岗位，可在工作台查看进度"}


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
        return {"records": [], "total": 0, "session_id": None}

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
    queue_task(config, state.get("last_batch"), restart=True)
    await publish_stats_update()
    return {"success": True, "message": "正在恢复上次中断任务"}


@app.post("/api/task/pause")
async def pause_task():
    if not workspace().state["task_running"]:
        return {"success": False, "message": "没有运行中的任务"}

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


def get_platform_apply_policy(full_config: dict, platform: str) -> dict:
    apply_cfg = full_config.get("apply", {})
    if platform == "boss":
        delay_cfg = apply_cfg.get("boss_delay_between", {})
        delay_min = max(1, int(delay_cfg.get("min", 90) or 90))
        delay_max = max(delay_min, int(delay_cfg.get("max", 180) or 180))
        return {
            "platform": "boss",
            "label": "BOSS",
            "daily_limit": max(1, int(apply_cfg.get("boss_daily_limit", 30) or 30)),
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
        "label": "猎聘",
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
        WHERE status = 'success' AND applied_at >= ?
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
        f"{policy['label']}正常使用模式：等待 {wait_seconds:.0f} 秒后再处理下一个岗位",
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
    platform_name = "猎聘" if platform == "liepin" else "BOSS直聘"
    workspace().state["interrupted_task_resumable"] = True
    await set_task_phase(
        "interrupted",
        f"{platform_name}要求安全验证，当前批次已停止，请完成验证后手动恢复",
        platform,
    )
    await broadcast_log(
        "系统",
        f"{platform_name}触发安全验证，已立即停止当前批次，请在浏览器中完成验证后再试。",
        "error",
    )


def make_progress_callback(loop: asyncio.AbstractEventLoop, source: str = "投递"):
    def callback(message: str):
        loop.call_soon_threadsafe(
            asyncio.create_task,
            broadcast_log(source, message),
        )

    return callback


async def run_apply_job_with_heartbeat(applier, job: dict, company: str, title: str):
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
                f"仍在处理: {company} - {title}（已等待 {elapsed} 秒，可能在等待页面加载、随机停顿或验证码）",
                "warning",
            )


def get_apply_failure_reason(applier) -> str:
    reason = (getattr(applier, "last_failure_reason", "") or "").strip()
    return reason or "投递动作执行失败"


def get_apply_skip_reason(applier) -> str:
    reason = (getattr(applier, "last_skip_reason", "") or "").strip()
    return reason or "未记录具体跳过原因"


def validate_record_against_runtime_filters(
    full_config: dict,
    row: dict,
    min_score: int = 0,
) -> tuple[bool, str]:
    job = {
        "title": row.get("job_title") or "",
        "company": row.get("company") or "",
        "salary": row.get("salary") or "",
        "location": row.get("location") or "",
        "description": row.get("message") or "",
        "education": row.get("education") or "",
        "experience": row.get("experience") or "",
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


async def start_browser(config):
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
    await broadcast_log("系统", "浏览器已打开")
    return browser


async def run_apply_task(config: TaskConfig, batch=None):
    if not REAL_APPLY_AVAILABLE:
        await broadcast_log("错误", "投递模块不可用，请检查环境配置", "error")
        workspace().state["task_running"] = False
        return

    async def run_real_apply():
        interrupted_reason: Optional[str] = None
        try:
            platform = (config.platform or "boss").strip().lower()
            if platform not in {"boss", "liepin"}:
                platform = "boss"
            platform_name = "猎聘" if platform == "liepin" else "BOSS直聘"
            platform_home_url = (
                "https://www.liepin.com/"
                if platform == "liepin"
                else "https://www.zhipin.com/"
            )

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
                    if rid:
                        update_apply_record_status(rid, "skipped", reason)
                    await broadcast_log(
                        "投递",
                        f"已跳过 {company} - {title}：{reason}",
                        "warning",
                    )

                if skipped_count > 0:
                    await broadcast_log(
                        "系统",
                        f"投递前复检后跳过 {skipped_count} 条不符合当前筛选规则的岗位",
                        "warning",
                    )

                rows = valid_rows
                if not rows:
                    await set_task_phase(
                        "completed", "已确认岗位全部被当前筛选规则拦截", platform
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

                db = Database(str(workspace().jobs))
                applier = JobApplier(full_config, browser, db)
                applier.set_progress_callback(
                    make_progress_callback(asyncio.get_running_loop())
                )
                workspace().state["current_applier"] = applier

                if boss_attach_existing_mode:
                    await broadcast_log(
                        "系统",
                        "当前为接管现有 Chrome 会话模式：沿用当前页面，不额外打开 BOSS 首页",
                    )
                else:
                    await broadcast_log("系统", f"正在打开{platform_name}...")

                if not browser.is_session_alive():
                    await broadcast_log(
                        "系统", "浏览器会话已失效，请重新启动任务", "error"
                    )
                    browser.close()
                    workspace().state["task_running"] = False
                    return

                if not boss_attach_existing_mode:
                    await asyncio.to_thread(browser.open_url, platform_home_url)
                    await asyncio.sleep(4)

                platform_policy = get_platform_apply_policy(full_config, platform)
                batch_processed = 0
                consecutive_failures = 0
                batch_stop_reason = ""
                security_stop = False

                for rec in rows:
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
                        update_apply_record_status(
                            rid, "failed", "缺少 job_url，无法执行自动投递"
                        )
                        await broadcast_log(
                            "投递",
                            f"投递失败 {company} - {title}：缺少职位链接",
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
                    }

                    await broadcast_log("投递", f"正在处理: {company} - {title}")
                    status = await run_apply_job_with_heartbeat(
                        applier, job, company, title
                    )
                    batch_processed += 1
                    if status == "success":
                        consecutive_failures = 0
                        workspace().state["last_task_success_count"] = (
                            int(workspace().state.get("last_task_success_count") or 0) + 1
                        )
                        update_apply_record_status(rid, "success")
                        await broadcast_log(
                            "投递", f"已成功投递 {company} - {title}", "success"
                        )
                    elif status in {"skipped", "dry_run"}:
                        mapped = "dry_run" if status == "dry_run" else "skipped"
                        update_apply_record_status(rid, mapped)
                        skip_reason = (
                            get_apply_skip_reason(applier)
                            if status == "skipped"
                            else "模拟投递"
                        )
                        await broadcast_log(
                            "投递",
                            f"已跳过 {company} - {title}：{skip_reason}",
                            "warning",
                        )
                    else:
                        failure_reason = get_apply_failure_reason(applier)
                        update_apply_record_status(rid, "failed", failure_reason)
                        await broadcast_log(
                            "投递",
                            f"投递失败 {company} - {title}，请核对平台状态后再重试",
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

                    if platform_policy:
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
                remaining_pending = get_pending_review_count()
                if remaining_pending > 0:
                    await set_task_phase(
                        "review_pending",
                        f"已完成本次已确认岗位投递，仍有 {remaining_pending} 条待确认",
                        platform,
                    )
                    workspace().state["interrupted_task_resumable"] = False
                    await broadcast_log(
                        "系统",
                        f"本次已确认岗位投递完成，仍有 {remaining_pending} 条待确认",
                        "warning",
                    )
                else:
                    workspace().state["interrupted_task_resumable"] = False
                    await set_task_phase("completed", "已确认岗位投递完成", platform)
                    await broadcast_log("系统", "已通过岗位投递流程完成", "success")

            task_label = (
                "已确认岗位投递任务" if config.run_approved_only else "搜索并投递任务"
            )
            workspace().state["last_task_success_count"] = 0
            await set_task_phase(
                "starting",
                f"开始执行{task_label}",
                platform,
            )
            await broadcast_log("系统", f"开始执行{task_label}，平台: {platform_name}")
            daily_limit_text = (
                "不限" if int(config.daily_limit or 0) <= 0 else str(config.daily_limit)
            )
            if config.dry_run:
                await broadcast_log(
                    "系统", "当前为模拟模式 (dry_run)，不会实际投递", "warning"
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
            await broadcast_log(
                "系统", f"城市: {selected_city}, 每日上限: {daily_limit_text}"
            )

            search_keywords = parse_keywords(preset_keywords or config.keywords)
            if not search_keywords:
                if not config.run_approved_only:
                    raise ValueError("请先配置岗位")
                search_keywords = [""]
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
            selected_preset_name = str(
                (selected_preset or {}).get("name") or ""
            ).strip()
            if selected_preset_name:
                await broadcast_log("系统", f"当前岗位：{selected_preset_name}")
            await broadcast_log(
                "系统",
                f"搜索关键词 {len(search_keywords)} 个：{' / '.join(search_keywords)}",
            )
            if salary_min > 0 or salary_max > 0:
                salary_max_text = (
                    str(max(salary_max, salary_min)) if salary_max > 0 else "不限"
                )
                await broadcast_log(
                    "系统", f"薪资筛选：{salary_min}k - {salary_max_text}"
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

            if require_confirmation and platform == "boss" and boss_http_stable_mode:
                await broadcast_log(
                    "系统",
                    "当前为人工确认模式，启用稳定抓取模式（无需浏览器登录）",
                    "info",
                )
                db = Database(str(workspace().jobs))
                job_filter = JobFilter(full_config)
                applier = JobApplier(full_config, None, db)

                review_session_id = f"review_{format_shanghai(pattern='%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
                workspace().state["last_review_session_id"] = review_session_id
                workspace().state["current_task_session_id"] = review_session_id
                pending_seen_keys = set()
                pending_saved_total = 0

                async def stage_pending_jobs(
                    page_jobs: List[dict], page: int, keyword: str
                ):
                    nonlocal pending_saved_total
                    if not page_jobs:
                        return
                    filtered_page_jobs = await asyncio.to_thread(
                        job_filter.filter_jobs, page_jobs
                    )
                    if not filtered_page_jobs:
                        await broadcast_log(
                            "筛选",
                            f"关键词[{keyword}] 第 {page} 页无符合筛选条件的职位",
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
                        f"关键词[{keyword}] 第 {page} 页新增待确认 {saved_now} 条（累计 {pending_saved_total}）",
                    )

                max_pages = int(full_config.get("search", {}).get("max_pages", 1) or 1)
                all_jobs = []
                for keyword_index, keyword in enumerate(search_keywords, start=1):
                    if not workspace().state["task_running"]:
                        break
                    applier.search_config["keywords"] = keyword
                    full_config["search"]["keywords"] = keyword
                    await broadcast_log(
                        "搜索",
                        f"关键词 [{keyword_index}/{len(search_keywords)}]：{keyword}",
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
                                f"第 {page} 页暂无职位，继续尝试下一页",
                                "warning",
                            )
                        else:
                            all_jobs.extend(jobs)
                            await broadcast_log(
                                "搜索", f"第 {page} 页找到 {len(jobs)} 个职位"
                            )
                            await stage_pending_jobs(jobs, page, keyword)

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

                deduped_jobs = dedupe_jobs_by_identity(all_jobs)
                if len(deduped_jobs) != len(all_jobs):
                    await broadcast_log(
                        "搜索",
                        f"去重后职位数 {len(deduped_jobs)}（原始 {len(all_jobs)}）",
                    )
                all_jobs = deduped_jobs
                await broadcast_log("搜索", f"共搜索到 {len(all_jobs)} 个职位")

                filtered_jobs = await asyncio.to_thread(
                    job_filter.filter_jobs, all_jobs
                )
                await broadcast_log("筛选", f"筛选后剩余 {len(filtered_jobs)} 个职位")
                queue = await asyncio.to_thread(
                    applier.prepare_apply_queue, filtered_jobs, None
                )
                await broadcast_log(
                    "筛选", f"待确认候选职位（全量评估）{len(queue)} 个"
                )
                await broadcast_log(
                    "系统", f"已写入待确认列表 {pending_saved_total} 条"
                )
                await broadcast_log(
                    "系统",
                    "当前为人工确认模式：请到前端“待确认列表”确认后再执行投递",
                    "warning",
                )
                await set_task_phase(
                    "review_pending", "候选列表已生成，等待人工确认", platform
                )
                await broadcast_log("系统", "任务完成：已生成候选列表", "success")
                return

            if require_confirmation and not (
                platform == "boss" and boss_http_stable_mode
            ):
                await broadcast_log(
                    "系统",
                    f"当前为人工确认模式：{platform_name}将使用浏览器抓取候选列表",
                    "info",
                )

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
                browser = await start_browser(full_config)

                try:
                    if browser.is_session_alive():
                        browser.driver.maximize_window()
                        await broadcast_log("系统", "浏览器窗口已最大化")
                except Exception as e:
                    logger.warning("窗口最大化失败: {}", e)
                    if not browser.is_session_alive():
                        await broadcast_log(
                            "系统", "浏览器窗口已关闭，请勿手动关闭浏览器窗口", "error"
                        )
                        browser.close()
                        workspace().state["task_running"] = False
                        return

            except asyncio.TimeoutError:
                await broadcast_log(
                    "错误",
                    f"{browser_label} 打开超时，请关闭窗口后重试",
                    "error",
                )
                return
            except Exception:
                await broadcast_log("错误", "无法启动浏览器，请关闭求职窗口后重试", "error")
                logger.exception("浏览器启动失败")
                return

            db = Database(str(workspace().jobs))
            job_filter = JobFilter(full_config)
            applier = JobApplier(full_config, browser, db)
            applier.set_progress_callback(
                make_progress_callback(asyncio.get_running_loop())
            )
            workspace().state["current_applier"] = applier

            if boss_attach_existing_mode:
                await broadcast_log(
                    "系统",
                    "当前为接管现有 Chrome 会话模式：不会自动切换到 BOSS 首页，请在现有 Chrome 窗口中完成登录",
                )
            else:
                await broadcast_log("系统", f"正在打开{platform_name}登录页面...")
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

            if not boss_attach_existing_mode:
                current_url = browser.get_current_url()
                is_already_on_boss = "zhipin.com" in current_url or "boss" in current_url.lower()
                if is_already_on_boss:
                    await broadcast_log(
                        "系统",
                        "已打开招聘页面，将继续使用当前页面",
                        "info",
                    )
                else:
                    await asyncio.to_thread(browser.open_url, platform_home_url)
                    await asyncio.sleep(5)

            login_panel_opened_early = await asyncio.to_thread(open_boss_login_panel)
            if login_panel_opened_early:
                await broadcast_log(
                    "系统",
                    "已自动打开 BOSS 登录面板，请直接扫码或完成登录验证",
                    "info",
                )


            def detect_logged_in_now() -> bool:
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

                if platform == "liepin":
                    if "/user/login" in current or "passport" in current:
                        return False
                    if (
                        "header-quick-menu-not-login" in source_lower
                        or "登录/注册" in source
                    ):
                        return False
                    if any(
                        token in source_lower
                        for token in [
                            "header-quick-menu-user",
                            "header-quick-menu-avatar",
                            "退出登录",
                            "我的简历",
                            "我的投递",
                        ]
                    ):
                        return True
                    try:
                        user_elem = browser.driver.find_elements(
                            "css selector",
                            ".header-quick-menu-user, .header-quick-menu-avatar",
                        )
                        if user_elem:
                            return True
                    except Exception:
                        pass
                    return False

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

            await broadcast_log("系统", "尝试检测用户信息...")
            is_logged_in = await asyncio.to_thread(detect_logged_in_now)

            await broadcast_log(
                "系统",
                f"登录状态: {'已登录' if is_logged_in else '未登录，需要手动登录'}",
            )

            if not is_logged_in:
                login_panel_opened = login_panel_opened_early or await asyncio.to_thread(
                    open_boss_login_panel
                )
                current_phase = str(workspace().state.get("task_phase") or "").strip()
                if current_phase and current_phase not in {
                    "idle",
                    "starting",
                    "authenticating",
                    "waiting_login",
                    "paused",
                    "stopped",
                    "completed",
                }:
                    workspace().state["phase_after_login"] = current_phase
                else:
                    workspace().state["phase_after_login"] = (
                        "applying_approved" if config.run_approved_only else "searching"
                    )
                workspace().state["waiting_for_login"] = True
                workspace().state["login_confirmed"] = False
                await set_task_phase(
                    "waiting_login", f"请在浏览器中登录 {platform_name}", platform
                )

                await broadcast_log(
                    "系统", f"请在浏览器中登录{platform_name}", "warning"
                )
                if login_panel_opened:
                    await broadcast_log(
                        "系统",
                        "已自动打开 BOSS 登录面板，请直接扫码或完成登录验证",
                        "info",
                    )
                manual_login_only = platform == "boss"
                if manual_login_only:
                    await broadcast_log(
                        "系统",
                        "完成登录或扫码验证后，请点击「已登录，继续」",
                        "warning",
                    )
                else:
                    await broadcast_log(
                        "系统",
                        "系统会自动检测登录状态并继续执行；也可点击「已登录，继续」",
                        "warning",
                    )
                await workspace().manager.broadcast(
                    json.dumps(
                        {
                            "type": "login_required",
                            "data": {"message": f"请在浏览器中登录{platform_name}"},
                        }
                    )
                )

                login_timeout = 300
                elapsed = 0
                auto_check_every = 3
                if manual_login_only:
                    await broadcast_log(
                        "系统",
                        "BOSS 登录阶段已切换为人工接管模式：系统不再主动切页、刷新或抢焦点，等你完成登录后点击“已登录，继续”",
                        "info",
                    )
                while elapsed < login_timeout:
                    if not workspace().state["task_running"]:
                        await broadcast_log("系统", "任务已取消", "warning")
                        browser.close()
                        workspace().state["waiting_for_login"] = False
                        return

                    if platform == "boss" and not manual_login_only:
                        await asyncio.to_thread(browser.adopt_latest_window)

                    if elapsed % auto_check_every == 0:
                        if workspace().state["login_confirmed"]:
                            await broadcast_log(
                                "系统", "已收到手动确认登录，继续执行", "success"
                            )
                            break
                        if not manual_login_only:
                            auto_logged_in = await asyncio.to_thread(detect_logged_in_now)
                            if auto_logged_in:
                                workspace().state["login_confirmed"] = True
                                await broadcast_log(
                                    "系统", "检测到已登录，自动继续执行", "success"
                                )
                                break

                    await asyncio.sleep(1)
                    elapsed += 1

                    if elapsed % 30 == 0:
                        await broadcast_log(
                            "系统", f"等待登录中... ({elapsed}/{login_timeout}秒)"
                        )

                workspace().state["waiting_for_login"] = False
                await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))
                await publish_stats_update()

                if not workspace().state["login_confirmed"] and (
                    manual_login_only
                    or not await asyncio.to_thread(detect_logged_in_now)
                ):
                    await broadcast_log(
                        "系统",
                        "登录等待超时，请重新启动任务或再次进入登录流程",
                        "warning",
                    )
                    browser.close()
                    workspace().state["task_running"] = False
                    await set_task_phase("stopped", "登录等待超时，任务已停止", platform)
                    return
            else:
                await broadcast_log("系统", "检测到已登录状态，继续执行...")
                await set_task_phase("searching", "登录成功，开始搜索职位", platform)

            try:
                if not await asyncio.to_thread(browser.is_session_alive):
                    await broadcast_log(
                        "系统", "浏览器会话失效，正在自动重建...", "warning"
                    )
                    rebuilt = await asyncio.to_thread(browser.ensure_session)
                    if not rebuilt:
                        raise RuntimeError("浏览器会话重建失败")
                    if not boss_attach_existing_mode:
                        await asyncio.to_thread(browser.open_url, platform_home_url)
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

            await broadcast_log("系统", f"{platform_name}登录成功，正在搜索职位...")
            review_session_id = (
                f"review_{format_shanghai(pattern='%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
            )
            workspace().state["last_review_session_id"] = review_session_id
            workspace().state["current_task_session_id"] = review_session_id
            pending_seen_keys = set()
            pending_saved_total = 0

            async def stage_pending_jobs(
                page_jobs: List[dict], page: int, keyword: str
            ):
                nonlocal pending_saved_total
                if not page_jobs:
                    return
                filtered_page_jobs = await asyncio.to_thread(
                    job_filter.filter_jobs, page_jobs
                )
                if not filtered_page_jobs:
                    await broadcast_log(
                        "筛选",
                        f"关键词[{keyword}] 第 {page} 页无符合筛选条件的职位",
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
                    f"关键词[{keyword}] 第 {page} 页新增待确认 {saved_now} 条（累计 {pending_saved_total}）",
                )

            max_pages = int(full_config.get("search", {}).get("max_pages", 3) or 3)
            max_pages = max(1, max_pages)
            all_jobs = []
            for keyword_index, keyword in enumerate(search_keywords, start=1):
                if not workspace().state["task_running"]:
                    break
                applier.search_config["keywords"] = keyword
                full_config["search"]["keywords"] = keyword
                await broadcast_log(
                    "搜索",
                    f"关键词 [{keyword_index}/{len(search_keywords)}]：{keyword}",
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
                    except RuntimeError as e:
                        await broadcast_log(
                            "搜索", f"第 {page} 页搜索中止，请检查登录状态", "warning"
                        )
                        if is_security_verification_reason(str(e)):
                            await stop_platform_task_for_security(platform, str(e))
                            browser.close()
                            return
                        jobs = []
                    except Exception as e:
                        await broadcast_log(
                            "搜索", f"第 {page} 页加载失败，请检查网络", "error"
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

                    if not jobs and platform == "liepin":
                        try:
                            fallback_source = await asyncio.to_thread(
                                browser.get_page_source
                            )
                            fallback_jobs = await asyncio.to_thread(
                                applier._parse_liepin_job_list, fallback_source
                            )
                            if fallback_jobs:
                                jobs = fallback_jobs
                                await broadcast_log(
                                    "搜索",
                                    f"第 {page} 页主流程为空，回退解析得到 {len(fallback_jobs)} 个职位",
                                    "warning",
                                )
                        except Exception as e:
                            await broadcast_log(
                                "搜索", f"未能读取第 {page} 页，请刷新后重试", "warning"
                            )

                    if not jobs:
                        await broadcast_log(
                            "搜索", f"第 {page} 页暂无职位，继续尝试下一页", "warning"
                        )
                    else:
                        all_jobs.extend(jobs)
                        await broadcast_log(
                            "搜索", f"第 {page} 页找到 {len(jobs)} 个职位"
                        )
                        await stage_pending_jobs(jobs, page, keyword)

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

            deduped_jobs = dedupe_jobs_by_identity(all_jobs)
            if len(deduped_jobs) != len(all_jobs):
                await broadcast_log(
                    "搜索", f"去重后职位数 {len(deduped_jobs)}（原始 {len(all_jobs)}）"
                )
            all_jobs = deduped_jobs
            await broadcast_log("搜索", f"共搜索到 {len(all_jobs)} 个职位")

            if not all_jobs:
                await broadcast_log("系统", "没有搜索结果，请检查登录状态或调整关键词", "warning")

            filtered_jobs = await asyncio.to_thread(job_filter.filter_jobs, all_jobs)
            await broadcast_log("筛选", f"筛选后剩余 {len(filtered_jobs)} 个职位")
            queue = await asyncio.to_thread(
                applier.prepare_apply_queue, filtered_jobs, None
            )
            await broadcast_log("筛选", f"待确认候选职位（全量评估）{len(queue)} 个")
            await broadcast_log("系统", f"已写入待确认列表 {pending_saved_total} 条")

            if require_confirmation:
                await broadcast_log(
                    "系统",
                    "当前为人工确认模式：请到前端“待确认列表”确认后再执行投递",
                    "warning",
                )
                await set_task_phase(
                    "review_pending", "候选列表已生成，等待人工确认", platform
                )
                workspace().state["interrupted_task_resumable"] = False
                browser.close()
                await broadcast_log("系统", "任务完成：已生成候选列表", "success")
                return

            pending_rows = get_records_by_session_and_status(
                review_session_id, "pending", None
            )
            pending_record_ids_by_key = {
                record_identity_key(row): int(row["id"])
                for row in pending_rows
                if record_identity_key(row)
            }

            await set_task_phase("applying", "开始按队列投递岗位", platform)
            platform_policy = get_platform_apply_policy(full_config, platform)
            batch_processed = 0
            consecutive_failures = 0
            batch_stop_reason = ""
            security_stop = False
            for job in queue:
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

                await broadcast_log(
                    "投递",
                    f"正在处理: {job.get('title', '未知')} - {job.get('company', '未知')}",
                )
                record_id = pending_record_ids_by_key.pop(job_identity_key(job), None)
                status = await run_apply_job_with_heartbeat(
                    applier,
                    job,
                    job.get("company", "未知"),
                    job.get("title", "未知"),
                )
                batch_processed += 1
                if status == "success":
                    consecutive_failures = 0
                    workspace().state["last_task_success_count"] = (
                        int(workspace().state.get("last_task_success_count") or 0) + 1
                    )
                    if record_id:
                        update_apply_record_status(record_id, "success")
                    await broadcast_log(
                        "投递",
                        f"已成功投递 {job.get('company')} - {job.get('title')}",
                        "success",
                    )
                elif status in {"skipped", "dry_run"}:
                    skip_reason = (
                        get_apply_skip_reason(applier)
                        if status == "skipped"
                        else "模拟投递"
                    )
                    if record_id:
                        update_apply_record_status(
                            record_id,
                            "dry_run" if status == "dry_run" else "skipped",
                            skip_reason if status == "skipped" else None,
                        )
                    await broadcast_log(
                        "投递",
                        f"已跳过 {job.get('company')} - {job.get('title')}：{skip_reason}",
                        "warning",
                    )
                else:
                    failure_reason = get_apply_failure_reason(applier)
                    if record_id:
                        update_apply_record_status(record_id, "failed", failure_reason)
                    await broadcast_log(
                        "投递",
                        f"投递失败 {job.get('company')} - {job.get('title')}，请核对平台状态后再重试",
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

                if platform_policy:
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
            remaining_pending = get_pending_review_count()
            if remaining_pending > 0:
                await set_task_phase(
                    "review_pending",
                    f"本次自动投递完成，仍有 {remaining_pending} 条待确认",
                    platform,
                )
                workspace().state["interrupted_task_resumable"] = False
                await broadcast_log(
                    "系统",
                    f"本次自动投递完成，仍有 {remaining_pending} 条待确认",
                    "warning",
                )
            else:
                workspace().state["interrupted_task_resumable"] = False
                await set_task_phase("completed", "投递任务完成", platform)
                await broadcast_log("系统", "投递任务完成！", "success")

        except asyncio.CancelledError:
            interrupted_reason = "用户主动停止任务"
            raise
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
                await asyncio.to_thread(managed.close)
            if workspace().state.get("task_phase") not in {
                "review_pending",
                "completed",
                "stopped",
            }:
                final_reason = (
                    interrupted_reason
                    or "网络异常、浏览器会话失效，或任务在等待阶段被中断"
                )
                await broadcast_log("系统", f"任务已中断：{final_reason}", "error")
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
