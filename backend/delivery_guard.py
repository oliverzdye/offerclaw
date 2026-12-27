"""One durable in-flight delivery per workspace. The caller owns the transaction."""

import json
import sqlite3
from typing import NamedTuple
from urllib.parse import urlsplit

# Keep the original key and accept legacy two-item BS reservations.
_KEY = "boss_delivery_inflight"
_INTERRUPTED = "投递中断，请在 BS 聊天中核实招呼语是否已发出，系统不会重复发送。"
LP_INTERRUPTED = "发送中断，请在 LP 核对聊天和投递记录，系统不会重复发送。"


def platform_for_url(value):
    """Use one URL policy for public links, filters, bulk selection and dispatch."""
    if not isinstance(value, str) or not value:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        # Accessing .port also validates non-numeric or out-of-range ports.
        if (url.scheme != "https" or url.username is not None or url.password is not None
                or url.port == 0 or "\\" in url.netloc or any(c.isspace() for c in host)):
            return None
    except ValueError:
        return None
    for platform, domain in (("boss", "zhipin.com"), ("liepin", "liepin.com")):
        if host == domain or host.endswith("." + domain):
            return platform
    return None


def _approved_url(db, record_id, session_id, platform):
    row = db.execute(
        "SELECT job_url FROM apply_records WHERE id=? AND session_id=? AND status='approved'",
        (record_id, session_id),
    ).fetchone()
    if row and platform in ("boss", "liepin") and platform_for_url(row[0]) == platform:
        return row[0]
    return None


def begin(db: sqlite3.Connection, record_id: int, session_id: str, *,
          platform="boss", attempted_at=None) -> None:
    """Reserve this send before browser work, without changing the deduplication status."""
    url = _approved_url(db, record_id, session_id, platform) if session_id else None
    if not url:
        raise RuntimeError("岗位状态已变化，请重新核对投递记录。")
    # Repeat the predicates in the write so a concurrent edit cannot slip
    # between URL validation and the start of SQLite's write transaction.
    inserted = db.execute(
        """INSERT INTO app_meta(key, value)
           SELECT ?, ? FROM apply_records
           WHERE id=? AND session_id=? AND status='approved' AND job_url=?
           ON CONFLICT(key) DO NOTHING""",
        (_KEY, json.dumps([record_id, session_id, platform, attempted_at]), record_id, session_id, url),
    ).rowcount
    if not inserted:
        raise RuntimeError("投递状态尚未确认，请先核对投递记录。")


def finish(db: sqlite3.Connection, record_id: int) -> bool:
    """Clear only this record's reservation alongside its known outcome."""
    return bool(db.execute(
        "DELETE FROM app_meta WHERE key=? AND json_extract(value, '$[0]')=?",
        (_KEY, record_id),
    ).rowcount)


class InterruptedDelivery(NamedTuple):
    platform: str
    record_id: int


def recover(db: sqlite3.Connection) -> InterruptedDelivery | None:
    """Quarantine an interrupted approval and identify the exact record to check."""
    # Some ECS images ship SQLite before 3.35. Lock the read and delete in
    # the same write transaction, including when no caller transaction exists.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT value FROM app_meta WHERE key=?", (_KEY,)).fetchone()
    if row is None:
        return None
    db.execute("DELETE FROM app_meta WHERE key=?", (_KEY,))
    record_id, session_id, *metadata = json.loads(row[0])
    platform, attempted_at = metadata or ("boss", None)
    if not _approved_url(db, record_id, session_id, platform):
        return None
    reason = LP_INTERRUPTED if platform == "liepin" else _INTERRUPTED
    # Count an interrupted send against the actual delivery day and limits,
    # even if the job was saved days earlier or the service restarts tomorrow.
    timestamp = ", applied_at=?" if attempted_at else ""
    params = [reason, attempted_at] if attempted_at else [reason]
    changed = db.execute(
        f"""UPDATE apply_records SET status='unconfirmed', error_message=?{timestamp}
            WHERE id=? AND session_id=? AND status='approved'""",
        (*params, record_id, session_id),
    ).rowcount
    return InterruptedDelivery(platform, record_id) if changed else None
