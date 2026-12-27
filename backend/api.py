import asyncio
import hashlib
import json
import os
import random
import sys
import sqlite3
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Optional, List, Literal
from contextlib import asynccontextmanager, closing
from uuid import uuid4
from zoneinfo import ZoneInfo
from loguru import logger

from fastapi import (
    FastAPI,
    WebSocket,
    WebSocketDisconnect,
    HTTPException,
    Header,
    UploadFile,
    File,
)
from contextvars import ContextVar
from copy import deepcopy
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.requests import HTTPConnection
from pydantic import BaseModel, Field, FiniteFloat, ValidationError
from dotenv import load_dotenv
import yaml

os.environ["WDM_LOCAL"] = "1"

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "workspace"))

from backend import auth, delivery_guard, task_progress
from backend.task_progress import BossProgress, TaskConfig

load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / "workspace" / ".env")
external_slot = os.getenv("OFFERCLAW_ECS_SLOT") == "1"
private_slot = os.getenv("MISTFOLD_SLOT") if external_slot else None
CLOUD_WRITES = {
    ("PUT", "/api/config/jobs"), ("PUT", "/api/config"), ("PATCH", "/api/config"),
    ("POST", "/api/resume/upload"),
}

try:
    from src.liepin import (
        ACTION_UNCONFIRMED, CHAT_NOT_READY, DELIVERY_HINTS, RESUME_UNCONFIRMED, LiepinDeliveryPaused, delivery_config,
        liepin_search_url, public_search_config,
    )
    from src import boss_local_state as boss
    from src.database import Database
    from src.job_filter import JobFilter
    if not external_slot:
        from src.browser import BossProfileBusy, Browser
        from src.boss_search import SearchPageUnavailable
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
    "task_stopping": False,
    "task_phase": "idle",
    "task_message": "准备就绪",
    "resume_phase": "idle",
    "phase_after_login": None,
    "current_platform": "liepin",
    "current_task": None,
    "checking_browser": False,
    "boss_check": None,
    "boss_check_phase": None,
    "boss_window_reused": False,
    "boss_login_page_lost": False,
    "boss_profile_candidate": False,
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
    "liepin_window": None,
    "last_task_success_count": 0,
    "last_delivery_counts": None,
    "delivery_check_id": None,
    "last_task_config": None,
    "boss_progress": None,
    "interrupted_task_resumable": False,
    "manual_search_url": None,
}

# Past imports were never authorized for automated delivery.
LEGACY_MANUAL_SOURCE = "manual_boss"
BOSS_LOGIN_PAGE_LOST = "BS 登录页未能保持打开，已保留进度。请在专用 Chrome 中完成登录并确认。"
BOSS_LOGIN_REQUIRED = "请先在专用 Chrome 完成 BS 登录并确认，再继续任务。"
BOSS_PROFILE_HINT = "旧的 BS 专用 Chrome 仍在运行。请仅退出旧的专用窗口后重试，日常 Chrome 无需关闭。"
RETRYABLE_RECORD_STATUSES = ("failed",)
MANUAL_ACTIONABLE_RECORD_STATUSES = ("approved", *RETRYABLE_RECORD_STATUSES)
OUTCOME_STATUSES = ("success", "failed", "dry_run", "unconfirmed")


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept(subprotocol=websocket.scope.get("mistfold.protocol"))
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
        self.state["task_key"] = uuid4().hex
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
        # Earlier BS clients marked an uncertain chat/upload as a retryable failure.
        legacy = boss.LEGACY_UNCONFIRMED
        placeholders = ",".join("?" for _ in legacy)
        cursor.execute(f"""UPDATE apply_records SET status='unconfirmed'
                           WHERE status='failed' AND error_message IN ({placeholders})
                           AND (LOWER(job_url) LIKE 'https://%.zhipin.com/%'
                                OR LOWER(job_url) LIKE 'https://zhipin.com/%')""", legacy)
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
    previous = conn.execute("SELECT value FROM app_meta WHERE key='last_review_session_id'").fetchone()
    workspace().state["last_review_session_id"] = previous[0] if previous else None
    if previous and not external_slot:
        batch = conn.execute("""SELECT source, COUNT(*) FROM apply_records
                                WHERE session_id=? AND status='pending' GROUP BY source""", (previous[0],)).fetchone()
        if batch and batch[0] in ("crawler_boss", "crawler_liepin"):
            workspace().state.update(current_platform=batch[0].removeprefix("crawler_"),
                                     task_phase="review_pending", task_message=f"本轮还有 {batch[1]} 个岗位待确认")
    conn.close()
    restore_boss_progress()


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
    conn.create_function("record_platform", 1, delivery_guard.platform_for_url, deterministic=True)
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
    constrain_config(config, reading=True)
    config["_storage_dir"] = str(workspace().root)
    config["browser"]["user_data_dir"] = str(workspace().root / "chrome_profile")
    config["apply"]["ai"]["profile_path"] = str(workspace().root / "applicant_profile.json")
    return config


def constrain_config(config, *, reading=False):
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
        if str(target.relative_to(BASE_DIR)) != resume or target.resolve().parent != workspace().resumes.resolve():
            raise HTTPException(400, "请重新上传当前账号的简历")
        # A missing attachment must not lock its owner out of the upload form.
        # Never accept a missing file when saving a new reference.
        if reading and not target.exists():
            apply["resume_file"] = ""
        elif not target.is_file():
            raise HTTPException(400, "请重新上传当前账号的简历")
    return config


def save_config(config: dict):
    config.pop("_storage_dir", None)
    constrain_config(config)
    path = workspace().config
    temp = path.with_suffix(".tmp")
    try:
        temp.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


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


def pending_review_filter(db, scope):
    scope = (scope or "latest").strip().lower()
    if scope == "all":
        return "status='pending'", []
    session_id = workspace().state.get("last_review_session_id")
    # "current" must never fall back to a previous search, even with no matches.
    if not session_id and scope != "current":
        row = db.execute("""
            SELECT session_id FROM apply_records
            WHERE status='pending' AND session_id != ''
            ORDER BY applied_at DESC, id DESC LIMIT 1
        """).fetchone()
        session_id = row[0] if row else None
    return "status='pending' AND session_id=?", [session_id]


def get_pending_review_count(scope: str = "all") -> int:
    with closing(get_db()) as db:
        where, params = pending_review_filter(db, scope)
        return db.execute(f"SELECT COUNT(*) FROM apply_records WHERE {where}", params).fetchone()[0]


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
    if not external_slot:
        stats["task_key"] = workspace().state["task_key"]
    progress = workspace().state.get("boss_progress")
    if progress and (workspace().state["task_running"] or workspace().state["interrupted_task_resumable"]):
        with closing(get_db()) as db:
            if not (progress.search_done and progress.task.review_first):
                stats["task_progress"] = progress.public(db)
    runtime_success_count = int(workspace().state.get("last_task_success_count") or 0)
    session_success_count = get_current_session_success_count()
    stats.update(
        {
            "task_running": workspace().state["task_running"],
            "task_paused": workspace().state["task_paused"],
            "task_phase": workspace().state.get("task_phase", "idle"),
            "task_message": workspace().state.get("task_message", "准备就绪"),
            "last_delivery_counts": workspace().state.get("last_delivery_counts"),
            "delivery_check_id": workspace().state.get("delivery_check_id"),
            "manual_search_url": workspace().state.get("manual_search_url"),
            "waiting_for_login": workspace().state["waiting_for_login"],
            "boss_check_phase": workspace().state["boss_check_phase"],
            "boss_session_open": workspace().state["boss_check"] is not None,
            "boss_login_page_lost": _boss_login_lost(workspace().state),
            "boss_entry_returned": _boss_entry_returned(workspace().state),
            "current_platform": workspace().state.get("current_platform", "liepin"),
            "pending_review_count": get_pending_review_count(),
            "latest_pending_review_count": (get_pending_review_count("current")
                                            if workspace().state.get("last_review_session_id") else None),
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
    for space in tuple(workspaces.values()):
        state = space.state
        task = state.get("current_task")
        # Shutdown is an interruption, not the user's Stop action. Preserve the
        # checkpoint and let the task finally return its browser before closing it.
        if task and not task.done():
            if state.get("task_running"):
                message = ("工作台已停止运行，已保留 BS 任务进度。" if state["current_platform"] == "boss"
                           else "工作台已停止运行，已保留岗位和投递记录。")
                state.update(task_running=False, task_phase="interrupted", task_message=message)
                worker = state.get("current_applier")
                if worker:
                    worker.stop()
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        cleanup = [state.get(key) for key in ("driver_cleanup", "delivery_cleanup")]
        await asyncio.gather(*(work for work in cleanup if work and not work.done()), return_exceptions=True)
        browser = state.get("boss_check")
        if browser and not state.get("checking_browser"):
            await _close_boss_check(state, browser)
        await _close_kept_liepin_window(state)


app = FastAPI(title="MistFold", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Existing ECS deployments use a separate OS user and a verified upstream per account.
if not external_slot:
    app.include_router(auth.router)
else:
    @app.get("/api/auth/me")
    async def slot_identity(session: str = Header("", alias="X-Mistfold-Session")):
        if private_slot:
            if not re.fullmatch(r"[0-9a-f]{32}", session):
                raise HTTPException(401, "请重新登录")
            return JSONResponse({"external": True, "account": int(private_slot)},
                                headers={"X-Mistfold-Session": session})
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

        if private_slot:
            # The private gateway supplies the verified account and session. Fail closed
            # if a socket is misrouted or an older tab submits after an account change.
            if (ws or private_slot not in {"1", "2", "3"}
                    or conn.headers.get("x-mistfold-account") != private_slot):
                return await reject()
            if scope["method"] not in {"GET", "HEAD"}:
                view = conn.headers.get("x-mistfold-view")
                if not view or conn.headers.get("x-mistfold-session") != view:
                    return await reject()
        if not ws and not path.startswith(("/api", "/ws")):
            return await self.app(scope, receive, send)
        if not external_slot and not auth.same_origin(conn):
            return await reject()
        token = conn.cookies.get(auth.COOKIE)
        if not external_slot:
            # Cookies are shared across tabs. An old tab must not read, act on
            # or sign out the new session before it receives the change event.
            view = conn.headers.get("x-mistfold-view")
            if ws:
                protocol = next((p for p in scope.get("subprotocols", []) if p.startswith("mistfold.")), None)
                if protocol:
                    view = protocol.removeprefix("mistfold.")
                    scope["mistfold.protocol"] = protocol
            if view is not None and (not token or view != auth.view_marker(token)):
                return await reject()
        if path in {"/api/auth/login", "/api/auth/register", "/api/auth/logout", "/api/auth/me"} and not ws:
            return await self.app(scope, receive, private_send)
        user = ("slot", "") if external_slot else auth.identify(token)
        if not user:
            return await reject()
        # Cloud records are read-only, including any future action endpoints.
        if (external_slot and not ws and scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                and (scope["method"], path) not in CLOUD_WRITES):
            await JSONResponse({"detail": "请在本地工作台处理投递任务和记录"}, 403,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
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
    action: Literal["check", "open", "confirm", "close", "manual"] = "check"
    job_url: Optional[str] = None


class ResumeRequest(BaseModel):
    resume_key: str


class StopInterruptedRequest(BaseModel):
    # Other channels may only have an in-memory interruption, without a checkpoint.
    resume_key: Optional[str]


class LoginConfirmation(BaseModel):
    close_manual: bool = Field(default=False, strict=True)


def configure_boss_chrome_session(config: dict):
    """Use one persistent Chrome profile for BOSS manual login and normal delivery."""
    # Old local configs could send searches through an independent HTTP client.
    # Workbench searches must stay in the tab where the user signed in.
    config.setdefault("search", {}).update(boss_http_stable_mode=False, strict_browser_search=True,
                                            boss_ui_search=True)
    browser_cfg = config.setdefault("browser", {})
    browser_cfg["browser_type"] = "chrome"
    browser_cfg["headless"] = False
    browser_cfg["use_existing_browser"] = False
    browser_cfg["keep_task_tab"] = True
    # Page-specific waits check verification before every action. Do not block
    # on optional controls (e.g. a hidden city picker) between these checks.
    browser_cfg["implicit_wait_seconds"] = 0
    browser_cfg["attach_fallback_to_managed"] = False
    browser_cfg["user_data_dir"] = str(workspace().root / "boss_chrome_profile")
    return browser_cfg


def _boss_login_lost(state):
    progress = state["boss_progress"]
    return state["boss_login_page_lost"] or bool(progress and progress.login_page_lost)


def _boss_entry_returned(state):
    window = state["boss_check"]
    return (state["boss_check_phase"] == "blank" and window is not None
            and getattr(window, "boss_login_opened", False) is True)


def _set_boss_login_lost(state, lost):
    # A parked new tab can outlive Stop. A checkpoint can outlive the browser.
    # Neither is a signal that the account itself has been signed out.
    state["boss_login_page_lost"] = lost
    progress = state["boss_progress"]
    if (progress and progress.login_page_lost != lost
            and (state["task_running"] or state["interrupted_task_resumable"])):
        updated = progress.model_copy(update={"login_page_lost": lost})
        with closing(get_db()) as db, db:
            updated.save(db)
        progress.login_page_lost = lost


def _inspect_boss_session(browser, payload: BossCheckPayload, *, reuse=False) -> dict:
    # A check never constructs a delivery worker or launches a task.
    applier = JobApplier.__new__(JobApplier)
    applier.platform = "boss"
    applier.browser = browser
    try:
        if reuse and payload.action == "manual":
            browser.open_url(boss.LOGIN_URL, manual_login=True)
        elif not reuse and payload.action in {"open", "check", "manual"}:
            browser.init_driver()
            if payload.job_url:
                applier.ensure_boss_access(allow_login=True)
                browser.open_url(payload.job_url)
            else:
                applier.open_boss_session(manual=payload.action == "manual")
        result = applier.inspect_boss_page()
        # Do not accept a briefly visible account menu as a completed login.
        # Read only the current page, and stop on the first challenge or exit.
        while (result["logged_in"] and not result["blocked"] and not result["security_required"]
               and browser.boss_entry_settling() is True):
            time.sleep(0.5)
            result = applier.inspect_boss_page()
    except boss.BossSecurityStop as exc:
        return {"success": False, "status": boss.stop_kind(str(exc)), "message": str(exc)}
    except Exception:
        # Chrome can complete a redirect to a new-tab page while open_url
        # is still waiting for the site. Leave this live tab with the user.
        if browser.task_window_open() and browser.boss_page_blank() is True:
            return {"success": False, "status": "blank",
                    "message": "暂时无法确认 BS 登录状态。请检查原标签页。"}
        raise
    if result["blocked"]:
        status, message = "blocked", boss.BLOCKED
    elif result["security_required"]:
        status, message = "verification", boss.VERIFY
    elif browser.boss_page_blank() is True:
        status, message = "blank", "BS 页面未能显示，暂时无法判断登录状态。请在专用 Chrome 中检查页面。"
    elif not result["logged_in"]:
        status, message = "login_required", "请在 BS 窗口中完成登录后再确认。"
    elif payload.job_url and not result["chat_button_found"]:
        status, message = "unavailable", "已登录 BS，请在职位原文中确认能否沟通。"
    else:
        status, message = "ready", "BS 登录状态正常，本次检查未发送消息。"
    return {"success": status == "ready", "status": status, "message": message}


def _take_boss_window(state):
    """Transfer the workspace-owned WebDriver without creating or navigating a tab."""
    timer = state.pop("boss_check_timer", None)
    if timer:
        timer.cancel()
    browser = state["boss_check"]
    state.update(boss_check=None, boss_check_phase=None)
    return browser


def _keep_boss_window(state, browser, phase=None):
    timer = state.pop("boss_check_timer", None)
    if timer:
        timer.cancel()
    state.update(boss_check=browser, boss_check_phase=phase)
    # An outstanding manual login also watches for Chrome returning to a
    # new tab. No page requests, login probes or time-based shutdown.
    state["boss_check_timer"] = asyncio.get_running_loop().call_later(
        5, lambda: asyncio.create_task(_expire_boss_check(browser)))


async def _close_boss_check(state, browser):
    if state.get("boss_check") is browser:
        _take_boss_window(state)
        state["boss_login_page_lost"] = False
    await asyncio.to_thread(browser.close)


def _browser_work_pending(state):
    return any(state.get(key) and not state[key].done()
               for key in ("delivery_cleanup", "driver_cleanup"))


async def _boss_browser_call(fn, *args, **kwargs):
    """Keep the tab reserved until an in-flight driver command has returned."""
    worker = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        workspace().state["driver_cleanup"] = asyncio.gather(worker, return_exceptions=True)
        raise


async def _expire_boss_check(browser):
    state = workspace().state
    if state.get("boss_check") is not browser:
        return
    if state["checking_browser"] or state["task_running"] or _browser_work_pending(state):
        _keep_boss_window(state, browser, state["boss_check_phase"])
        return
    state["checking_browser"] = True
    phase = state["boss_check_phase"]
    was_lost = _boss_login_lost(state)
    try:
        if await asyncio.to_thread(browser.task_window_open):
            next_phase = phase
            if phase == "login_required" or (phase is None and not _boss_login_lost(state)):
                try:
                    address = await asyncio.to_thread(browser.get_current_url)
                except Exception:
                    # It can be unreadable during a redirect. Leave login intact.
                    address = None
                if isinstance(address, str) and address and Browser.is_blank_url(address) is True:
                    _set_boss_login_lost(state, True)
                    if phase == "login_required":
                        next_phase = "blank"
            _keep_boss_window(state, browser, next_phase)
        else:
            await _close_boss_check(state, browser)
    finally:
        state["checking_browser"] = False
        if (state.get("boss_check") is not browser or state["boss_check_phase"] != phase
                or was_lost != _boss_login_lost(state)):
            await publish_stats_update()


def save_apply_records(
    records: List[dict], session_id: Optional[str] = None, source: str = "crawler",
    target_city: Optional[str] = None, *, progress: Optional[BossProgress] = None
) -> int:
    if not records and progress is None:
        return 0
    # An empty but successfully loaded page is progress too. Do not advance
    # the in-memory cursor until both rows and cursor have committed.
    with closing(get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        saved = _insert_apply_records(db.cursor(), records, session_id, source, target_city)
        if progress:
            if progress.session_id != session_id or progress.search_done:
                raise ValueError("搜索进度已变化")
            progress.model_copy(update={"completed_pages": progress.completed_pages + 1}).save(db)
    if progress:
        progress.completed_pages += 1
    return saved


def _insert_apply_records(cursor, records, session_id, source, target_city):
    if not records:
        return 0
    # This runs on the event loop. Read history once for a whole search page
    # and extend the same index with accepted rows before the next comparison.
    seen = set()
    for url, company, title, status, error in cursor.execute(
        """SELECT job_url, company, job_title, status, error_message FROM apply_records
           WHERE status IN ('success','unconfirmed','failed','skipped','pending','approved')"""
    ):
        _remember_record(seen, url, company, title, status, error)

    saved = 0
    for rec in records:
        url, company, title = rec.get("job_url"), rec.get("company"), rec.get("job_title")
        if not seen.isdisjoint(_record_keys(url, company, title or rec.get("title"))):
            continue
        title, company = title or "未知职位", company or "未知公司"
        status, error = rec.get("status", "pending"), rec.get("error_message")
        applied_at = rec.get("applied_at") or format_shanghai()
        cursor.execute(
            """
            INSERT INTO apply_records
            (job_title, company, salary, location, score, status, message, job_url, applied_at, error_message, session_id, source, target_city, match_input, match_result)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title, company, rec.get("salary"), rec.get("location"), rec.get("score"),
                status, rec.get("message"), url, applied_at, error,
                session_id,
                source,
                target_city,
                json.dumps(rec["match_input"], ensure_ascii=False) if rec.get("match_input") else None,
                json.dumps(rec["match_result"], ensure_ascii=False) if rec.get("match_result") else None,
            ),
        )
        saved += 1
        _remember_record(seen, url, company, title, status, error)

    return saved


def _record_keys(url, company, title):
    url = str(url or "").strip()
    job_id = extract_job_id_from_url(url)
    if job_id:
        yield "id", job_id
    normalized_url = url.split("?", 1)[0]
    if normalized_url:
        yield "url", normalized_url
    company, title = str(company or "").strip(), str(title or "").strip()
    if company and title:
        yield "role", company, title


def _remember_record(seen, url, company, title, status, error):
    if is_contacted_record_status(status, error):
        seen.update(_record_keys(url, company, title))
    elif status in ("pending", "approved"):
        # Different uncontacted listings may share the same company and title.
        seen.update(_record_keys(url, None, None))


def is_contacted_record_status(status: str, error_message: str = "") -> bool:
    normalized_status = (status or "").strip().lower()
    if normalized_status in {"success", "unconfirmed"}:
        return True
    if normalized_status in {"failed", "skipped"}:
        return Database._is_contacted_error_message(error_message)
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
    record_id: int, status: str, error_message: Optional[str] = None, *,
    delivery_greeting: Optional[str] = None,
):
    # Commit the actual outgoing text, the outcome and the end of the
    # in-flight reservation together. An unopened chat has no sent text.
    if status not in {"success", "unconfirmed"} or not isinstance(delivery_greeting, str) or not delivery_greeting.strip():
        delivery_greeting = None
    with closing(get_db()) as db, db:
        db.execute(
            """UPDATE apply_records SET status = ?, error_message = ?, applied_at = ?,
                      message = COALESCE(?, message)
               WHERE id = ?""",
            (status, error_message, format_shanghai(), delivery_greeting, record_id),
        )
        delivery_guard.finish(db, record_id)


def extract_job_id_from_url(url: str) -> str:
    if not url:
        return ""
    if "/job_detail/" in url:
        return boss.job_id_from_url(url)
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


def boss_template(message):
    """Show and submit the same BS-only selection without touching history."""
    if not message:
        return message
    space = workspace(None)
    return boss.greeting_for(message, space.root if space else None)


def record_match_fields(raw):
    """Keep legacy rows without a snapshot distinct from unreadable saved data."""
    if raw is None:
        return {}
    try:
        fields = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(fields, dict):
        return None
    keys = ("description", "tags", "industry", "experience", "education")
    if any(not isinstance(fields.get(key, ""), str) for key in keys):
        return None
    keywords = fields.get("keywords", "")
    if not isinstance(keywords, str) and not (
        isinstance(keywords, list) and all(isinstance(word, str) for word in keywords)
    ):
        return None
    return {key: fields[key] for key in (*keys, "keywords") if key in fields}


def cached_boss_jobs(session_id):
    """Only unsent, still-pending matches from the original search."""
    for row in get_records_by_session_and_status(session_id, "pending"):
        if record_platform(row) != "boss":
            continue
        fields = record_match_fields(row["match_input"])
        if fields is None:
            continue
        yield {
            "job_id": extract_job_id_from_url(row["job_url"]), "url": row["job_url"],
            "title": row["job_title"], "company": row["company"], "location": row["location"],
            "salary": row["salary"], "score": row["score"], "_ai_message": boss_template(row["message"]) or "",
            **{key: fields.get(key, "") for key in ("education", "experience", "description")},
        }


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
    daily_statuses = OUTCOME_STATUSES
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
        # This is a read-only preview, never a shared LP/BS preference.
        selected = boss.greeting_for("", workspace().root)
        if selected != boss.DEFAULT_GREETING:
            config["apply"]["boss_saved_greeting"] = selected
        for preset in config["search"]["job_presets"]:
            preset["liepin_links"] = [
                liepin_search_url(keyword, preset["city_name"])
                for keyword in parse_keywords(preset["keywords"])
            ]
    return config


class PresetList(BaseModel):
    job_presets: List[dict]
    default_job_preset_id: str


class PresetUpdate(PresetList):
    previous: Optional[PresetList] = None


@app.put("/api/config/jobs")
async def update_presets(data: PresetUpdate):
    config = ensure_apply_defaults(load_config())
    search = config["search"]
    current = (search["job_presets"], search["default_job_preset_id"])
    search.update(data.model_dump(exclude={"previous"}), keywords="")
    ensure_apply_defaults(config)
    if len(search["job_presets"]) != len(data.job_presets):
        raise HTTPException(400, "请填写每个岗位的搜索关键词")
    if data.previous is not None:
        # A retried save may already have succeeded. Compare only editable fields,
        # excluding derived links and unrelated preferences.
        if (search["job_presets"], search["default_job_preset_id"]) == current:
            return {"success": True}
        previous = (normalize_job_presets(data.previous.job_presets), data.previous.default_job_preset_id)
        if previous != current:
            raise HTTPException(409, "搜索方案已在其他页面更新，请核对后再保存")
    save_config(config)
    return {"success": True}


@app.put("/api/config")
async def update_config(data: ConfigUpdate):
    return await _save_preferences(data.config, load_config())


@app.patch("/api/config")
async def patch_config(data: ConfigUpdate):
    # Merge only edited preferences. There is no await between reading the
    # latest settings and atomically replacing this account's config file.
    current = load_config()
    cfg = deepcopy(preferences(current))
    cfg["search"] = {}
    cfg["apply"].pop("resume_file", None)
    nested = {
        "ai": ("enabled", "max_message_length"),
        "salary_range": ("min", "max"),
        "delay_between": ("min", "max"),
        "experience": ("min", "max"),
        "keywords": ("required", "preferred", "exclude"),
        "blacklist": ("companies", "titles"),
    }
    for group in ("filter", "apply"):
        changes = data.config.get(group, {})
        if not isinstance(changes, dict):
            raise HTTPException(400, "配置格式有误，请刷新后重试")
        allowed = PREFERENCE_FIELDS[group] + (("ai",) if group == "apply" else ())
        for key, value in changes.items():
            if key not in allowed or key == "resume_file":
                continue
            if key in nested:
                if not isinstance(value, dict):
                    raise HTTPException(400, "配置格式有误，请刷新后重试")
                cfg[group].setdefault(key, {}).update({k: value[k] for k in nested[key] if k in value})
            else:
                cfg[group][key] = value
    result = await _save_preferences(cfg, current)
    return {**result, "config": await get_config()}


async def _save_preferences(cfg, current):
    try:
        for group, fields in (("apply", ("ai", "delay_between")), ("search", ()),
                              ("filter", ("salary_range", "experience", "keywords"))):
            if not isinstance(cfg[group], dict) or any(not isinstance(cfg[group][f], dict) for f in fields):
                raise ValueError
        if not isinstance(cfg["apply"].get("greeting", ""), str):
            raise ValueError
        filters = cfg["filter"]
        blacklist = filters.get("blacklist", {})
        if not isinstance(blacklist, dict):
            raise ValueError
        for words in (*filters["keywords"].values(), *blacklist.values(), filters.get("education", [])):
            if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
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
        persist_simulation()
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

    config = ensure_apply_defaults(load_config())
    workspace().resumes.mkdir(parents=True, exist_ok=True)
    safe_stem = (
        re.sub(r"[^\w.-]+", "_", Path(filename).stem).strip("._") or "resume"
    )
    safe_stem = safe_stem[:80].encode("utf-8")[:210].decode("utf-8", errors="ignore")
    saved_name = f"{uuid4().hex}_{safe_stem}{suffix}"
    saved_path = workspace().resumes / saved_name
    upload = saved_path.open("xb")
    try:
        with upload as f:
            f.write(data)
        config["apply"]["resume_file"] = str(saved_path.relative_to(BASE_DIR))
        save_config(config)
    except Exception:
        saved_path.unlink(missing_ok=True)
        raise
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
    if payload.job_url and not re.fullmatch(rf"https://www\.zhipin\.com/job_detail/{boss.JOB_ID_PATTERN}\.html(?:\?[^\s]*)?", payload.job_url):
        raise HTTPException(400, "请使用 BS 岗位详情链接")
    state = workspace().state
    if payload.job_url and payload.action != "check":
        raise HTTPException(400, "请单独检查职位链接")
    if external_slot:
        raise HTTPException(403, "请在本地工作台登录 BS")
    reopen = payload.action == "manual" and state["boss_check_phase"] == "blank"
    if reopen and _boss_entry_returned(state):
        raise HTTPException(409, "专用窗口再次离开 BS 页面，已停止重开。请在原标签页可用后检查登录。")
    require_idle(allow_login_window=reopen or payload.action in {"confirm", "close"})
    browser = state["boss_check"]
    reuse = browser is not None
    if payload.action in {"confirm", "close"} and not reuse:
        raise HTTPException(409, "专用窗口已关闭，请重新打开")
    if reuse and payload.job_url:
        raise HTTPException(409, "专用窗口正在使用，请先完成当前操作")
    if not reuse:
        config = load_config()
        config.setdefault("search", {})["platform"] = "boss"
        configure_boss_chrome_session(config)
        browser = Browser(config)
    state["checking_browser"] = True
    keep = False
    try:
        if payload.action == "close":
            return {"success": True, "status": "closed", "message": "已关闭 BS 专用窗口"}
        if reuse and not await asyncio.to_thread(browser.task_window_open):
            raise HTTPException(409, "原标签页已关闭，请重新打开专用窗口")
        # Confirmation and ordinary status checks never navigate. Only the
        # explicit manual action can open the login page on an empty tab.
        keep = reuse
        if reuse and payload.action == "manual" and not (reopen or _boss_login_lost(state)):
            payload = BossCheckPayload(action="confirm")
        result = await asyncio.to_thread(_inspect_boss_session, browser, payload, reuse=reuse)
        if reuse or payload.action != "check":
            if result["status"] == "blank":
                _set_boss_login_lost(state, True)
            elif result["status"] == "ready":
                browser.boss_login_opened = False
                if _boss_login_lost(state):
                    _set_boss_login_lost(state, False)
                    if state["task_message"] == BOSS_LOGIN_PAGE_LOST:
                        state["task_message"] = "已确认专用窗口登录成功。请核对投递记录后恢复任务。"
        if result["status"] != "blank":
            state["boss_profile_candidate"] = result["status"] == "ready"
        if reuse or payload.action != "check":
            phase = result["status"] if result["status"] in {"verification","login_required","blank"} else None
            _keep_boss_window(state, browser, phase)
            keep = True
            if phase:
                result["waiting"] = True
        return result
    except HTTPException:
        raise
    except BossProfileBusy:
        return {"success": False, "status": "profile_busy", "message": BOSS_PROFILE_HINT}
    except Exception:
        logger.exception("登录检测失败")
        raise HTTPException(503, "无法读取登录窗口，请重新检查登录")
    finally:
        try:
            if not keep:
                await _close_boss_check(state, browser)
        finally:
            state["checking_browser"] = False
            await publish_stats_update()


class MatchPart(BaseModel):
    label: str
    reason: str
    points: FiniteFloat
    limit: FiniteFloat


class PublicMatch(BaseModel):
    score: FiniteFloat
    ceiling: FiniteFloat
    threshold: FiniteFloat
    has_resume: bool
    has_jd: bool
    parts: list[MatchPart]
    gaps: list[str]


def public_record(row):
    # Adding a database column must never expose it in history or review.
    fields = dict(row)
    record = {key: fields[key] for key in (
        "id", "job_title", "company", "salary", "location", "score", "status",
        "message", "job_url", "applied_at",
    ) if key in fields}
    result = fields.get("match_result")
    if result:
        try:
            record["match"] = PublicMatch.model_validate_json(result, strict=True).model_dump()
        except ValidationError:
            # A damaged legacy score must not hide the entire page of records.
            pass
    reason = fields.get("error_message")
    platform = delivery_guard.platform_for_url(record.get("job_url"))
    if record.get("status") in {"failed", "unconfirmed"} and platform == "liepin":
        hint = delivery_guard.LP_INTERRUPTED if reason == delivery_guard.LP_INTERRUPTED else DELIVERY_HINTS.get(reason)
        if hint:
            record["failure_hint"] = hint
    if REAL_APPLY_AVAILABLE and platform == "boss":
        if record.get("status") in {"pending", "approved", "failed"} and "message" in record:
            record["message"] = boss_template(record["message"])
        if record.get("status") == "unconfirmed":
            record["failure_hint"] = boss.UNCONFIRMED
        elif record.get("status") in {"skipped", "failed"}:
            hint = boss_skip_hint(reason) if record["status"] == "skipped" else boss_failure_hint(reason)
            if hint:
                record["failure_hint"] = hint
    if fields.get("source") == LEGACY_MANUAL_SOURCE:
        record["manual_only"] = True
    if not platform:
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
            fields = record_match_fields(row["match_input"])
            if fields is None:
                if record_id is not None:
                    raise HTTPException(409, "无法读取该职位的资料，请重新搜索后再试")
                continue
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
        fields = record_match_fields(row["match_input"])
        if fields is None:
            raise HTTPException(409, "无法读取该职位的资料，请重新搜索后再试")
        return {"description": fields.get("description", "")}


@app.put("/api/records/{record_id}/description")
async def update_description(record_id: int, data: JobDescription):
    require_idle()
    if not await refresh_scores(record_id, data.description.strip()):
        raise HTTPException(409, "岗位已不在待确认列表，请刷新")
    return await get_record_detail(record_id)


def history_scope(date, platform, q):
    """Use exactly the same filters for the list and cross-page selection."""
    where, params = "", []
    if date:
        where += " AND date(applied_at) = ?"
        params.append(date)
    if platform:
        where += " AND record_platform(job_url) = ?"
        params.append(platform.strip().lower())
    term = (q or "").strip().lower()
    if term:
        # Literal substring search, including %, _ and quotation marks.
        where += """ AND (instr(lower(job_title), ?) > 0 OR instr(lower(company), ?) > 0
                          OR instr(lower(location), ?) > 0)"""
        params.extend([term] * 3)
    return where, params


@app.get("/api/records")
async def get_records(
    page: int = 1,
    page_size: int = 20,
    status: Optional[str] = None,
    date: Optional[str] = None,
    platform: Optional[str] = None,
    q: Optional[str] = None,
):
    page, page_size = normalize_pagination(page, page_size)
    offset = (page - 1) * page_size
    where, params = history_scope(date, platform, q)

    if status:
        status_norm = (status or "").strip().lower()
        if status_norm in ("retriable", "outcomes"):
            statuses = OUTCOME_STATUSES if status_norm == "outcomes" else RETRYABLE_RECORD_STATUSES
            placeholders = ",".join("?" for _ in statuses)
            where += f" AND status IN ({placeholders})"
            params.extend(statuses)
        else:
            where += " AND status = ?"
            params.append(status)

    with closing(get_db()) as db:
        db.execute("BEGIN")
        source = " FROM apply_records WHERE 1=1" + where
        total = db.execute("SELECT COUNT(*)" + source, params).fetchone()[0]
        rows = db.execute("SELECT *" + source + " ORDER BY applied_at DESC, id DESC LIMIT ? OFFSET ?",
                          [*params, page_size, offset])
        records = [public_record(row) for row in rows]

    return {
        "records": records,
        **({"search_applied": True} if q and q.strip() else {}),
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
    q: Optional[str] = None,
):
    where, params = history_scope(date, platform, q)
    query = "SELECT id FROM apply_records WHERE COALESCE(source, '') != ?" + where
    params.insert(0, LEGACY_MANUAL_SOURCE)

    # Match the filtered history list and the final dispatch check exactly.
    # A tracking query may mention another platform or contain a job URL.
    if not platform:
        query += " AND record_platform(job_url) IS NOT NULL"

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
            return {"record_ids": [], "total": 0}
    else:
        placeholders = ",".join("?" for _ in RETRYABLE_RECORD_STATUSES)
        query += f" AND status IN ({placeholders})"
        params.extend(RETRYABLE_RECORD_STATUSES)

    query += " ORDER BY applied_at DESC, id DESC"
    with closing(get_db()) as db:
        ids = [int(row[0]) for row in db.execute(query, params)]
    return {"record_ids": ids, "total": len(ids),
            **({"search_applied": True} if q and q.strip() else {})}


TaskKey = Annotated[Optional[str], Header(alias="X-Mistfold-Task")]


def _task_control_state(task_key):
    state = workspace().state
    if state["task_stopping"] or (task_key is not None and task_key != state["task_key"]):
        raise HTTPException(409, "任务已变化，请核对当前进度后再操作")
    return state


def require_idle(*, allow_login_window=False):
    state = workspace().state
    if state["task_stopping"]:
        raise HTTPException(409, "正在停止上一次任务，请稍后再试")
    task = state["current_task"]
    cleanup = state.get("driver_cleanup")
    if cleanup and not cleanup.done():
        raise HTTPException(409, "上次浏览器操作尚未结束，请稍后重试")
    delivery = state.get("delivery_cleanup")
    if delivery and not delivery.done():
        raise HTTPException(409, "上次投递尚未结束，请稍后再试")
    if state["boss_check_phase"] and not allow_login_window:
        if state["boss_check_phase"] == "blank":
            raise HTTPException(409, BOSS_LOGIN_REQUIRED)
        raise HTTPException(409, "请先在工作台确认或关闭 BS 登录窗口")
    if state["task_running"] or state["checking_browser"] or (task and not task.done()):
        raise HTTPException(409, "已有任务正在处理，请结束后再试")
    if not REAL_APPLY_AVAILABLE:
        raise HTTPException(503, "投递暂不可用，请稍后重试")


def boss_page_limit(task, cfg):
    return min(max(1, task.max_pages), max(1, int(cfg["search"].get("boss_max_pages_per_run") or 3)))


def boss_settings_id(cfg):
    # Do not mix pages scored under different filters, or resume with a
    # different resume or greeting. Keep credentials out of the checkpoint.
    rules = [cfg.get("filter"), *(cfg["apply"].get(k) for k in
              ("min_score", "resume_file", "greeting", "auto_greet", "daily_limit"))]
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def new_boss_progress(config, batch, cfg):
    return BossProgress(task=config.model_copy(), settings_id=boss_settings_id(cfg),
                        session_id=batch or "review_" + uuid4().hex,
                        keywords=[] if config.run_approved_only else parse_keywords(config.keywords),
                        max_pages=boss_page_limit(config, cfg))


def persist_simulation():
    progress = workspace().state.get("boss_progress")
    if progress and not progress.task.dry_run:
        progress.task.dry_run = True
        with closing(get_db()) as db, db:
            progress.save(db)


def restore_boss_progress():
    """Settle either platform's in-flight send, then offer any saved BS progress."""
    state = workspace().state
    if state["task_running"]:
        return
    with closing(get_db()) as db, db:
        uncertain = delivery_guard.recover(db)
        if uncertain:
            state["delivery_check_id"] = uncertain.record_id
        progress = task_progress.load(db) if not external_slot else None
        if not progress:
            if uncertain:
                hint = delivery_guard.LP_INTERRUPTED if uncertain.platform == "liepin" else boss.UNCONFIRMED
                state.update(current_platform=uncertain.platform, task_phase="interrupted",
                             task_message="上次发送结果待核实。" + hint)
            return
        resumable = progress.can_resume(db)
        if not resumable:
            task_progress.clear(db)
    approved = progress.task.run_approved_only
    message = "进度已保留。你可以核对账号和投递记录后继续，也可以停止本轮任务。"
    if progress.login_page_lost:
        message = BOSS_LOGIN_PAGE_LOST
    if not resumable:
        message = "上次 BS 任务已结束，请查看已保存的岗位和投递记录。"
    if uncertain and uncertain.platform == "boss":
        message = "上次发送中断，结果已标为待核实。" + boss.UNCONFIRMED
    state.update(current_platform="boss", task_phase="interrupted", task_message=message,
                 current_task_session_id=progress.session_id,
                 last_review_session_id=state["last_review_session_id"] if approved else progress.session_id,
                 last_batch=progress.session_id if approved else None,
                 interrupted_task_resumable=resumable, last_task_config=progress.task.model_dump(),
                 boss_progress=progress if resumable else None)


def _require_boss_page(config):
    if config.platform != "boss" or (config.run_approved_only and config.dry_run):
        return
    if _boss_login_lost(workspace().state):
        raise HTTPException(409, BOSS_LOGIN_REQUIRED)


async def _check_parked_boss_tab(platform):
    """Catch a tab that disappeared after the last check, before replacing any checkpoint."""
    state = workspace().state
    window = state.get("boss_check")
    if platform != "boss" or window is None or _boss_login_lost(state):
        return
    require_idle()
    state["checking_browser"] = True
    try:
        try:
            address = await _boss_browser_call(window.get_current_url)
        except Exception:
            raise HTTPException(409, "暂时无法读取 BS 专用窗口，请在工作台检查登录。") from None
        if isinstance(address, str) and window.is_blank_url(address) is True:
            _set_boss_login_lost(state, True)
    finally:
        state["checking_browser"] = False
    if _boss_login_lost(state):
        await publish_stats_update()
        raise HTTPException(409, BOSS_LOGIN_REQUIRED)


def queue_task(config, batch=None, *, restart=False, progress=None):
    # Reserve the workspace before yielding to another request. An explicit
    # selection always has its own batch, including when resumed after failure.
    state = workspace().state
    _require_boss_page(config)
    if not external_slot and progress is None:
        if config.platform == "boss":
            if restart and state["boss_progress"]:
                progress = state["boss_progress"].model_copy(update={
                    "task": config.model_copy(), "resume_key": uuid4().hex,
                })
            else:
                progress = new_boss_progress(config, batch, ensure_apply_defaults(load_config()))
        with closing(get_db()) as db, db:
            if progress:
                progress.save(db)
            else:
                task_progress.clear(db)
    state.update(task_key=uuid4().hex, boss_progress=progress,
                 task_running=True, task_paused=False, waiting_for_login=False,
                 login_confirmed=False, resume_phase="starting", phase_after_login=None,
                 interrupted_task_resumable=False, manual_search_url=None, current_platform=config.platform,
                 task_phase="starting", task_message="正在恢复上次任务" if restart else "任务准备启动",
                 logs=[], last_task_config=config.model_dump(), last_batch=batch,
                 current_task_session_id=progress.session_id if progress else batch, last_task_success_count=0,
                 last_delivery_counts=None, delivery_check_id=None)
    state["current_task"] = asyncio.create_task(run_apply_task(config, batch))


def record_platform(row):
    return delivery_guard.platform_for_url(row["job_url"])


async def process_selection(payload, action, task_key=None):
    ids = list(dict.fromkeys(payload.record_ids))
    if not ids:
        raise HTTPException(400, "请先选择岗位")
    if action != "rejected":
        _task_control_state(task_key)
        # Do not hold a write transaction across WebDriver I/O. Validate all
        # selected rows again under BEGIN IMMEDIATE before assigning a batch.
        if workspace().state.get("boss_check") is not None and not load_config()["apply"].get("dry_run"):
            with closing(get_db()) as db:
                first = db.execute("SELECT job_url FROM apply_records WHERE id=?", (ids[0],)).fetchone()
            if first:
                await _check_parked_boss_tab(record_platform(first))
                _task_control_state(task_key)
        require_idle()
    marks = ",".join("?" for _ in ids)
    with closing(get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(f"SELECT id,status,job_url,source FROM apply_records WHERE id IN ({marks})", ids).fetchall()
        eligible = MANUAL_ACTIONABLE_RECORD_STATUSES if action == "retry" else ("pending",)
        if len(rows) != len(ids) or any(row["status"] not in eligible for row in rows):
            raise HTTPException(409, "岗位状态已变化，请刷新后重新选择")
        if action == "rejected":
            db.execute(f"UPDATE apply_records SET status='rejected' WHERE id IN ({marks})", ids)
            return {"success": True, "updated": len(ids), "status": action}
        if any(row["source"] == LEGACY_MANUAL_SOURCE for row in rows):
            raise HTTPException(409, "手动导入的岗位请在 BS 官网沟通")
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
        _require_boss_page(task)
        batch = "selected_" + uuid4().hex
        # Keep only the pre-send chat timeout for an explicitly approved retry.
        db.execute(f"""UPDATE apply_records SET status='approved',session_id=?,
                    error_message=CASE WHEN status IN ('failed','approved') AND error_message=?
                                      THEN error_message ELSE NULL END
                    WHERE id IN ({marks})""", [batch, CHAT_NOT_READY, *ids])
        # Commit the selected IDs and their recovery point together.
        progress = None
        if platform == "boss" and not external_slot:
            progress = new_boss_progress(task, batch, ensure_apply_defaults(cfg))
            progress.save(db)
    queue_task(task, batch, progress=progress)
    label = "模拟投递" if dry else "投递"
    return {"success": True, "updated": len(ids), "status": "approved", "platform": platform,
            "auto_apply_started": True, "message": f"已开始{label} {len(ids)} 条岗位，可在工作台查看进度"}


@app.post("/api/boss/manual/{record_id}/sent")
async def mark_manual_sent(record_id: int):
    if external_slot:
        raise HTTPException(403, "请在本地工作台处理 BS 岗位")
    with closing(get_db()) as db, db:
        result = db.execute("""UPDATE apply_records SET status='success', applied_at=?
                               WHERE id=? AND source=? AND status='pending'""",
                            (format_shanghai(), record_id, LEGACY_MANUAL_SOURCE))
        if result.rowcount != 1:
            raise HTTPException(409, "此岗位已处理或状态已变化，请刷新列表")
    await publish_stats_update()
    return {"success": True}


@app.post("/api/records/{record_id}/confirm-delivery")
async def confirm_delivery(record_id: int):
    # This action never queues work or changes the original application time.
    with closing(get_db()) as db, db:
        changed = db.execute("""UPDATE apply_records SET status='success', error_message=NULL
                                WHERE id=? AND status='unconfirmed'""", (record_id,))
        if not changed.rowcount:
            raise HTTPException(409, "岗位状态已变化，请刷新后重新选择")
    state = workspace().state
    state["last_delivery_counts"] = None
    if state.get("delivery_check_id") == record_id:
        state["delivery_check_id"] = None
        if state["task_phase"] == "interrupted":
            state["task_message"] = "已根据你的核实更新投递记录。"
            if not state["interrupted_task_resumable"]:
                state["task_phase"] = "completed"
    await publish_stats_update()
    await broadcast_log("投递", "已根据你的核实更新 1 条投递记录，未重复发送。", "success")
    return {"success": True}


@app.post("/api/records/retry")
async def retry_records(payload: RetryRecordsPayload, task_key: TaskKey = None):
    result = await process_selection(payload, "retry", task_key)
    await publish_stats_update()
    return result


@app.get("/api/review/pending")
async def get_pending_review_jobs(limit: Optional[int] = None, scope: str = "all"):
    with closing(get_db()) as db:
        where, params = pending_review_filter(db, scope)
        query = f"""SELECT * FROM apply_records WHERE {where}
                    ORDER BY COALESCE(score, 0) DESC, applied_at DESC, id DESC"""
        if limit is not None and limit > 0:
            query += " LIMIT ?"
            params.append(limit)
        rows = [public_record(row) for row in db.execute(query, params)]
        return {"records": rows, "total": len(rows)}


@app.post("/api/review/decision")
async def decide_review_jobs(payload: ReviewDecisionPayload, task_key: TaskKey = None):
    if payload.decision not in ("approved", "rejected"):
        raise HTTPException(400, "请选择通过或忽略")
    result = await process_selection(payload, payload.decision, task_key)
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
    # The start dialog can be stale after editing settings in another tab.
    # Older clients omit some fields. Never use TaskConfig defaults in place
    # of this account's saved limits or silently apply a different selection.
    salary = cfg["filter"]["salary_range"]
    limits = {
        "min_score": int(cfg["apply"].get("min_score", 55)),
        "daily_limit": int(cfg["apply"].get("daily_limit", 0)),
        "salary_min": int(salary.get("min", 0)),
        "salary_max": int(salary.get("max", 0)),
    }
    if not config.run_approved_only and any(
        key in config.model_fields_set and getattr(config, key) != value
        for key, value in limits.items()
    ):
        raise HTTPException(409, "筛选或投递设置已变化，请刷新后重新确认")
    for key, value in limits.items():
        setattr(config, key, value)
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


# Older clients have no task key. New controls refer to the exact attempt
# displayed when the user opened the dialog, even for LP without a checkpoint.
@app.post("/api/task/start")
async def start_task(config: TaskConfig, task_key: TaskKey = None):
    _task_control_state(task_key)
    await _check_parked_boss_tab(config.platform)
    _task_control_state(task_key)
    require_idle()
    if config.run_approved_only:
        raise HTTPException(400, "请在投递记录中勾选待投递岗位")
    validate_task(config)
    queue_task(config)
    await publish_stats_update()
    return {"success": True, "message": "任务已启动"}


@app.post("/api/task/restart-last")
async def restart_last_task(payload: Optional[ResumeRequest] = None, task_key: TaskKey = None):
    state = _task_control_state(task_key)
    if state["interrupted_task_resumable"]:
        await _check_parked_boss_tab(state["current_platform"])
        _task_control_state(task_key)
    require_idle()
    if not state["interrupted_task_resumable"] or not state["last_task_config"]:
        raise HTTPException(409, "没有可恢复的中断任务")
    config = TaskConfig(**state["last_task_config"])
    progress = state.get("boss_progress")
    if (progress or payload) and (not progress or not payload or payload.resume_key != progress.resume_key):
        raise HTTPException(409, "上次任务已变化，请刷新后重新确认")
    validate_task(config)
    if progress:
        cfg = ensure_apply_defaults(load_config())
        if (progress.settings_id != boss_settings_id(cfg)
                or (not config.run_approved_only and
                    (progress.max_pages != boss_page_limit(config, cfg)
                     or progress.keywords != parse_keywords(config.keywords)))):
            raise HTTPException(409, "筛选或投递设置已变化，请开始新任务")
        with closing(get_db()) as db, db:
            resumable = progress.can_resume(db)
            if not resumable:
                task_progress.clear(db)
        if not resumable:
            state.update(boss_progress=None, interrupted_task_resumable=False)
            await publish_stats_update()
            raise HTTPException(409, "没有剩余任务，请查看岗位和投递记录")
    if config.run_approved_only and not get_records_by_session_and_status(state.get("last_batch"), "approved", 1):
        state["interrupted_task_resumable"] = False
        await publish_stats_update()
        raise HTTPException(409, "上次选择的岗位已处理，请查看投递记录")
    queue_task(config, state.get("last_batch"), restart=True)
    await publish_stats_update()
    return {"success": True, "message": "正在恢复上次中断任务"}


@app.post("/api/task/pause")
async def pause_task(task_key: TaskKey = None):
    state = _task_control_state(task_key)
    if not state["task_running"]:
        return {"success": False, "message": "没有运行中的任务"}

    if state["waiting_for_login"]:
        return {"success": False, "message": "请先完成登录，或停止当前任务"}
    state["task_paused"] = True
    current_phase = str(state.get("task_phase") or "").strip() or "running"
    if current_phase not in {"paused", "waiting_login", "stopped", "completed", "idle"}:
        state["resume_phase"] = current_phase
    await set_task_phase("paused", "任务已暂停")
    await broadcast_log("系统", "任务已暂停")
    return {"success": True, "message": "任务已暂停"}


@app.post("/api/task/resume")
async def resume_task(task_key: TaskKey = None):
    state = _task_control_state(task_key)
    if not state["task_running"] or not state["task_paused"]:
        return {"success": False, "message": "没有可恢复的任务"}

    state["task_paused"] = False
    restore_phase = str(state.get("resume_phase") or "").strip() or "running"
    await set_task_phase(restore_phase, "任务已恢复")
    await broadcast_log("系统", "任务已恢复")
    return {"success": True, "message": "任务已恢复"}


@app.post("/api/task/stop")
async def stop_task(payload: Optional[StopInterruptedRequest] = None, task_key: TaskKey = None):
    state = _task_control_state(task_key)
    progress = state["boss_progress"]
    active = state["task_running"] or state["task_paused"] or state["waiting_for_login"]
    if payload is not None:
        if (state["task_phase"] != "interrupted" or not state["interrupted_task_resumable"]
                or active or payload.resume_key != (progress.resume_key if progress else None)):
            raise HTTPException(409, "任务已变化，请刷新后再确认")
    elif task_key is not None and not active:
        # A running task may have completed or interrupted while the dialog was open.
        raise HTTPException(409, "任务已变化，请核对当前进度后再操作")

    # Reserve the workspace until all cleanup and the final notification finish.
    # Never look up a replacement task after awaiting the previous window's close.
    task = state["current_task"]
    worker = state["current_applier"]
    browser = state["current_browser"] if state["current_platform"] != "boss" else None
    had_running_task = bool(active or task or worker or state["current_browser"])
    message = "已停止中断任务，已保留岗位和投递记录。" if payload is not None else "任务已停止"
    if progress:
        with closing(get_db()) as db, db:
            task_progress.clear(db)
    state.update(task_stopping=True, task_key=uuid4().hex, task_phase="stopped", task_message=message,
                 task_running=False, task_paused=False, waiting_for_login=False, login_confirmed=False,
                 resume_phase="idle", phase_after_login=None, manual_search_url=None,
                 interrupted_task_resumable=False, boss_progress=None, last_task_config=None,
                 last_batch=None, current_applier=None)
    try:
        if worker:
            try:
                worker.stop()
            except Exception:
                logger.exception("停止投递时发生错误")
        if browser is not None:
            state["current_browser"] = None
        if task:
            if payload is None:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if state["current_task"] is task:
                state["current_task"] = None
        if browser is not None:
            try:
                await asyncio.to_thread(browser.close)
            except Exception:
                logger.exception("关闭 LP 窗口失败")
        await _close_kept_liepin_window(state)
        if payload is None:
            await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))
        await set_task_phase("stopped", message)
        await broadcast_log("系统", message)
        return {"success": True, "message": message if payload is not None or had_running_task else "已执行停止清理"}
    finally:
        state["task_stopping"] = False


@app.get("/api/task/status")
async def get_task_status():
    return {
        "running": workspace().state["task_running"],
        "paused": workspace().state["task_paused"],
        "logs": workspace().state["logs"][-100:],
        "waiting_for_login": workspace().state["waiting_for_login"],
    }


@app.post("/api/task/confirm-login")
async def confirm_login(payload: Optional[LoginConfirmation] = None,
                        x_bs_login_phase: Optional[str] = Header(None),
                        task_key: TaskKey = None):
    state = _task_control_state(task_key)
    if payload is not None and payload.close_manual:
        raise HTTPException(409, "登录方式已更新，请刷新工作台")
    if x_bs_login_phase == "initial" and state["task_phase"] not in _INITIAL_BOSS_PHASES:
        # The automatic check may have completed while the click was in flight.
        # A stale click must never acknowledge a later security challenge.
        return {"success": True, "message": "登录步骤已变化，请查看当前进度"}
    if not state["waiting_for_login"]:
        return {"success": False, "message": "当前不在等待登录状态"}

    workspace().state["login_confirmed"] = True
    workspace().state["waiting_for_login"] = False
    restore_phase = (
        str(workspace().state.get("phase_after_login") or "").strip()
        or str(workspace().state.get("resume_phase") or "").strip()
        or "running"
    )
    if workspace().state["current_platform"] == "boss":
        await set_task_phase("authenticating", "正在重新检查 BS 状态")
        return {"success": True, "message": "正在重新检查 BS 状态"}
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
    if workspace().state["current_platform"] == "boss":
        logger.info("BS 任务阶段 {}", phase)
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
            "403.html",
            "限制访问",
            "账户存在异常行为",
            "已暂时被禁止使用",
            boss.LOGIN,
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
    # URL query strings can contain another platform's domain. Only fall
    # back to the original source for older records with no usable job link.
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM apply_records
        WHERE status IN ('success','unconfirmed') AND applied_at >= ?
          AND (
            record_platform(job_url) = ?
            OR (record_platform(job_url) IS NULL AND LOWER(COALESCE(source, '')) LIKE ?)
          )
        """,
        (start_at, platform, f"%{platform}%"),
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


_BOSS_RECHECK = {
    "verification": ("waiting_verification", boss.VERIFY, "仍未通过 BS 安全验证。"),
    "login_required": ("waiting_boss_relogin", "请在当前 BS 窗口确认登录或完成验证。", "仍未确认 BS 登录状态。"),
    "unavailable": ("waiting_boss_blank", "BS 页面空白，暂时无法判断登录状态。", "仍未显示 BS 页面，暂时无法判断登录状态。"),
}


def _check_current_boss_window(applier):
    """Inspect the same tab only after the user requests a check."""
    try:
        if applier.boss_logged_in():
            return "cleared"
        return boss.BLANK if applier.browser.boss_page_blank() is True else boss.LOGIN
    except boss.BossSecurityStop as exc:
        return str(exc)
    except Exception:
        return boss.BLANK


async def wait_for_boss_recheck(applier, reason):
    """Hold the original task window. Never navigate, resume or retry a delivery."""
    state = workspace().state
    browser = applier.browser

    async def prompt(*, repeated=False):
        phase, initial, again = _BOSS_RECHECK[boss.stop_kind(reason)]
        message = again if repeated else initial
        state.update(waiting_for_login=True, login_confirmed=False, phase_after_login="interrupted")
        await set_task_phase(phase, message, "boss")
        await broadcast_log("系统", message, "warning")
        await workspace().manager.broadcast(
            json.dumps({"type": "login_required", "data": {"message": message}})
        )

    try:
        if not await _boss_browser_call(browser.task_window_open):
            return reason
        await prompt()
        await broadcast_log("系统", "请在原窗口处理页面提示。检查通过后本轮结束，不会自动重试。", "warning")
        blanks = 0
        previous_empty = None
        # A challenge belongs to the user. Only check that the original tab
        # still exists until the user explicitly requests a verification check.
        deadline = None if boss.stop_kind(reason) == "verification" else time.monotonic() + 300
        while True:
            await asyncio.sleep(1)
            if not state["task_running"] or not await _boss_browser_call(browser.task_window_open):
                return reason
            if state["login_confirmed"]:
                reason = await _boss_browser_call(_check_current_boss_window, applier)
                if boss.stop_kind(reason) not in _BOSS_RECHECK:
                    return reason
                if boss.stop_kind(reason) == "verification":
                    deadline = None
                elif deadline is None:
                    deadline = time.monotonic() + 300
                blanks = 0
                previous_empty = None
                await prompt(repeated=True)
            elif boss.stop_kind(reason) in {"login_required", "unavailable"}:
                # A login redirect can leave the tab open but remove its contents.
                # Keep the normal grace period on a loading site. Two matching
                # empty browser addresses mean the user has no page to act on.
                try:
                    address = await _boss_browser_call(browser.get_current_url)
                except Exception:
                    address = None
                if isinstance(address, str) and address and browser.is_blank_url(address) is True:
                    if previous_empty == address and not state["login_confirmed"]:
                        _set_boss_login_lost(state, True)
                        return boss.BLANK
                    previous_empty = address
                else:
                    previous_empty = None
                if boss.stop_kind(reason) == "login_required":
                    blank = await _boss_browser_call(browser.boss_page_blank)
                    blanks = blanks + 1 if blank is True else 0
                    if blanks >= 2 and not state["login_confirmed"]:
                        reason = boss.BLANK
                        await prompt()
            if deadline is not None and time.monotonic() >= deadline:
                break
        logger.info("BS 页面确认等待超时 {}", boss.stop_kind(reason))
        await broadcast_log("系统", "等待确认已满 5 分钟，本轮已停止。", "warning")
        return reason
    finally:
        state.update(waiting_for_login=False, login_confirmed=False, phase_after_login=None)
        await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))


async def stop_platform_task_for_security(platform: str, reason: str):
    platform_name = PLATFORM_LABELS[platform]
    batch = workspace().state.get("last_batch")
    progress = workspace().state.get("boss_progress")
    if progress:
        with closing(get_db()) as db:
            resumable = progress.can_resume(db)
    else:
        resumable = not batch or bool(get_records_by_session_and_status(batch, "approved", 1))
    workspace().state["interrupted_task_resumable"] = resumable
    if platform == "boss":
        kind = boss.stop_kind(reason)
        logger.info("BS 任务中断原因 {}", "cleared" if reason == "cleared" else kind or "unknown")
        # A blank page cannot invalidate an earlier successful login check.
        # The next explicitly started task still rechecks the profile on BS.
        if kind != "unavailable":
            workspace().state["boss_profile_candidate"] = reason == "cleared"
        message = {"blocked": boss.BLOCKED, "login_required": boss.LOGIN, "unavailable": boss.BLANK}.get(
            kind, "请先在 BS 完成安全验证。"
        )
        if reason == "cleared":
            message = "当前页面已确认登录 BS，本轮已结束。"
        elif kind == "unavailable" and _boss_login_lost(workspace().state):
            message = BOSS_LOGIN_PAGE_LOST if resumable else "BS 页面已关闭，本轮已结束。请核对投递记录。"
        elif kind == "unavailable" and workspace().state["boss_profile_candidate"]:
            message = "BS 已通过登录检查，但后续页面未能显示。本轮已停止，请核对账号状态后手动恢复任务。"
        if kind != "unavailable":
            message += "请核对投递记录后再恢复任务。" if resumable else "请查看投递记录。"
    else:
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
        "准备查找沟通按钮": "正在检查该职位是否可以沟通",
        "已找到沟通按钮，准备点击": "已找到沟通入口，正在核对所选岗位",
        "正在核对会话职位": "正在核对聊天窗口和职位",
        "等待聊天窗口出现": "正在核对聊天窗口和职位",
        "准备发送招呼语": "已进入目标会话，正在准备招呼语",
        "正在消息列表核对新会话": "正在 BS 消息中核对新会话",
        "正在核对常用语": "正在比对 BS 常用语和已确认的模板",
        "正在填写已确认的招呼语": "正在填写已确认的招呼语",
        "正在发送招呼语": "正在发送招呼语",
        "正在核对招呼语发送结果": "正在核对招呼语是否已发出",
    }
    if workspace().state["current_platform"] == "liepin":
        milestones.update({
            "正在检查猎聘聊天窗口中的简历投递入口": "正在检查简历投递入口",
            "准备发送简历": "正在发送简历",
            "正在核对简历发送结果": "正在核对简历发送结果",
            "准备在聊天窗口中发送简历": "正在发送简历",
            "准备先选择并发送简历": "正在发送简历",
        })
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


async def run_apply_job_with_heartbeat(applier, job: dict, company: str, title: str,
                                       *, record_id=None, claim_pending=False):
    # A task may have been searching or waiting for login when the user
    # switched to simulation, before its worker had even been created.
    task_config = workspace().state.get("last_task_config") or {}
    if task_config.get("dry_run") or load_config()["apply"].get("dry_run"):
        task_config["dry_run"] = True
        applier.dry_run = True
        persist_simulation()
    if record_id is not None:
        # Claim only this row, after any UI/log awaits. Commit the in-flight
        # marker before the browser can start a real BS interaction.
        session_id = workspace().state["current_task_session_id"]
        with closing(get_db()) as db, db:
            if claim_pending:
                claimed = db.execute(
                    """UPDATE apply_records SET status='approved'
                       WHERE id=? AND session_id=? AND status='pending' AND COALESCE(source,'')!=?""",
                    (record_id, session_id, LEGACY_MANUAL_SOURCE),
                ).rowcount
                if not claimed:
                    return None
            if task_config.get("platform") == "boss" and not task_config.get("dry_run"):
                delivery_guard.begin(db, record_id, session_id, attempted_at=format_shanghai())
        if task_config.get("platform") == "liepin":
            # Unlike a send, a verification or sign-out before the first click
            # should leave the approval usable. The worker calls this hook only
            # after validating the exact LP job and the current page.
            def reserve_liepin_contact():
                with closing(get_db()) as db, db:
                    # Serialize against cancellation cleanup. A late worker may
                    # not create a new reservation after recover() has returned.
                    db.execute("BEGIN IMMEDIATE")
                    state = workspace().state
                    if not state["task_running"] or state["current_applier"] is not applier:
                        raise RuntimeError("任务已停止")
                    delivery_guard.begin(db, record_id, session_id, platform="liepin",
                                         attempted_at=format_shanghai())

            applier.before_liepin_contact = reserve_liepin_contact
    task = asyncio.create_task(asyncio.to_thread(applier.apply_job, job))
    # Stopping the async task cannot stop an in-flight browser thread. Keep
    # this workspace busy until it returns, even if cancelled during logging.
    workspace().state["delivery_cleanup"] = asyncio.gather(task, return_exceptions=True)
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


def boss_failure_hint(reason):
    hints = {
        boss.MISSING_RESUME: "上次因缺少简历未发送。现在 BS 只发送招呼语，可以重新确认投递。",
        boss.NO_BUTTON: "未找到可用的沟通按钮，本次未发送。请在 BS 职位页确认可以沟通后重试。",
        boss.AMBIGUOUS_BUTTON: "无法确定哪个沟通按钮对应所选岗位，本次未发送。请在 BS 职位页核对后重试。",
        boss.WRONG_JOB: "无法确认打开的是所选岗位，本次未发送。请核对 BS 职位链接。",
    }
    if reason in hints:
        return hints[reason]
    return {"verification": boss.VERIFY, "blocked": boss.BLOCKED, "login_required": boss.LOGIN,
            "unavailable": boss.BLANK}.get(boss.stop_kind(reason or ""))


def boss_skip_hint(reason):
    if reason == "沟通状态已变化，请核对职位":
        return "职位的沟通状态发生变化，本次未发送。请在 BS 职位页核对。"
    if reason == "当前职位不可沟通":
        return "该职位当前无法沟通，本次未发送。请在 BS 查看招聘状态。"
    if (reason or "").startswith("已与招聘方沟通"):
        return "已与招聘方沟通过，本次未重复发送。请在 BS 查看聊天记录。"
    if "已投递过" in (reason or "") or "成功投递记录" in (reason or ""):
        return "已有投递或沟通记录，本次未重复发送。请在 BS 查看聊天记录。"
    return None


def delivery_failure_message(platform, company, title, reason):
    hint = DELIVERY_HINTS.get(reason) if platform == "liepin" else boss_failure_hint(reason)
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
    if workspace().state["current_platform"] == "boss":
        hint = boss_skip_hint(reason)
        if hint:
            await broadcast_log("投递", f"已跳过 {label}。{hint}", "warning")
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
    fields = record_match_fields(row.get("match_input"))
    if fields is None:
        return False, "无法读取该职位的资料，请重新搜索后再试"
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


_INITIAL_BOSS_PHASES = {"waiting_boss_login", "waiting_boss_login_blank"}


async def start_browser(config, *, public_search=False, prepared=None):
    state = workspace().state
    if not public_search and config.get("browser", {}).get("keep_task_tab"):
        if external_slot:
            raise RuntimeError("请在本地工作台使用 BS")
        existing = _take_boss_window(state)
        state["boss_window_reused"] = existing is not None
        if existing is not None:
            state["current_browser"] = existing
            await broadcast_log("系统", "正在使用已打开的 BS 专用窗口")
            return existing
    if public_search:
        # Use a visible, dedicated search profile so clearance cookies persist
        # across searches without touching the signed-in delivery profile.
        config = public_search_config(config, profile_dir=str(workspace().root / "liepin_search_profile"))
    kept = state.get("liepin_window")
    if kept is not None and not config.get("browser", {}).get("keep_task_tab"):
        if kept.get("profile") == _liepin_profile_key(config):
            state["liepin_window"] = None
            browser = kept.get("browser")
            if browser is not None:
                if await asyncio.to_thread(browser.is_session_alive):
                    state["current_browser"] = browser
                    await broadcast_log("系统", "正在使用已打开的 LP 窗口")
                    return browser
                await asyncio.to_thread(browser.close)
    if public_search:
        await broadcast_log("系统", "正在打开 LP 搜索窗口，请稍候")
    elif config.get("browser", {}).get("headless"):
        await broadcast_log("系统", "正在后台准备投递")
    else:
        await broadcast_log("系统", "正在打开浏览器，请稍候")
    browser = prepared if prepared is not None else Browser(config)
    # Cancelling a coroutine cannot stop an in-flight WebDriver startup.
    # Keep this account busy until the background thread releases its profile.
    worker = asyncio.create_task(asyncio.to_thread(browser.init_driver))
    try:
        await asyncio.wait_for(asyncio.shield(worker), timeout=180)
    except BossProfileBusy:
        # No new driver was created. The existing Chrome belongs to another process.
        raise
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
    if not config.get("browser", {}).get("headless"):
        await broadcast_log("系统", "浏览器已打开")
    return browser


def _liepin_profile_key(config):
    path = str(config.get("browser", {}).get("user_data_dir") or "").strip()
    return os.path.abspath(os.path.expanduser(path)) if path else ""


async def _close_kept_liepin_window(state):
    kept = state.pop("liepin_window", None)
    if not kept:
        return
    browser = kept.get("browser")
    if browser is not None:
        try:
            await asyncio.to_thread(browser.close)
        except Exception:
            logger.exception("关闭已保留的 LP 窗口失败")


async def run_apply_task(config: TaskConfig, batch=None):
    if not REAL_APPLY_AVAILABLE:
        await broadcast_log("错误", "暂时无法投递，请稍后再试", "error")
        workspace().state["task_running"] = False
        return

    async def run_real_apply():
        interrupted_reason: Optional[str] = None
        outcomes = dict(success=0, dry_run=0, unconfirmed=0, failed=0, skipped=0)
        try:
            platform = (config.platform or "boss").strip().lower()
            if platform not in {"boss", "liepin"}:
                platform = "boss"
            platform_name = PLATFORM_LABELS[platform]

            async def record_success(record_id, job, company, title):
                update_apply_record_status(record_id, "success", delivery_greeting=(
                    job.get("_delivery_greeting") if platform == "boss" else None
                ))
                state = workspace().state
                state["last_task_success_count"] = int(state.get("last_task_success_count") or 0) + 1
                message = f"已成功投递 {job_label(company, title)}"
                if platform == "boss":
                    message += "，招呼语已发出"
                await broadcast_log("投递", message, "success")

            async def record_unconfirmed(record_id, job, applier, company, title):
                reason = get_apply_failure_reason(applier)
                update_apply_record_status(record_id, "unconfirmed", reason, delivery_greeting=(
                    job.get("_delivery_greeting") if platform == "boss" else None
                ))
                hint = boss.UNCONFIRMED if platform == "boss" else "请在 LP 核对投递记录，系统不会重复发送。"
                await broadcast_log("投递", f"待核实 {job_label(company, title)}。{hint}", "warning")

            async def finish_delivery():
                pending = get_pending_review_count()
                labels = {"success": "已投递", "dry_run": "已模拟", "failed": "失败", "unconfirmed": "待核实", "skipped": "已跳过"}
                parts = [f"{labels[key]} {count} 个" for key, count in outcomes.items() if count]
                if pending:
                    parts.append(f"待确认 {pending} 个")
                summary = "，".join(parts) or "没有需要继续处理的岗位"
                await set_task_phase("review_pending" if pending else "completed", summary, platform)
                await broadcast_log("投递", summary, "warning" if outcomes["failed"] or outcomes["unconfirmed"] else "info")

            async def wait_for_liepin_login(applier, next_phase) -> bool:
                state = workspace().state
                state.update(phase_after_login=next_phase, waiting_for_login=True, login_confirmed=False)
                message = f"请在浏览器中登录 {platform_name}"
                await set_task_phase("waiting_login", message, platform)
                await broadcast_log("系统", message, "warning")
                await broadcast_log("系统", "登录后将自动继续，也可点击「已登录，继续」", "warning")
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
                        if elapsed % 3 == 0:
                            if await asyncio.to_thread(applier.liepin_logged_in):
                                state["login_confirmed"] = True
                                await broadcast_log("系统", "检测到已登录，自动继续执行", "success")
                                return True
                        if elapsed % 30 == 0:
                            await broadcast_log("系统", f"正在等待登录，已等待 {elapsed} 秒，最多等待 300 秒")
                finally:
                    state["waiting_for_login"] = False
                    await workspace().manager.broadcast(json.dumps({"type": "login_resolved"}))

                await broadcast_log("系统", "登录等待超时，请重新启动任务", "warning")
                await set_task_phase("stopped", "登录等待超时，任务已停止", platform)
                return False

            async def prepare_boss(applier, next_phase, *, job_url=None):
                """Sign in and start work on the same browser and tab. Never drive the form."""
                state = workspace().state
                window = applier.browser
                state.update(boss_profile_candidate=False, login_confirmed=False)
                direct_entry = job_url and not state["boss_window_reused"]
                message = "正在打开所选职位并检查 BS 登录状态" if direct_entry else "正在检查 BS 登录状态"
                await set_task_phase("authenticating", message, platform)
                try:
                    if not state["boss_window_reused"]:
                        try:
                            if job_url:
                                await _boss_browser_call(applier.open_boss_session, job_url=job_url)
                            else:
                                await _boss_browser_call(applier.open_boss_session)
                        except boss.BossSecurityStop:
                            raise
                        except Exception:
                            # A redirect to Chrome's new-tab page may have caused
                            # the initial page load to time out. Keep it available.
                            if await _boss_browser_call(window.boss_page_blank) is not True:
                                raise
                    previous_blank = None
                    while state["task_running"]:
                        if not await _boss_browser_call(window.task_window_open):
                            hint = "BS 窗口已关闭，请先手动登录再恢复任务。"
                            break
                        requested = state["login_confirmed"]
                        state["login_confirmed"] = False
                        if await _boss_browser_call(applier.boss_logged_in):
                            if not state["task_running"]:
                                return False
                            if window.boss_entry_settling() is True:
                                # Re-evaluate after settling. Cancel remains responsive
                                # and the original page is free to navigate at any time.
                                await asyncio.sleep(0.5)
                                continue
                            state.update(boss_profile_candidate=True, waiting_for_login=False)
                            await set_task_phase(next_phase, "已确认 BS 登录状态", platform)
                            return True
                        blank = await _boss_browser_call(window.boss_page_blank) is True
                        address = await _boss_browser_call(window.get_current_url) if blank else None
                        # A transient blank can occur during a normal redirect. If
                        # Chrome is still outside the site on the next observation,
                        # preserve the checkpoint and leave the tab alone.
                        if (blank and isinstance(address, str) and address == previous_blank
                                and window.is_blank_url(address) is True):
                            hint = BOSS_LOGIN_PAGE_LOST
                            _set_boss_login_lost(state, True)
                            break
                        previous_blank = address
                        phase = "waiting_boss_login_blank" if blank else "waiting_boss_login"
                        if requested or state["task_phase"] != phase:
                            message = ("BS 页面暂未显示，正在检查当前标签页。" if blank
                                       else "请在专用 Chrome 中登录 BS，登录后会在原标签页继续。")
                            if requested:
                                message = "仍未确认 BS 登录状态。" + message
                            state["waiting_for_login"] = True
                            await set_task_phase(phase, message, platform)
                            await broadcast_log("系统", message, "warning")
                        for _ in range(2):
                            if state["login_confirmed"] or not state["task_running"]:
                                break
                            await asyncio.sleep(1)
                    else:
                        return False
                except boss.BossSecurityStop:
                    raise
                except Exception:
                    hint = "暂时无法检查 BS 页面，请核对专用窗口中的账号状态后再恢复任务。"
                finally:
                    state.update(waiting_for_login=False, login_confirmed=False)
                state["interrupted_task_resumable"] = True
                await set_task_phase("interrupted", hint, platform)
                await broadcast_log("系统", hint, "warning")
                return False

            async def handle_security_stop(reason):
                # Keep the original page visible. While waiting, only the user's
                # acknowledgement or cancellation can advance this task.
                state = workspace().state
                applier = state.get("current_applier")
                if platform == "boss" and not boss.stop_kind(reason) and is_security_verification_reason(reason):
                    reason = boss.BLOCKED if "403.html" in reason else boss.VERIFY
                if (platform == "boss" and boss.stop_kind(reason) in _BOSS_RECHECK
                        and applier is not None and state.get("current_browser") is not None):
                    reason = await wait_for_boss_recheck(applier, reason)
                    if not state["task_running"]:
                        return
                if platform != "boss" and is_security_verification_reason(reason):
                    state["keep_liepin_window"] = True
                await stop_platform_task_for_security(platform, reason)

            async def prepare_delivery(full_config, db, url, next_phase):
                async def open_session(visible=True):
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
                if not await wait_for_liepin_login(applier, next_phase):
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
                        full_config["apply"].get("min_score", 55),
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
                    # Construct the worker for local checks, but do not open Chrome
                    # (or take a parked login tab) for duplicates or a simulation.
                    browser = workspace().state["boss_check"] or Browser(full_config)
                    applier = JobApplier(full_config, browser, db)
                    applier.set_progress_callback(
                        make_progress_callback(asyncio.get_running_loop())
                    )
                    workspace().state["current_applier"] = applier

                platform_policy = get_platform_apply_policy(full_config, platform)
                boss_prepared = False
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
                            return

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
                    if platform == "boss":
                        # Keep the template shown at review, including the
                        # replacement for the old built-in attachment wording.
                        job["_reviewed_greeting"] = job["_ai_message"] = boss_template(job["_ai_message"])

                    await broadcast_log("投递", f"正在处理 {job_label(company, title)}")
                    simulation = config.dry_run or (workspace().state.get("last_task_config") or {}).get("dry_run")
                    if platform == "boss" and not simulation:
                        # Validate each approved link before a delivery claim. A local
                        # rejection needs neither Chrome nor a platform request.
                        if not await asyncio.to_thread(applier.boss_job_ready, job):
                            if applier.last_skip_reason:
                                reason = get_apply_skip_reason(applier)
                                outcomes["skipped"] += 1
                                update_apply_record_status(rid, "skipped", reason)
                                await report_skipped_job(company, title, "skipped", reason)
                            else:
                                reason = get_apply_failure_reason(applier)
                                outcomes["failed"] += 1
                                update_apply_record_status(rid, "failed", reason)
                                await broadcast_log(
                                    "投递", delivery_failure_message(platform, company, title, reason), "error"
                                )
                            continue
                        if not boss_prepared:
                            await start_browser(full_config, prepared=browser)
                            if not await prepare_boss(applier, "applying_approved", job_url=job_url):
                                return
                            boss_prepared = True
                        elif not await wait_for_next_platform_apply(platform_policy):
                            return
                        # Login and the normal interval between submissions can take
                        # a while. Respect pauses, stops and limits before dispatch.
                        while workspace().state["task_paused"]:
                            await asyncio.sleep(1)
                        if not workspace().state["task_running"]:
                            return
                        can_apply, gate_reason = get_platform_apply_gate(platform_policy, batch_processed)
                        if not can_apply:
                            batch_stop_reason = gate_reason
                            break
                    status = await run_apply_job_with_heartbeat(
                        applier, job, company, title, record_id=rid
                    )
                    batch_processed += 1
                    outcomes[status if status in outcomes else "failed"] += 1
                    if status == "success":
                        consecutive_failures = 0
                        await record_success(rid, job, company, title)
                    elif status == "unconfirmed":
                        await record_unconfirmed(rid, job, applier, company, title)
                        if platform == "boss" and boss.stop_kind(get_apply_failure_reason(applier)):
                            await handle_security_stop(get_apply_failure_reason(applier))
                            return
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
                        if platform == "boss" and boss.stop_kind(failure_reason):
                            # No click occurred. Keep this approval for an explicit restart.
                            with closing(get_db()) as db, db:
                                delivery_guard.finish(db, rid)
                            await handle_security_stop(failure_reason)
                            return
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
                    if platform == "liepin" and platform_policy and index + 1 < len(rows):
                        can_continue, gate_reason = get_platform_apply_gate(
                            platform_policy, batch_processed
                        )
                        if not can_continue:
                            batch_stop_reason = gate_reason
                            break
                        if not await wait_for_next_platform_apply(platform_policy):
                            break

                if batch_stop_reason:
                    if security_stop:
                        await handle_security_stop(batch_stop_reason)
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
                    "系统", "模拟投递不会发送招呼语" if platform == "boss" else "模拟投递不会发送消息或简历", "warning"
                )

            full_config = load_config()
            # A request may already have yielded while publishing progress.
            # Keep the server's saved limits, even if a tab just changed them.
            full_config["apply"]["dry_run"] = config.dry_run or full_config["apply"].get("dry_run", False)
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
            progress = workspace().state.get("boss_progress")
            runtime_max_pages = (progress.max_pages if progress else
                                 boss_page_limit(config, full_config) if platform == "boss"
                                 else max(1, config.max_pages))
            full_config["search"]["max_pages"] = runtime_max_pages
            # Keep a dedicated persistent browser profile for each platform.
            browser_cfg = full_config.setdefault("browser", {})
            if platform == "boss":
                configure_boss_chrome_session(full_config)
            elif platform == "liepin":
                browser_cfg["browser_type"] = "chrome"
                browser_cfg["use_existing_browser"] = False
                browser_cfg["user_data_dir"] = str(workspace().root / "chrome_profile")
            require_confirmation = bool(
                full_config.get("apply", {}).get("require_confirmation", True)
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

            review_session_id = progress.session_id if progress else (
                f"review_{format_shanghai(pattern='%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
            )
            # Remember even a search with zero inserts. Deriving the batch from
            # the newest pending row would mix in old results after a restart.
            with closing(get_db()) as review_db, review_db:
                review_db.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('last_review_session_id',?)",
                                  (review_session_id,))
            workspace().state["last_review_session_id"] = review_session_id
            workspace().state["current_task_session_id"] = review_session_id
            cached_jobs = []
            pending_saved_total = 0
            if progress and progress.completed_pages:
                with closing(get_db()) as db:
                    pending_saved_total, _ = progress.counts(db)
                if not require_confirmation:
                    cached_jobs = list(cached_boss_jobs(review_session_id))
                await broadcast_log("搜索", f"已保留 {pending_saved_total} 个岗位，跳过已完成的 {progress.completed_pages} 页")
            pending_seen_keys = {key for job in cached_jobs for key in job_dedupe_keys(job)}

            def unfinished_pages():
                for index, keyword in enumerate(search_keywords, start=1):
                    first = 1
                    if progress:
                        first = max(1, progress.completed_pages - (index - 1) * runtime_max_pages + 1)
                    if first <= runtime_max_pages:
                        yield index, keyword, range(first, runtime_max_pages + 1)

            async def stage_pending_jobs(page_jobs: List[dict], page: int):
                nonlocal pending_saved_total
                filtered_page_jobs = await asyncio.to_thread(job_filter.filter_jobs, page_jobs) if page_jobs else []
                if page_jobs and not filtered_page_jobs:
                    await broadcast_log("筛选", f"第 {page} 页没有符合筛选条件的岗位", "warning")
                page_queue = (await asyncio.to_thread(applier.prepare_apply_queue, filtered_page_jobs, None)
                              if filtered_page_jobs else [])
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
                saved_now = save_apply_records(
                    new_records,
                    session_id=review_session_id,
                    source=f"crawler_{platform}", target_city=selected_city, progress=progress,
                )
                pending_saved_total += saved_now
                await broadcast_log(
                    "筛选",
                    f"第 {page} 页新增 {saved_now} 个待确认岗位，本轮累计 {pending_saved_total} 个"
                    if require_confirmation else f"第 {page} 页新增 {saved_now} 个匹配岗位，累计 {pending_saved_total} 个",
                )
                if saved_now or progress:
                    await publish_stats_update()

            async def finish_review_search():
                pending = get_pending_review_count()
                if pending:
                    text = (f"本轮新增 {pending_saved_total} 个岗位，共 {pending} 个待确认"
                            if pending_saved_total else f"本轮没有新增匹配的岗位，之前还有 {pending} 个岗位待确认")
                    await set_task_phase("review_pending", text, platform)
                else:
                    text = ("已处理全部待确认岗位" if pending_saved_total else
                            "没有新增匹配的岗位，可以调整关键词或筛选条件后再试")
                    await set_task_phase("completed", text, platform)
                await broadcast_log("搜索", text, "success" if pending else "info")

            if require_confirmation:
                await broadcast_log("系统", "符合条件的岗位会自动加入待确认，勾选确认后再批量投递。")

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
            except BossProfileBusy:
                raise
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

            if platform == "liepin":
                await set_task_phase("searching", "正在搜索 LP 公开职位", platform)
                await broadcast_log("搜索", "正在搜索 LP 公开职位，无需登录")
            else:
                if not await prepare_boss(applier, "searching"):
                    return

            max_pages = int(full_config.get("search", {}).get("max_pages", 3) or 3)
            max_pages = max(1, max_pages)
            all_jobs = cached_jobs
            loaded_pages = progress.completed_pages if progress else 0
            browser_call = _boss_browser_call if platform == "boss" else asyncio.to_thread
            for keyword_index, keyword, pages in unfinished_pages():
                if not workspace().state["task_running"]:
                    break
                applier.search_config["keywords"] = keyword
                full_config["search"]["keywords"] = keyword
                await broadcast_log(
                    "搜索",
                    f"正在搜索第 {keyword_index} 个关键词，共 {len(search_keywords)} 个",
                )
                for page in pages:
                    if not workspace().state["task_running"]:
                        break

                    while workspace().state["task_paused"]:
                        await asyncio.sleep(1)
                        if not workspace().state["task_running"]:
                            return

                    if not await browser_call(browser.is_session_alive):
                        await broadcast_log(
                            "系统", "浏览器会话已失效，任务终止", "error"
                        )
                        interrupted_reason = "浏览器窗口已关闭，请核对页面后再恢复任务。"
                        return

                    await broadcast_log("搜索", f"正在搜索第 {page} 页...")
                    try:
                        jobs = await browser_call(applier.search_jobs, page)
                        loaded_pages += 1
                    except Exception as e:
                        if isinstance(e, boss.BossSecurityStop) or (isinstance(e, RuntimeError) and is_security_verification_reason(str(e))):
                            await handle_security_stop(str(e))
                            return
                        if platform == "liepin":
                            logger.warning("猎聘搜索未完成: {}", type(e).__name__)
                            interrupted_reason = "LP 职位页未能打开。请在 LP 查看本页，或稍后恢复任务。"
                            workspace().state["manual_search_url"] = liepin_search_url(keyword, selected_city, page)
                            await broadcast_log("搜索", interrupted_reason, "warning")
                            return
                        if await _boss_browser_call(browser.boss_page_blank) is True:
                            await handle_security_stop(boss.BLANK)
                            return
                        interrupted_reason = (e.public_hint if isinstance(e, SearchPageUnavailable) else
                                              f"BS 第 {page} 页未能打开，请检查网络与登录状态后恢复任务。")
                        await broadcast_log("搜索", interrupted_reason, "warning")
                        return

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

                    if page < max_pages and not (platform == "boss" and applier.boss_list_ended is True):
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
                company = job.get("company") or "未知公司"
                title = job.get("title") or "未知职位"
                if platform == "boss":
                    job["_ai_message"] = boss_template(job.get("_ai_message") or "")
                await broadcast_log("投递", f"正在处理 {job_label(company, title)}")
                status = await run_apply_job_with_heartbeat(
                    applier, job, company, title, record_id=record_id, claim_pending=True
                )
                if status is None:
                    continue
                batch_processed += 1
                outcomes[status if status in outcomes else "failed"] += 1
                if status == "success":
                    consecutive_failures = 0
                    await record_success(record_id, job, company, title)
                elif status == "unconfirmed":
                    await record_unconfirmed(record_id, job, applier, company, title)
                    if platform == "boss" and boss.stop_kind(get_apply_failure_reason(applier)):
                        await handle_security_stop(get_apply_failure_reason(applier))
                        return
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
                    if platform == "boss" and boss.stop_kind(failure_reason):
                        # This direct-run claim has not been sent. Keep it for review.
                        update_apply_record_status(record_id, "pending")
                        await handle_security_stop(failure_reason)
                        return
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

            if batch_stop_reason:
                if security_stop:
                    await handle_security_stop(batch_stop_reason)
                else:
                    await set_task_phase("completed", batch_stop_reason, platform)
                    await broadcast_log("系统", batch_stop_reason, "warning")
                return
            await finish_delivery()

        except asyncio.CancelledError:
            interrupted_reason = "用户主动停止任务"
            raise
        except boss.BossSecurityStop as exc:
            await handle_security_stop(str(exc))
        except BossProfileBusy:
            interrupted_reason = BOSS_PROFILE_HINT
            await broadcast_log("系统", interrupted_reason, "warning")
        except LiepinDeliveryPaused as exc:
            hints = (LiepinDeliveryPaused.LOGIN, LiepinDeliveryPaused.VERIFY, LiepinDeliveryPaused.PAGE)
            interrupted_reason = str(exc) if str(exc) in hints else LiepinDeliveryPaused.PAGE
            if interrupted_reason == LiepinDeliveryPaused.VERIFY:
                workspace().state["keep_liepin_window"] = True
            await broadcast_log("投递", interrupted_reason, "warning")
        except Exception as e:
            logger.exception("任务执行失败")
            interrupted_reason = ("页面未能打开，请检查网络，确认能在浏览器访问招聘平台后重试"
                                  if "about:blank" in str(e) else "请检查网络及招聘平台登录状态后重试")
            await broadcast_log("错误", interrupted_reason, "error")
        finally:
            if workspace().state["task_phase"] in {"completed", "review_pending"} and any(outcomes.values()):
                workspace().state["last_delivery_counts"] = outcomes.copy()
            workspace().state["task_running"] = False
            workspace().state["task_paused"] = False
            workspace().state["waiting_for_login"] = False
            workspace().state["login_confirmed"] = False
            workspace().state["current_applier"] = None
            # Settle the persisted reservation before awaiting browser cleanup.
            # A stop can cancel this coroutine even while Chrome is closing.
            with closing(get_db()) as db, db:
                uncertain = delivery_guard.recover(db)
            if uncertain:
                workspace().state["delivery_check_id"] = uncertain.record_id
            managed = workspace().state.get("current_browser")
            workspace().state["current_browser"] = None
            keep_liepin = platform == "liepin" and workspace().state.pop("keep_liepin_window", False)
            if managed and managed.driver is not None:
                if platform == "boss" and not external_slot and (
                    _browser_work_pending(workspace().state) or await asyncio.to_thread(managed.task_window_open)
                ):
                    _keep_boss_window(workspace().state, managed)
                elif keep_liepin:
                    workspace().state["liepin_window"] = {
                        "browser": managed,
                        "profile": _liepin_profile_key(
                            {"browser": {"user_data_dir": managed.user_data_dir}}
                        ),
                    }
                else:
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
            if platform == "boss" and not external_slot:
                state = workspace().state
                progress = state.get("boss_progress")
                with closing(get_db()) as db, db:
                    if progress:
                        resume = state["task_phase"] == "interrupted" and progress.can_resume(db)
                        state["interrupted_task_resumable"] = resume
                        if not resume:
                            task_progress.clear(db)
                            state["boss_progress"] = None
            if uncertain:
                state = workspace().state
                hint = delivery_guard.LP_INTERRUPTED if uncertain.platform == "liepin" else boss.UNCONFIRMED
                if state["task_phase"] == "interrupted":
                    state["task_message"] = "本次发送结果待核实。" + hint
                    if uncertain.platform == "liepin" and batch:
                        state["interrupted_task_resumable"] = bool(
                            get_records_by_session_and_status(batch, "approved", 1)
                        )
                await broadcast_log("投递", "本次发送结果待核实。" + hint, "warning")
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
