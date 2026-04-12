import sqlite3
import os
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import pandas as pd
from loguru import logger


class Database:
    def __init__(self, db_path: str = "data/jobs.db"):
        self.db_path = db_path
        self.apply_records_db_path = os.path.join(os.path.dirname(db_path) or "data", "apply_records.db")
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self._init_db()

    CONTACTED_STATUSES = {"applied", "chatting"}

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE,
                title TEXT,
                company TEXT,
                salary TEXT,
                salary_min INTEGER,
                salary_max INTEGER,
                experience TEXT,
                education TEXT,
                location TEXT,
                hr_name TEXT,
                hr_title TEXT,
                company_size TEXT,
                company_stage TEXT,
                industry TEXT,
                description TEXT,
                url TEXT,
                score REAL DEFAULT 0,
                status TEXT DEFAULT 'new',
                applied_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS apply_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT,
                action TEXT,
                result TEXT,
                message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_jobs_applied_at ON jobs(applied_at)')
        conn.commit()
        conn.close()

    def save_job(self, job: Dict) -> bool:
        conn = self._get_conn()
        cursor = conn.cursor()
        try:
            job_id = job.get('job_id')
            cursor.execute('SELECT status FROM jobs WHERE job_id = ?', (job_id,))
            existing = cursor.fetchone()
            if existing:
                existing_status = existing['status']
                if existing_status in self.CONTACTED_STATUSES:
                    return False
                cursor.execute('''
                    UPDATE jobs SET
                        title = ?, company = ?, salary = ?, salary_min = ?, salary_max = ?,
                        experience = ?, education = ?, location = ?, hr_name = ?, hr_title = ?,
                        company_size = ?, company_stage = ?, industry = ?, description = ?,
                        url = ?, score = ?, updated_at = ?
                    WHERE job_id = ?
                ''', (
                    job.get('title'), job.get('company'), job.get('salary'),
                    job.get('salary_min', 0), job.get('salary_max', 0),
                    job.get('experience'), job.get('education'), job.get('location'),
                    job.get('hr_name'), job.get('hr_title'),
                    job.get('company_size'), job.get('company_stage'),
                    job.get('industry'), job.get('description'),
                    job.get('url'), job.get('score', 0),
                    datetime.now(), job_id
                ))
            else:
                cursor.execute('''
                    INSERT INTO jobs 
                    (job_id, title, company, salary, salary_min, salary_max, 
                     experience, education, location, hr_name, hr_title, 
                     company_size, company_stage, industry, description, url, score, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    job_id, job.get('title'), job.get('company'), job.get('salary'),
                    job.get('salary_min', 0), job.get('salary_max', 0),
                    job.get('experience'), job.get('education'), job.get('location'),
                    job.get('hr_name'), job.get('hr_title'),
                    job.get('company_size'), job.get('company_stage'),
                    job.get('industry'), job.get('description'),
                    job.get('url'), job.get('score', 0), datetime.now()
                ))
            conn.commit()
            return True
        except Exception as e:
            logger.error(f"保存职位失败: {e}")
            return False
        finally:
            conn.close()

    def save_jobs(self, jobs: List[Dict]) -> int:
        saved = 0
        for job in jobs:
            if self.save_job(job):
                saved += 1
        return saved

    def update_status(self, job_id: str, status: str):
        conn = self._get_conn()
        cursor = conn.cursor()
        applied_at = datetime.now() if status in ['applied', 'chatting'] else None
        cursor.execute('''
            UPDATE jobs SET status = ?, applied_at = ?, updated_at = ?
            WHERE job_id = ?
        ''', (status, applied_at, datetime.now(), job_id))
        conn.commit()
        conn.close()

    def log_action(self, job_id: str, action: str, result: str, message: str = ""):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO apply_logs (job_id, action, result, message)
            VALUES (?, ?, ?, ?)
        ''', (job_id, action, result, message))
        conn.commit()
        conn.close()

    def get_job(self, job_id: str) -> Optional[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM jobs WHERE job_id = ?', (job_id,))
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else None

    def get_jobs_by_status(self, status: str) -> List[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM jobs WHERE status = ? ORDER BY score DESC', (status,))
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def get_today_applied_count(self) -> int:
        conn = self._get_conn()
        cursor = conn.cursor()
        today = datetime.now().strftime('%Y-%m-%d')
        cursor.execute('''
            SELECT COUNT(*) FROM jobs 
            WHERE status = 'applied' AND DATE(applied_at) = ?
        ''', (today,))
        count = cursor.fetchone()[0]
        conn.close()
        return count

    def get_statistics(self, days: int = 7) -> Dict:
        conn = self._get_conn()
        cursor = conn.cursor()
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        cursor.execute('''
            SELECT 
                COUNT(*) as total_jobs,
                SUM(CASE WHEN status = 'applied' THEN 1 ELSE 0 END) as total_applied,
                SUM(CASE WHEN status = 'new' THEN 1 ELSE 0 END) as total_new,
                SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) as total_skipped
            FROM jobs WHERE DATE(created_at) >= ?
        ''', (start_date,))
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else {}

    def is_applied(self, job_id: str) -> bool:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT status FROM jobs WHERE job_id = ?', (job_id,))
        row = cursor.fetchone()
        conn.close()
        if not row:
            return False
        return row['status'] in self.CONTACTED_STATUSES

    def is_applied_by_company_title(self, company: str, title: str) -> bool:
        if not company or not title:
            return False
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT status FROM jobs WHERE company = ? AND title = ?",
            (company.strip(), title.strip())
        )
        row = cursor.fetchone()
        conn.close()
        if not row:
            return False
        return row['status'] in self.CONTACTED_STATUSES

    def has_successful_apply_record(self, job_url: str = "", company: str = "", title: str = "") -> bool:
        if not os.path.exists(self.apply_records_db_path):
            return False
        conn = sqlite3.connect(self.apply_records_db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        try:
            if job_url:
                cursor.execute(
                    """
                    SELECT 1 FROM apply_records
                    WHERE job_url = ? AND status = 'success'
                    LIMIT 1
                    """,
                    (job_url.strip(),),
                )
                if cursor.fetchone():
                    return True
            if company and title:
                cursor.execute(
                    """
                    SELECT 1 FROM apply_records
                    WHERE company = ? AND job_title = ? AND status = 'success'
                    LIMIT 1
                    """,
                    (company.strip(), title.strip()),
                )
                if cursor.fetchone():
                    return True
            return False
        finally:
            conn.close()

    def export_to_excel(self, filepath: str, status: str = None):
        conn = self._get_conn()
        if status:
            df = pd.read_sql_query(
                'SELECT * FROM jobs WHERE status = ? ORDER BY score DESC',
                conn, params=(status,)
            )
        else:
            df = pd.read_sql_query('SELECT * FROM jobs ORDER BY score DESC', conn)
        conn.close()
        df.to_excel(filepath, index=False)
        logger.info(f"数据已导出到 {filepath}")

    def get_pending_jobs(self, limit: int = 50) -> List[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM jobs 
            WHERE status = 'new' AND score > 0
            ORDER BY score DESC 
            LIMIT ?
        ''', (limit,))
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]
