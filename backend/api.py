import asyncio
import json
import os
import sys
import sqlite3
import ssl
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import (
    FastAPI,
    WebSocket,
    WebSocketDisconnect,
    HTTPException,
    UploadFile,
    File,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import yaml

# Disable SSL verification for chromedriver download
ssl._create_default_https_context = ssl._create_unverified_context
os.environ["WDM_LOCAL"] = "1"
os.environ["WDM_SSL_VERIFY"] = "0"

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "auto_job_find"))

CONFIG_PATH = BASE_DIR / "config" / "config.yaml"
DB_PATH = BASE_DIR / "data" / "apply_records.db"
RESUME_DIR = BASE_DIR / "data" / "resumes"

try:
    from src.browser import Browser
    from src.browser_actions import BrowserActionExecutor
    from src.database import Database
    from src.job_filter import JobFilter
    from src.job_applier import JobApplier

    REAL_APPLY_AVAILABLE = True
except ImportError as e:
    REAL_APPLY_AVAILABLE = False
    print(f"Warning: Could not import apply modules: {e}")

app_state = {
    "task_running": False,
    "task_paused": False,
    "task_phase": "idle",
    "task_message": "准备就绪",
    "current_platform": "liepin",
    "current_task": None,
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
                await connection.send_text(message)
            except Exception:
                stale_connections.append(connection)
        for connection in stale_connections:
            self.disconnect(connection)


manager = ConnectionManager()


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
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
    existing_cols = {row[1] for row in cursor.execute("PRAGMA table_info(apply_records)").fetchall()}
    if "session_id" not in existing_cols:
        cursor.execute("ALTER TABLE apply_records ADD COLUMN session_id TEXT")
    if "source" not in existing_cols:
        cursor.execute("ALTER TABLE apply_records ADD COLUMN source TEXT")
    # Backward compatibility:
    # Old review flow incorrectly wrote approved/rejected as success/failed.
    cursor.execute(
        """
        UPDATE apply_records
        SET status = 'approved'
        WHERE status = 'success'
          AND (
            (source = 'crawler' AND session_id LIKE 'review_%')
            OR (COALESCE(source, '') = '' AND COALESCE(job_url, '') = '')
          )
        """
    )
    cursor.execute(
        """
        UPDATE apply_records
        SET status = 'rejected'
        WHERE status = 'failed'
          AND (
            (source = 'crawler' AND session_id LIKE 'review_%')
            OR (COALESCE(source, '') = '' AND COALESCE(job_url, '') = '')
          )
        """
    )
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
    conn.commit()
    conn.close()


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_config(config: dict):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(config, f, allow_unicode=True, default_flow_style=False)


def normalize_search_keywords_value(raw_keywords) -> str:
    if isinstance(raw_keywords, list):
        text = "\n".join(str(item or "").strip() for item in raw_keywords if str(item or "").strip())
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
            }
        )
    return presets


def ensure_apply_defaults(config: dict) -> dict:
    search_cfg = config.setdefault("search", {})
    search_cfg["keywords"] = normalize_search_keywords_value(search_cfg.get("keywords", ""))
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
        matched = next((preset for preset in search_cfg["job_presets"] if preset["id"] == default_preset_id), None)
        if matched:
            search_cfg["keywords"] = matched["keywords"]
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

    today = datetime.now().strftime("%Y-%m-%d")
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


def get_pending_review_count(scope: str = "latest") -> int:
    conn = get_db()
    cursor = conn.cursor()
    scope = (scope or "latest").strip().lower()

    if scope == "all":
        cursor.execute("SELECT COUNT(*) FROM apply_records WHERE status = 'pending'")
        count = int(cursor.fetchone()[0] or 0)
        conn.close()
        return count

    session_id = app_state.get("last_review_session_id")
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

    session_id = app_state.get("current_task_session_id") or app_state.get("last_review_session_id")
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


def build_runtime_stats():
    stats = get_stats_from_db()
    stats.update(
        {
            "task_running": app_state["task_running"],
            "task_paused": app_state["task_paused"],
            "task_phase": app_state.get("task_phase", "idle"),
            "task_message": app_state.get("task_message", "准备就绪"),
            "waiting_for_login": app_state["waiting_for_login"],
            "current_platform": app_state.get("current_platform", "liepin"),
            "pending_review_count": get_pending_review_count(),
            "current_session_success_count": get_current_session_success_count(),
        }
    )
    return stats


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    app_state["stats"] = build_runtime_stats()
    yield


app = FastAPI(title="BOSS Auto Apply API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TaskConfig(BaseModel):
    keywords: str
    job_preset_id: str = ""
    city: str
    daily_limit: int = 0
    dry_run: bool = False
    min_score: int = 55
    salary_min: int = 0
    salary_max: int = 0
    platform: str = "boss"
    run_approved_only: bool = False
    max_pages: int = 5


class ConfigUpdate(BaseModel):
    config: dict


class BrowserActionRequest(BaseModel):
    action: str
    by: Optional[str] = "css"
    selector: Optional[str] = None
    url: Optional[str] = None
    text: Optional[str] = None
    timeout: Optional[int] = None
    state: Optional[str] = None
    distance: Optional[int] = None
    clear: Optional[bool] = None
    submit: Optional[bool] = None
    filename: Optional[str] = None
    output_dir: Optional[str] = None
    multiple: Optional[bool] = None


class BrowserActionsPayload(BaseModel):
    actions: List[BrowserActionRequest] = Field(default_factory=list)
    stop_on_error: bool = True
    keep_browser_open: bool = False
    start_url: Optional[str] = None


class ReviewDecisionPayload(BaseModel):
    record_ids: List[int] = Field(default_factory=list)
    decision: str = Field(default="approved")


class RetryRecordsPayload(BaseModel):
    record_ids: List[int] = Field(default_factory=list)
    platform: Optional[str] = None


def _run_browser_actions_sync(payload: BrowserActionsPayload) -> dict:
    config = load_config()
    browser = Browser(config)
    executor = BrowserActionExecutor(browser)
    started = datetime.now()

    try:
        browser.init_driver()
        if payload.start_url:
            executor.run_checked({"action": "navigate", "url": payload.start_url})

        action_dicts = [a.model_dump(exclude_none=True) for a in payload.actions]
        results = executor.run_many(action_dicts, stop_on_error=payload.stop_on_error)
        ok_count = sum(1 for r in results if r.get("ok"))
        fail_count = len(results) - ok_count

        try:
            current_url = browser.get_current_url()
        except Exception:
            current_url = ""
        try:
            title = browser.driver.title if browser.driver else ""
        except Exception:
            title = ""

        return {
            "success": fail_count == 0,
            "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "summary": {
                "total_actions": len(results),
                "ok": ok_count,
                "failed": fail_count,
            },
            "page": {"url": current_url, "title": title},
            "results": results,
        }
    finally:
        if not payload.keep_browser_open:
            try:
                browser.close()
            except Exception:
                pass


def save_apply_records(
    records: List[dict], session_id: Optional[str] = None, source: str = "crawler"
) -> int:
    if not records:
        return 0

    conn = get_db()
    cursor = conn.cursor()
    saved = 0
    for rec in records:
        cursor.execute(
            """
            INSERT INTO apply_records
            (job_title, company, salary, location, score, status, message, job_url, error_message, session_id, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                rec.get("error_message"),
                session_id,
                source,
            ),
        )
        saved += 1

    conn.commit()
    conn.close()
    return saved


def get_latest_session_id_by_status(status: str) -> Optional[str]:
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT session_id FROM apply_records
        WHERE status = ? AND session_id IS NOT NULL AND session_id != ''
        ORDER BY applied_at DESC
        LIMIT 1
        """,
        (status,),
    )
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None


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


def update_apply_record_status(record_id: int, status: str, error_message: Optional[str] = None):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE apply_records
        SET status = ?, error_message = ?, applied_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (status, error_message, record_id),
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


def normalize_pagination(page: int, page_size: int, max_page_size: int = 200) -> tuple[int, int]:
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(int(page_size or 20), max_page_size))
    return safe_page, safe_size


def dedupe_jobs_by_identity(jobs: List[dict]) -> List[dict]:
    seen = set()
    deduped: List[dict] = []
    for job in jobs:
        key = job_identity_key(job)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(job)
    return deduped


def job_identity_key(job: dict) -> str:
    return (
        (job.get("job_id") or "").strip()
        or (job.get("url") or "").split("?", 1)[0].strip()
        or f"{(job.get('company') or '').strip()}::{(job.get('title') or '').strip()}"
    )


@app.get("/api/stats")
async def get_stats():
    app_state["stats"] = build_runtime_stats()
    return app_state["stats"]


@app.get("/api/config")
async def get_config():
    return ensure_apply_defaults(load_config())


@app.put("/api/config")
async def update_config(data: ConfigUpdate):
    save_config(ensure_apply_defaults(data.config))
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

    data = await file.read()
    max_size = 10 * 1024 * 1024
    if len(data) > max_size:
        raise HTTPException(status_code=400, detail="文件过大，请控制在 10MB 内")

    RESUME_DIR.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).stem).strip("._") or "resume"
    saved_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_stem}{suffix}"
    saved_path = RESUME_DIR / saved_name
    with open(saved_path, "wb") as f:
        f.write(data)

    config = ensure_apply_defaults(load_config())
    config["apply"]["resume_file"] = str(saved_path.relative_to(BASE_DIR))
    save_config(config)

    return {
        "success": True,
        "message": "简历上传成功",
        "resume_file": config["apply"]["resume_file"],
        "filename": filename,
    }


@app.post("/api/browser/actions")
async def run_browser_actions(payload: BrowserActionsPayload):
    if not REAL_APPLY_AVAILABLE:
        raise HTTPException(status_code=503, detail="浏览器模块不可用，请检查后端依赖")
    if app_state["task_running"]:
        raise HTTPException(status_code=409, detail="投递任务运行中，请先停止任务再执行浏览器动作")
    if not payload.actions and not payload.start_url:
        raise HTTPException(status_code=400, detail="actions 为空，且未提供 start_url")
    if len(payload.actions) > 100:
        raise HTTPException(status_code=400, detail="单次最多执行 100 个动作")

    result = await asyncio.to_thread(_run_browser_actions_sync, payload)
    return result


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
    records = [dict(row) for row in cursor.fetchall()]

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

    return dict(row)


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


@app.post("/api/records/retry")
async def retry_records(payload: RetryRecordsPayload):
    if not payload.record_ids:
        raise HTTPException(status_code=400, detail="record_ids 不能为空")

    conn = get_db()
    cursor = conn.cursor()
    placeholders = ",".join("?" for _ in payload.record_ids)
    cursor.execute(
        f"""
        SELECT id, status, source, job_url
        FROM apply_records
        WHERE id IN ({placeholders})
        """,
        payload.record_ids,
    )
    rows = [dict(row) for row in cursor.fetchall()]
    if not rows:
        conn.close()
        raise HTTPException(status_code=404, detail="未找到可操作记录")

    retry_rows = [
        row
        for row in rows
        if (row.get("status") or "").lower() in MANUAL_ACTIONABLE_RECORD_STATUSES
    ]
    if not retry_rows:
        conn.close()
        raise HTTPException(status_code=400, detail="仅支持对“已确认待投递/失败”记录执行投递")

    forced_platform = (payload.platform or "").strip().lower()
    if forced_platform not in {"boss", "liepin"}:
        forced_platform = ""

    def detect_platform(row: dict) -> str:
        src = (row.get("source") or "").lower()
        url = (row.get("job_url") or "").lower()
        if "liepin" in src or "liepin.com" in url:
            return "liepin"
        return "boss"

    if forced_platform:
        platforms = {forced_platform}
    else:
        platforms = {detect_platform(row) for row in retry_rows}
    if len(platforms) != 1:
        conn.close()
        raise HTTPException(status_code=400, detail="请选择同一平台的记录进行再次投递")
    platform = next(iter(platforms))
    platform_name = "猎聘" if platform == "liepin" else "BOSS直聘"

    retry_session_id = f"retry_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
    retry_ids = [int(row["id"]) for row in retry_rows]
    cursor.executemany(
        "UPDATE apply_records SET status = 'approved', session_id = ?, error_message = NULL WHERE id = ?",
        [(retry_session_id, rid) for rid in retry_ids],
    )
    conn.commit()
    conn.close()

    app_state["last_review_session_id"] = retry_session_id
    app_state["current_task_session_id"] = retry_session_id

    if app_state["task_running"]:
        await broadcast_log("系统", "任务正在运行，本批再次投递将排队等待", "warning")
        return {
            "success": True,
            "updated": len(retry_ids),
            "auto_apply_started": False,
            "platform": platform,
            "message": f"已加入再次投递队列 {len(retry_ids)} 条（平台: {platform_name}）",
        }

    raw_config = load_config()
    search_cfg = raw_config.get("search", {})
    apply_cfg = raw_config.get("apply", {})
    city_name = search_cfg.get("city_name") or search_cfg.get("city") or "北京"
    task_config = TaskConfig(
        keywords=str(search_cfg.get("keywords") or "AI产品经理"),
        city=str(city_name),
        daily_limit=0,
        dry_run=bool(apply_cfg.get("dry_run", False)),
        min_score=int(apply_cfg.get("min_score", 55)),
        platform=platform,
        run_approved_only=True,
    )

    app_state["task_running"] = True
    app_state["task_paused"] = False
    app_state["waiting_for_login"] = False
    app_state["login_confirmed"] = False
    asyncio.create_task(run_apply_task(task_config))
    await broadcast_log("系统", f"已启动再次投递 {len(retry_ids)} 条（平台: {platform_name}）", "success")

    return {
        "success": True,
        "updated": len(retry_ids),
        "auto_apply_started": True,
        "platform": platform,
        "message": f"已开始再次投递 {len(retry_ids)} 条（平台: {platform_name}）",
    }


@app.get("/api/review/pending")
async def get_pending_review_jobs(limit: Optional[int] = None, scope: str = "latest"):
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
        rows = [dict(row) for row in cursor.fetchall()]
        conn.close()
        return {"records": rows, "total": len(rows), "session_id": None}

    session_id = app_state.get("last_review_session_id")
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
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return {"records": rows, "total": len(rows), "session_id": session_id}


@app.post("/api/review/decision")
async def decide_review_jobs(payload: ReviewDecisionPayload):
    decision = (payload.decision or "").strip().lower()
    if decision not in {"approved", "rejected"}:
        raise HTTPException(status_code=400, detail="decision 仅支持 approved/rejected")
    if not payload.record_ids:
        raise HTTPException(status_code=400, detail="record_ids 不能为空")

    # Review action != actual apply result.
    target_status = "approved" if decision == "approved" else "rejected"
    conn = get_db()
    cursor = conn.cursor()
    cursor.executemany(
        "UPDATE apply_records SET status = ? WHERE id = ? AND status = 'pending'",
        [(target_status, rid) for rid in payload.record_ids],
    )
    updated = cursor.rowcount
    approved_rows: List[dict] = []
    if decision == "approved" and payload.record_ids:
        placeholders = ",".join("?" for _ in payload.record_ids)
        cursor.execute(
            f"""
            SELECT id, session_id, source, job_url
            FROM apply_records
            WHERE id IN ({placeholders}) AND status = 'approved'
            ORDER BY applied_at DESC
            """,
            payload.record_ids,
        )
        approved_rows = [dict(row) for row in cursor.fetchall()]
    conn.commit()
    conn.close()
    await publish_stats_update()
    if decision != "approved" or not approved_rows:
        return {"success": True, "updated": updated, "status": target_status}

    active_session = next(
        (row.get("session_id") for row in approved_rows if row.get("session_id")),
        None,
    )
    if active_session:
        app_state["last_review_session_id"] = active_session
        app_state["current_task_session_id"] = active_session

    if app_state["task_running"]:
        await broadcast_log("系统", "检测到任务正在运行，本批已通过岗位将在当前任务结束后处理", "warning")
        return {
            "success": True,
            "updated": updated,
            "status": target_status,
            "auto_apply_started": False,
            "message": "当前已有运行中的任务，请稍后查看投递结果",
        }

    raw_config = load_config()
    search_cfg = raw_config.get("search", {})
    apply_cfg = raw_config.get("apply", {})

    platform = "boss"
    for row in approved_rows:
        src = (row.get("source") or "").lower()
        url = (row.get("job_url") or "").lower()
        if "liepin" in src or "liepin.com" in url:
            platform = "liepin"
            break
        if "boss" in src or "zhipin.com" in url or "/job_detail/" in url:
            platform = "boss"
            break

    city_name = (
        search_cfg.get("city_name")
        or search_cfg.get("city")
        or "北京"
    )
    task_config = TaskConfig(
        keywords=str(search_cfg.get("keywords") or "AI产品经理"),
        city=str(city_name),
        daily_limit=0,
        dry_run=bool(apply_cfg.get("dry_run", False)),
        min_score=int(apply_cfg.get("min_score", 55)),
        platform=platform,
        run_approved_only=True,
    )

    app_state["task_running"] = True
    app_state["task_paused"] = False
    app_state["waiting_for_login"] = False
    app_state["login_confirmed"] = False
    asyncio.create_task(run_apply_task(task_config))

    platform_name = "猎聘" if platform == "liepin" else "BOSS直聘"
    await broadcast_log(
        "系统",
        f"已确认 {updated} 条岗位，正在自动启动投递流程（平台: {platform_name}）",
        "success",
    )
    return {
        "success": True,
        "updated": updated,
        "status": target_status,
        "auto_apply_started": True,
        "message": f"已自动开始投递（平台: {platform_name}）",
    }


@app.get("/api/charts/daily")
async def get_daily_chart(days: int = 7):
    days = max(1, min(days, 30))
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT date(applied_at) as date, COUNT(*) as count
        FROM apply_records
        WHERE applied_at >= date('now', '-' || ? || ' days')
        AND status = 'success'
        GROUP BY date(applied_at)
        ORDER BY date
    """,
        (days,),
    )

    raw_rows = cursor.fetchall()
    conn.close()

    count_map = {row[0]: row[1] for row in raw_rows}
    today = datetime.now().date()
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


@app.post("/api/task/start")
async def start_task(config: TaskConfig):
    if app_state["task_running"]:
        return {"success": False, "message": "任务已在运行中"}

    app_state["task_running"] = True
    app_state["task_paused"] = False
    app_state["waiting_for_login"] = False
    app_state["login_confirmed"] = False
    app_state["current_platform"] = (config.platform or "liepin").strip().lower()
    app_state["task_phase"] = "starting"
    app_state["task_message"] = "任务准备启动"
    app_state["logs"] = []
    await publish_stats_update()

    # Use detached asyncio task so UI route/tab changes cannot affect execution.
    asyncio.create_task(run_apply_task(config))

    return {"success": True, "message": "任务已启动"}


@app.post("/api/task/pause")
async def pause_task():
    if not app_state["task_running"]:
        return {"success": False, "message": "没有运行中的任务"}

    app_state["task_paused"] = True
    await set_task_phase("paused", "任务已暂停")
    await broadcast_log("系统", "任务已暂停")
    return {"success": True, "message": "任务已暂停"}


@app.post("/api/task/resume")
async def resume_task():
    if not app_state["task_running"] or not app_state["task_paused"]:
        return {"success": False, "message": "没有可恢复的任务"}

    app_state["task_paused"] = False
    await set_task_phase("running", "任务已恢复")
    await broadcast_log("系统", "任务已恢复")
    return {"success": True, "message": "任务已恢复"}


@app.post("/api/task/stop")
async def stop_task():
    if not app_state["task_running"]:
        return {"success": False, "message": "没有运行中的任务"}

    app_state["task_running"] = False
    app_state["task_paused"] = False
    
    if app_state.get("current_applier"):
        try:
            app_state["current_applier"].stop()
        except Exception as e:
            pass
    
    await set_task_phase("stopped", "任务已停止")
    await broadcast_log("系统", "任务已停止")
    return {"success": True, "message": "任务已停止"}


@app.get("/api/task/status")
async def get_task_status():
    return {
        "running": app_state["task_running"],
        "paused": app_state["task_paused"],
        "logs": app_state["logs"][-100:],
        "waiting_for_login": app_state["waiting_for_login"],
    }


@app.post("/api/task/confirm-login")
async def confirm_login():
    if not app_state["waiting_for_login"]:
        return {"success": False, "message": "当前不在等待登录状态"}

    app_state["login_confirmed"] = True
    app_state["waiting_for_login"] = False
    await set_task_phase("running", "登录已确认，任务继续执行")
    await broadcast_log("系统", "用户已确认登录成功")
    return {"success": True, "message": "登录已确认"}


async def publish_stats_update():
    app_state["stats"] = build_runtime_stats()
    await manager.broadcast(json.dumps({"type": "stats_update", "data": app_state["stats"]}))


async def set_task_phase(phase: str, message: Optional[str] = None, platform: Optional[str] = None):
    app_state["task_phase"] = phase
    if message is not None:
        app_state["task_message"] = message
    if platform:
        app_state["current_platform"] = platform
    await publish_stats_update()


async def broadcast_log(source: str, message: str, level: str = "info"):
    log_entry = {
        "time": datetime.now().strftime("%H:%M:%S"),
        "source": source,
        "message": message,
        "level": level,
    }
    app_state["logs"].append(log_entry)

    if len(app_state["logs"]) > 1000:
        app_state["logs"] = app_state["logs"][-500:]

    await manager.broadcast(json.dumps({"type": "log", "data": log_entry}))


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
            return await asyncio.wait_for(asyncio.shield(task), timeout=heartbeat_seconds)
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


async def run_apply_task(config: TaskConfig):
    if not REAL_APPLY_AVAILABLE:
        await broadcast_log("错误", "投递模块不可用，请检查环境配置", "error")
        app_state["task_running"] = False
        return

    async def run_real_apply():
        interrupted_reason: Optional[str] = None
        try:
            platform = (config.platform or "boss").strip().lower()
            if platform not in {"boss", "liepin"}:
                platform = "boss"
            platform_name = "猎聘" if platform == "liepin" else "BOSS直聘"
            platform_home_url = (
                "https://www.liepin.com/" if platform == "liepin" else "https://www.zhipin.com/"
            )

            async def apply_approved_records(full_config: dict, rows: List[dict]):
                if not rows:
                    return

                await set_task_phase(
                    "applying_approved",
                    f"正在投递已确认岗位（共 {len(rows)} 条）",
                    platform,
                )
                active_session = next((row.get("session_id") for row in rows if row.get("session_id")), None)
                if active_session:
                    app_state["current_task_session_id"] = active_session
                await broadcast_log("系统", f"开始投递已通过岗位，共 {len(rows)} 条（平台: {platform_name}）")
                # For approved queue, we already have human confirmation.
                full_config["apply"]["require_confirmation"] = False
                full_config["apply"]["dry_run"] = config.dry_run
                full_config["apply"]["daily_limit"] = config.daily_limit
                full_config["apply"]["min_score"] = config.min_score

                init_timeout = 180
                init_tick = 5
                await broadcast_log(
                    "系统",
                    f"正在初始化浏览器...（预计可能需要 30-120 秒，超时 {init_timeout} 秒）",
                )
                browser = Browser(full_config)
                init_task = asyncio.create_task(asyncio.to_thread(browser.init_driver))
                elapsed = 0
                while not init_task.done() and elapsed < init_timeout:
                    await asyncio.sleep(init_tick)
                    elapsed += init_tick
                    if not init_task.done():
                        await broadcast_log(
                            "系统",
                            f"浏览器初始化中... {elapsed}/{init_timeout} 秒",
                        )

                if not init_task.done():
                    init_task.cancel()
                    raise asyncio.TimeoutError("browser init timeout")

                await init_task
                await broadcast_log("系统", "浏览器初始化成功")

                try:
                    if browser.is_session_alive():
                        browser.driver.maximize_window()
                except Exception as e:
                    await broadcast_log("系统", f"窗口最大化失败: {e}", "warning")
                    if not browser.is_session_alive():
                        await broadcast_log("系统", "浏览器窗口已关闭，请勿手动关闭浏览器窗口", "error")
                        browser.close()
                        app_state["task_running"] = False
                        return

                db = Database()
                applier = JobApplier(full_config, browser, db)
                applier.set_progress_callback(make_progress_callback(asyncio.get_running_loop()))
                app_state["current_applier"] = applier

                await broadcast_log("系统", f"正在打开{platform_name}...")
                
                if not browser.is_session_alive():
                    await broadcast_log("系统", "浏览器会话已失效，请重新启动任务", "error")
                    browser.close()
                    app_state["task_running"] = False
                    return
                    
                await asyncio.to_thread(browser.open_url, platform_home_url)
                await asyncio.sleep(4)

                for rec in rows:
                    if not app_state["task_running"]:
                        break
                    while app_state["task_paused"]:
                        await asyncio.sleep(1)
                        if not app_state["task_running"]:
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
                    status = await run_apply_job_with_heartbeat(applier, job, company, title)
                    if status == "success":
                        update_apply_record_status(rid, "success")
                        await broadcast_log("投递", f"已成功投递 {company} - {title}", "success")
                    elif status in {"skipped", "dry_run"}:
                        mapped = "dry_run" if status == "dry_run" else "skipped"
                        update_apply_record_status(rid, mapped)
                        skip_reason = get_apply_skip_reason(applier) if status == "skipped" else "模拟投递"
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
                            f"投递失败 {company} - {title}：{failure_reason}",
                            "error",
                        )

                browser.close()
                await set_task_phase("completed", "已确认岗位投递完成", platform)
                await broadcast_log("系统", "已通过岗位投递流程完成", "success")

            task_label = "已确认岗位投递任务" if config.run_approved_only else "搜索并投递任务"
            await set_task_phase(
                "starting",
                f"开始执行{task_label}",
                platform,
            )
            await broadcast_log("系统", f"开始执行{task_label}，平台: {platform_name}")
            daily_limit_text = "不限" if int(config.daily_limit or 0) <= 0 else str(config.daily_limit)
            await broadcast_log(
                "系统", f"城市: {config.city}, 每日上限: {daily_limit_text}"
            )

            if config.dry_run:
                await broadcast_log(
                    "系统", "当前为模拟模式 (dry_run)，不会实际投递", "warning"
                )

            full_config = load_config()
            full_config["apply"]["dry_run"] = config.dry_run
            full_config["apply"]["daily_limit"] = config.daily_limit
            full_config["apply"]["min_score"] = config.min_score
            # Respect persisted/manual setting instead of forcing review-only mode.
            full_config["apply"]["require_confirmation"] = bool(
                full_config.get("apply", {}).get("require_confirmation", True)
            )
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

            search_keywords = parse_keywords(preset_keywords or config.keywords)
            if not search_keywords:
                fallback_keyword = str(full_config.get("search", {}).get("keywords") or "").strip()
                search_keywords = [fallback_keyword or "AI产品经理"]
            full_config["search"]["keywords"] = search_keywords[0]
            if selected_preset:
                full_config["search"]["default_job_preset_id"] = str(selected_preset.get("id") or "")
            full_config["search"]["city"] = config.city
            full_config["search"]["city_name"] = config.city
            full_config["search"]["platform"] = platform
            runtime_max_pages = max(1, int(config.max_pages or 1))
            full_config["search"]["max_pages"] = runtime_max_pages
            salary_min = max(0, int(config.salary_min or 0))
            salary_max = max(0, int(config.salary_max or 0))
            salary_cfg = full_config.setdefault("filter", {}).setdefault("salary_range", {})
            if salary_min > 0:
                salary_cfg["min"] = salary_min
            if salary_max > 0:
                salary_cfg["max"] = max(salary_max, salary_min)
            # Respect runtime/browser config instead of forcing attached mode.
            # Default path should be managed Chrome window for better stability.
            browser_cfg = full_config.setdefault("browser", {})
            browser_cfg["use_existing_browser"] = bool(
                browser_cfg.get("use_existing_browser", False)
            )
            selected_preset_name = str((selected_preset or {}).get("name") or "").strip()
            if selected_preset_name:
                await broadcast_log("系统", f"当前岗位：{selected_preset_name}")
            await broadcast_log("系统", f"搜索关键词 {len(search_keywords)} 个：{' / '.join(search_keywords)}")
            if salary_min > 0 or salary_max > 0:
                salary_max_text = str(max(salary_max, salary_min)) if salary_max > 0 else "不限"
                await broadcast_log("系统", f"薪资筛选：{salary_min}k - {salary_max_text}")
            require_confirmation = bool(full_config.get("apply", {}).get("require_confirmation", True))
            boss_http_stable_mode = bool(
                full_config.get("search", {}).get("boss_http_stable_mode", False)
            )

            if config.run_approved_only:
                latest_review_session = app_state.get("last_review_session_id")
                approved_rows: List[dict] = []

                if latest_review_session:
                    approved_rows = get_records_by_session_and_status(
                        latest_review_session, "approved", None
                    )
                if not approved_rows:
                    latest_review_session = get_latest_session_id_by_status("approved")
                    if latest_review_session:
                        app_state["last_review_session_id"] = latest_review_session
                        approved_rows = get_records_by_session_and_status(
                            latest_review_session, "approved", None
                        )

                if approved_rows:
                    if platform == "liepin":
                        approved_rows = [
                            row for row in approved_rows if "liepin.com" in (row.get("job_url") or "")
                        ]
                    else:
                        approved_rows = [
                            row
                            for row in approved_rows
                            if "zhipin.com" in (row.get("job_url") or "")
                            or "/job_detail/" in (row.get("job_url") or "")
                        ]

                if approved_rows:
                    await broadcast_log(
                        "系统",
                        f"检测到已确认岗位 {len(approved_rows)} 条，直接开始投递，不再重新搜索职位",
                        "info",
                    )
                    await apply_approved_records(full_config, approved_rows)
                    return
                await broadcast_log("系统", "未找到已通过岗位，本次自动投递已结束", "warning")
                await set_task_phase("completed", "未找到可投递的已确认岗位", platform)
                return

            if require_confirmation and platform == "boss" and boss_http_stable_mode:
                await broadcast_log(
                    "系统",
                    "当前为人工确认模式，启用稳定抓取模式（无需浏览器登录）",
                    "info",
                )
                db = Database()
                job_filter = JobFilter(full_config)
                applier = JobApplier(full_config, None, db)

                review_session_id = (
                    f"review_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
                )
                app_state["last_review_session_id"] = review_session_id
                app_state["current_task_session_id"] = review_session_id
                pending_seen_keys = set()
                pending_saved_total = 0

                async def stage_pending_jobs(page_jobs: List[dict], page: int, keyword: str):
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
                        key = job_identity_key(job)
                        if not key or key in pending_seen_keys:
                            continue
                        pending_seen_keys.add(key)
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
                        source=f"crawler_{platform}",
                    )
                    pending_saved_total += saved_now
                    await broadcast_log(
                        "筛选",
                        f"关键词[{keyword}] 第 {page} 页新增待确认 {saved_now} 条（累计 {pending_saved_total}）",
                    )

                max_pages = int(full_config.get("search", {}).get("max_pages", 1) or 1)
                all_jobs = []
                for keyword_index, keyword in enumerate(search_keywords, start=1):
                    if not app_state["task_running"]:
                        break
                    applier.search_config["keywords"] = keyword
                    full_config["search"]["keywords"] = keyword
                    await broadcast_log(
                        "搜索",
                        f"关键词 [{keyword_index}/{len(search_keywords)}]：{keyword}",
                    )
                    for page in range(1, max_pages + 1):
                        if not app_state["task_running"]:
                            break

                        while app_state["task_paused"]:
                            await asyncio.sleep(1)
                            if not app_state["task_running"]:
                                return

                        await broadcast_log("搜索", f"正在搜索第 {page} 页...")
                        try:
                            jobs = await asyncio.to_thread(applier.search_jobs, page, False)
                        except RuntimeError as e:
                            await broadcast_log("搜索", f"第 {page} 页搜索中止: {e}", "warning")
                            jobs = []
                        except Exception as e:
                            await broadcast_log("搜索", f"第 {page} 页搜索异常: {e}", "error")
                            jobs = []
                        if not jobs:
                            await broadcast_log("搜索", f"第 {page} 页暂无职位，继续尝试下一页", "warning")
                        else:
                            all_jobs.extend(jobs)
                            await broadcast_log("搜索", f"第 {page} 页找到 {len(jobs)} 个职位")
                            await stage_pending_jobs(jobs, page, keyword)

                        if page < max_pages:
                            import random

                            page_delay = random.uniform(15, 30)
                            await broadcast_log("系统", f"翻页前等待 {page_delay:.1f} 秒...")
                            await asyncio.sleep(page_delay)

                deduped_jobs = dedupe_jobs_by_identity(all_jobs)
                if len(deduped_jobs) != len(all_jobs):
                    await broadcast_log("搜索", f"去重后职位数 {len(deduped_jobs)}（原始 {len(all_jobs)}）")
                all_jobs = deduped_jobs
                await broadcast_log("搜索", f"共搜索到 {len(all_jobs)} 个职位")

                filtered_jobs = await asyncio.to_thread(job_filter.filter_jobs, all_jobs)
                await broadcast_log("筛选", f"筛选后剩余 {len(filtered_jobs)} 个职位")
                queue = await asyncio.to_thread(applier.prepare_apply_queue, filtered_jobs, None)
                await broadcast_log("筛选", f"待确认候选职位（全量评估）{len(queue)} 个")
                await broadcast_log("系统", f"已写入待确认列表 {pending_saved_total} 条")
                await broadcast_log(
                    "系统",
                    "当前为人工确认模式：请到前端“待确认列表”确认后再执行投递",
                    "warning",
                )
                await set_task_phase("review_pending", "候选列表已生成，等待人工确认", platform)
                await broadcast_log("系统", "任务完成：已生成候选列表", "success")
                return

            if require_confirmation and not (platform == "boss" and boss_http_stable_mode):
                await broadcast_log(
                    "系统",
                    f"当前为人工确认模式：{platform_name}将使用浏览器抓取候选列表",
                    "info",
                )

            try:
                init_timeout = 180
                init_tick = 5
                await broadcast_log(
                    "系统",
                    f"正在初始化浏览器...（预计可能需要 30-120 秒，超时 {init_timeout} 秒）",
                )
                browser = Browser(full_config)
                init_task = asyncio.create_task(asyncio.to_thread(browser.init_driver))
                elapsed = 0
                while not init_task.done() and elapsed < init_timeout:
                    await asyncio.sleep(init_tick)
                    elapsed += init_tick
                    if not init_task.done():
                        await broadcast_log(
                            "系统",
                            f"浏览器初始化中... {elapsed}/{init_timeout} 秒",
                        )

                if not init_task.done():
                    init_task.cancel()
                    raise asyncio.TimeoutError("browser init timeout")

                await init_task
                await broadcast_log("系统", "浏览器初始化成功")
                
                try:
                    if browser.is_session_alive():
                        browser.driver.maximize_window()
                        await broadcast_log("系统", "浏览器窗口已最大化")
                except Exception as e:
                    await broadcast_log("系统", f"窗口最大化失败: {e}", "warning")
                    if not browser.is_session_alive():
                        await broadcast_log("系统", "浏览器窗口已关闭，请勿手动关闭浏览器窗口", "error")
                        browser.close()
                        app_state["task_running"] = False
                        return
                    
            except asyncio.TimeoutError:
                await broadcast_log("错误", "浏览器初始化超时，请检查Chrome和ChromeDriver版本是否匹配", "error")
                return
            except Exception as e:
                await broadcast_log("错误", f"浏览器初始化失败: {str(e)}", "error")
                import traceback

                traceback.print_exc()
                return

            db = Database()
            job_filter = JobFilter(full_config)
            applier = JobApplier(full_config, browser, db)
            applier.set_progress_callback(make_progress_callback(asyncio.get_running_loop()))
            app_state["current_applier"] = applier

            await broadcast_log("系统", f"正在打开{platform_name}登录页面...")
            await set_task_phase("authenticating", f"正在准备登录 {platform_name}", platform)
            
            if not browser.is_session_alive():
                await broadcast_log("系统", "浏览器会话已失效，请重新启动任务", "error")
                try:
                    browser.close()
                except:
                    pass
                app_state["task_running"] = False
                return

            preview_keyword = search_keywords[0]
            if platform == "liepin":
                city_map = {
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
                default_city_code = "010"
                search_url = (
                    f"https://www.liepin.com/zhaopin/?key={preview_keyword}"
                    f"&city={city_map.get(config.city, default_city_code)}&currentPage=0"
                )
            else:
                city_map = {
                    "北京": "101010000",
                    "上海": "101020000",
                    "深圳": "101280600",
                    "广州": "101280100",
                    "杭州": "101210100",
                    "成都": "101270100",
                    "南京": "101230100",
                    "苏州": "101230400",
                    "武汉": "101200100",
                    "西安": "101110100",
                    "重庆": "101040100",
                    "天津": "101030100",
                    "长沙": "101250100",
                    "郑州": "101180100",
                }
                default_city_code = "101010000"
                search_url = (
                    f"https://www.zhipin.com/job_detail/?query={preview_keyword}"
                    f"&city={city_map.get(config.city, default_city_code)}&page=1"
                )

            city_code = city_map.get(config.city, default_city_code)
            await broadcast_log("系统", f"搜索城市: {config.city}, 代码: {city_code}")
            await broadcast_log("系统", f"搜索URL: {search_url}")

            await asyncio.to_thread(browser.open_url, platform_home_url)
            await asyncio.sleep(5)

            current_url = browser.get_current_url()
            await broadcast_log("系统", f"当前页面: {current_url}")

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
                    if "header-quick-menu-not-login" in source_lower or "登录/注册" in source:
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
                    if indicator in source_lower and ("登录" in source or "注册" in source):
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
                has_user_element = any(token in source_lower for token in logged_in_indicators)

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
                    cookie_names = {c.get("name", "") for c in browser.driver.get_cookies()}
                    has_stoken = "__zp_stoken__" in cookie_names
                    has_auth = "zp_at" in cookie_names or "bst" in cookie_names
                    if has_stoken and has_auth:
                        return True
                    if has_stoken and has_avatar_element:
                        return True
                except Exception:
                    pass

                if "/web/geek/job" in current or "/web/geek/jobs" in current:
                    if ('class="job-info"' in source_lower) or ("new_list_job_" in source_lower):
                        return True
                return False

            await broadcast_log("系统", "尝试检测用户信息...")
            is_logged_in = await asyncio.to_thread(detect_logged_in_now)

            await broadcast_log(
                "系统",
                f"登录状态: {'已登录' if is_logged_in else '未登录，需要手动登录'}",
            )

            if not is_logged_in:
                app_state["waiting_for_login"] = True
                app_state["login_confirmed"] = False
                await set_task_phase("waiting_login", f"请在浏览器中登录 {platform_name}", platform)

                await broadcast_log("系统", f"请在浏览器中登录{platform_name}", "warning")
                await broadcast_log("系统", "系统会自动检测登录状态并继续执行；也可点击「已登录，继续」", "warning")
                await manager.broadcast(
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
                while elapsed < login_timeout:
                    if not app_state["task_running"]:
                        await broadcast_log("系统", "任务已取消", "warning")
                        browser.close()
                        app_state["waiting_for_login"] = False
                        return

                    if elapsed % auto_check_every == 0:
                        if app_state["login_confirmed"]:
                            await broadcast_log("系统", "已收到手动确认登录，继续执行", "success")
                            break
                        auto_logged_in = await asyncio.to_thread(detect_logged_in_now)
                        if auto_logged_in:
                            app_state["login_confirmed"] = True
                            await broadcast_log("系统", "检测到已登录，自动继续执行", "success")
                            break

                    await asyncio.sleep(1)
                    elapsed += 1

                    if elapsed % 30 == 0:
                        await broadcast_log(
                            "系统", f"等待登录中... ({elapsed}/{login_timeout}秒)"
                        )

                app_state["waiting_for_login"] = False
                await manager.broadcast(json.dumps({"type": "login_resolved"}))
                await publish_stats_update()

                if not app_state["login_confirmed"] and not await asyncio.to_thread(detect_logged_in_now):
                    await broadcast_log("系统", "登录检测超时，继续尝试抓取职位（可能导致结果为空）", "warning")
            else:
                await broadcast_log("系统", "检测到已登录状态，继续执行...")
                await set_task_phase("searching", "登录成功，开始搜索职位", platform)

            try:
                if not await asyncio.to_thread(browser.is_session_alive):
                    await broadcast_log("系统", "浏览器会话失效，正在自动重建...", "warning")
                    rebuilt = await asyncio.to_thread(browser.ensure_session)
                    if not rebuilt:
                        raise RuntimeError("浏览器会话重建失败")
                    await asyncio.to_thread(browser.open_url, platform_home_url)
                    await asyncio.sleep(2)
                cookies_saved = await asyncio.to_thread(browser.save_cookies)
                if cookies_saved:
                    await broadcast_log("系统", "Cookies已保存")
                else:
                    await broadcast_log("系统", "Cookies未保存（会话未就绪或浏览器拒绝）", "warning")
            except Exception as e:
                await broadcast_log("系统", f"保存Cookies失败: {e}", "warning")

            await broadcast_log("系统", f"{platform_name}登录成功，正在搜索职位...")
            review_session_id = f"review_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}"
            app_state["last_review_session_id"] = review_session_id
            app_state["current_task_session_id"] = review_session_id
            pending_seen_keys = set()
            pending_saved_total = 0

            async def stage_pending_jobs(page_jobs: List[dict], page: int, keyword: str):
                nonlocal pending_saved_total
                if not page_jobs:
                    return
                filtered_page_jobs = await asyncio.to_thread(job_filter.filter_jobs, page_jobs)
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
                    key = job_identity_key(job)
                    if not key or key in pending_seen_keys:
                        continue
                    pending_seen_keys.add(key)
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
                    source=f"crawler_{platform}",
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
                if not app_state["task_running"]:
                    break
                applier.search_config["keywords"] = keyword
                full_config["search"]["keywords"] = keyword
                await broadcast_log(
                    "搜索",
                    f"关键词 [{keyword_index}/{len(search_keywords)}]：{keyword}",
                )
                for page in range(1, max_pages + 1):
                    if not app_state["task_running"]:
                        break

                    while app_state["task_paused"]:
                        await asyncio.sleep(1)
                        if not app_state["task_running"]:
                            browser.close()
                            return

                    if not await asyncio.to_thread(browser.is_session_alive):
                        await broadcast_log("系统", "浏览器会话已失效，任务终止", "error")
                        app_state["task_running"] = False
                        try:
                            browser.close()
                        except:
                            pass
                        return

                    await broadcast_log("搜索", f"正在搜索第 {page} 页...")
                    try:
                        jobs = await asyncio.to_thread(applier.search_jobs, page)
                    except RuntimeError as e:
                        await broadcast_log("搜索", f"第 {page} 页搜索中止: {e}", "warning")
                        jobs = []
                    except Exception as e:
                        await broadcast_log("搜索", f"第 {page} 页搜索异常: {e}", "error")
                        if "invalid session" in str(e).lower() or "browser has closed" in str(e).lower():
                            await broadcast_log("系统", "浏览器会话已失效，任务终止", "error")
                            app_state["task_running"] = False
                            try:
                                browser.close()
                            except:
                                pass
                            return
                        jobs = []

                    if not jobs and platform == "liepin":
                        try:
                            fallback_source = await asyncio.to_thread(browser.get_page_source)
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
                            await broadcast_log("搜索", f"第 {page} 页回退解析失败: {e}", "warning")

                    if not jobs:
                        await broadcast_log("搜索", f"第 {page} 页暂无职位，继续尝试下一页", "warning")
                    else:
                        all_jobs.extend(jobs)
                        await broadcast_log("搜索", f"第 {page} 页找到 {len(jobs)} 个职位")
                        await stage_pending_jobs(jobs, page, keyword)

                    if page < max_pages:
                        import random

                        page_delay = random.uniform(15, 30)
                        await broadcast_log("系统", f"翻页前等待 {page_delay:.1f} 秒...")
                        await asyncio.sleep(page_delay)

            deduped_jobs = dedupe_jobs_by_identity(all_jobs)
            if len(deduped_jobs) != len(all_jobs):
                await broadcast_log("搜索", f"去重后职位数 {len(deduped_jobs)}（原始 {len(all_jobs)}）")
            all_jobs = deduped_jobs
            await broadcast_log("搜索", f"共搜索到 {len(all_jobs)} 个职位")
            
            # Save page source for debugging if no jobs found
            if len(all_jobs) == 0:
                try:
                    if await asyncio.to_thread(browser.is_session_alive):
                        debug_html = await asyncio.to_thread(browser.get_page_source)
                        debug_file = f"data/debug_search_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
                        with open(debug_file, "w", encoding="utf-8") as f:
                            f.write(debug_html)
                        await broadcast_log("系统", f"搜索页面已保存到: {debug_file}", "warning")
                        await broadcast_log("系统", "请检查页面是否正常加载，可能需要登录或验证码", "warning")
                    else:
                        await broadcast_log("系统", "浏览器会话已失效，无法导出调试页面", "warning")
                except Exception as e:
                    await broadcast_log("系统", f"保存调试页面失败: {e}", "warning")

            filtered_jobs = await asyncio.to_thread(job_filter.filter_jobs, all_jobs)
            await broadcast_log("筛选", f"筛选后剩余 {len(filtered_jobs)} 个职位")
            queue = await asyncio.to_thread(applier.prepare_apply_queue, filtered_jobs, None)
            await broadcast_log("筛选", f"待确认候选职位（全量评估）{len(queue)} 个")
            await broadcast_log("系统", f"已写入待确认列表 {pending_saved_total} 条")

            if require_confirmation:
                await broadcast_log("系统", "当前为人工确认模式：请到前端“待确认列表”确认后再执行投递", "warning")
                await set_task_phase("review_pending", "候选列表已生成，等待人工确认", platform)
                browser.close()
                await broadcast_log("系统", "任务完成：已生成候选列表", "success")
                return

            await set_task_phase("applying", "开始按队列投递岗位", platform)
            for job in queue:
                if not app_state["task_running"]:
                    break

                while app_state["task_paused"]:
                    await asyncio.sleep(1)
                    if not app_state["task_running"]:
                        break

                await broadcast_log(
                    "投递",
                    f"正在处理: {job.get('title', '未知')} - {job.get('company', '未知')}",
                )
                status = await run_apply_job_with_heartbeat(
                    applier,
                    job,
                    job.get("company", "未知"),
                    job.get("title", "未知"),
                )
                if status == "success":
                    await broadcast_log(
                        "投递",
                        f"已成功投递 {job.get('company')} - {job.get('title')}",
                        "success",
                    )
                elif status in {"skipped", "dry_run"}:
                    skip_reason = get_apply_skip_reason(applier) if status == "skipped" else "模拟投递"
                    await broadcast_log(
                        "投递",
                        f"已跳过 {job.get('company')} - {job.get('title')}：{skip_reason}",
                        "warning",
                    )
                else:
                    failure_reason = get_apply_failure_reason(applier)
                    await broadcast_log(
                        "投递",
                        f"投递失败 {job.get('company')} - {job.get('title')}：{failure_reason}",
                        "error",
                    )

            browser.close()
            await set_task_phase("completed", "投递任务完成", platform)
            await broadcast_log("系统", "投递任务完成！", "success")

        except Exception as e:
            interrupted_reason = str(e).strip() or "未知异常"
            await broadcast_log("错误", interrupted_reason, "error")
            import traceback

            traceback.print_exc()
        finally:
            app_state["task_running"] = False
            app_state["task_paused"] = False
            if app_state.get("task_phase") not in {"review_pending", "completed", "stopped"}:
                final_reason = interrupted_reason or "网络异常、浏览器会话失效，或任务在等待阶段被中断"
                await broadcast_log("系统", f"任务已中断：{final_reason}", "error")
                app_state["task_phase"] = "idle"
                app_state["task_message"] = "准备就绪"
            await publish_stats_update()

    await run_real_apply()


@app.websocket("/ws/logs")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
