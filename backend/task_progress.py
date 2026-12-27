"""One resumable BS task per local account. No browser or authentication state."""
import sqlite3
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

_KEY = "bs_progress_v1"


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


class BossProgress(BaseModel):
    task: TaskConfig
    session_id: str = Field(min_length=1)
    keywords: list[str]
    max_pages: int = Field(ge=1)
    completed_pages: int = Field(default=0, ge=0)
    login_page_lost: bool = False
    settings_id: str
    # Bind a confirmation dialog to a single attempt, including after a reload.
    resume_key: str = Field(default_factory=lambda: uuid4().hex)

    @property
    def total_pages(self):
        return len(self.keywords) * self.max_pages

    @property
    def search_done(self):
        return self.completed_pages >= self.total_pages

    def counts(self, db):
        outstanding = "approved" if self.task.run_approved_only else "pending"
        return db.execute(
            "SELECT COUNT(*), COALESCE(SUM(status = ?), 0) FROM apply_records WHERE session_id = ?",
            (outstanding, self.session_id),
        ).fetchone()

    def can_resume(self, db):
        if not self.search_done:
            return True
        return not self.task.review_first and self.counts(db)[1] > 0

    def public(self, db):
        saved, remaining = self.counts(db)
        index, offset = divmod(self.completed_pages, self.max_pages)
        return {
            "stage": "delivery" if self.search_done else "search",
            "mode": "approved" if self.task.run_approved_only else "review" if self.task.review_first else "direct",
            "dry_run": self.task.dry_run,
            "keyword": "" if self.search_done else self.keywords[index],
            "city": self.task.city,
            "preset_id": self.task.job_preset_id,
            "page": 0 if self.search_done else offset + 1,
            "max_pages": self.max_pages,
            "completed_pages": self.completed_pages,
            "total_pages": self.total_pages,
            "saved_count": saved,
            "remaining": remaining,
            "resume_key": self.resume_key,
        }

    def save(self, db: sqlite3.Connection):
        db.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)", (_KEY, self.model_dump_json()))


def clear(db: sqlite3.Connection):
    db.execute("DELETE FROM app_meta WHERE key=?", (_KEY,))


def load(db: sqlite3.Connection) -> Optional[BossProgress]:
    row = db.execute("SELECT value FROM app_meta WHERE key=?", (_KEY,)).fetchone()
    if not row:
        return None
    try:
        progress = BossProgress.model_validate_json(row[0], strict=True)
        if (progress.task.platform == "boss" and progress.completed_pages <= progress.total_pages
                and progress.task.run_approved_only == (not progress.keywords)):
            return progress
    except ValidationError:
        pass
    # Unreadable progress must never be used to dispatch work.
    clear(db)
    return None
