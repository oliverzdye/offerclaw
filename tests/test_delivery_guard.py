import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend import delivery_guard as guard


class DeliveryGuardTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "records.db"
        self.db = self.connect()
        with self.db as db:
            db.execute("CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO app_meta VALUES ('unrelated', 'unchanged')")
            db.execute("""CREATE TABLE apply_records (
                id INTEGER PRIMARY KEY, session_id TEXT, status TEXT, job_url TEXT, error_message TEXT
            )""")
            db.executemany("INSERT INTO apply_records VALUES (?, ?, ?, ?, NULL)", [
                (1, "selected_a", "approved", "https://www.zhipin.com/job_detail/one.html"),
                (2, "selected_a", "approved", "https://m.zhipin.com/job_detail/two.html"),
                (3, "review_b", "approved", "https://zhipin.com/job_detail/three.html"),
                (4, "selected_a", "pending", "https://www.zhipin.com/job_detail/four.html"),
                (5, "selected_a", "approved", "https://www.liepin.com/job/5.shtml"),
            ])

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        return db

    def statuses(self, db):
        return [row[0] for row in db.execute("SELECT status FROM apply_records ORDER BY id")]

    def test_restart_marks_only_the_interrupted_record_and_never_repeats(self):
        with self.db as db:
            guard.begin(db, 1, "selected_a")
            self.assertEqual(self.statuses(db)[0], "approved")
        self.db.close()
        with self.connect() as db:
            self.assertTrue(guard.recover(db))
            self.assertFalse(guard.recover(db))
            self.assertEqual(self.statuses(db), ["unconfirmed", "approved", "approved", "pending", "approved"])
            hint = db.execute("SELECT error_message FROM apply_records WHERE id=1").fetchone()[0]
            self.assertIn("核实招呼语是否已发出", hint)
            self.assertNotIn("简历", hint)
            self.assertEqual(dict(db.execute("SELECT key, value FROM app_meta")), {"unrelated": "unchanged"})
            with self.assertRaises(RuntimeError):
                guard.begin(db, 1, "selected_a")

    def test_distinct_connection_cannot_overwrite_active_record_or_end_another(self):
        with self.db as db:
            guard.begin(db, 1, "selected_a")
        with self.connect() as other:
            for record_id, batch in [(1, "selected_a"), (2, "selected_a"), (3, "review_b")]:
                with self.assertRaises(RuntimeError):
                    guard.begin(other, record_id, batch)
            self.assertFalse(guard.finish(other, 2))
        with self.db as db:
            self.assertTrue(guard.finish(db, 1))
            self.assertFalse(guard.finish(db, 1))
            self.assertFalse(guard.recover(db))
            self.assertEqual(self.statuses(db)[0], "approved")
            guard.begin(db, 3, "review_b")
            self.assertTrue(guard.recover(db))
            self.assertEqual(self.statuses(db)[2], "unconfirmed")

    def test_unapproved_other_platform_or_wrong_batch_cannot_start(self):
        with self.db as db:
            for record_id, batch in [(1, "review_b"), (1, ""), (4, "selected_a"),
                                     (5, "selected_a"), (99, "selected_a")]:
                with self.assertRaises(RuntimeError):
                    guard.begin(db, record_id, batch)
            for url in ("http://www.zhipin.com/", "https://zhipin.com.invalid/",
                        "https://invalid.test/www.zhipin.com/", "https://invalid.test@www.zhipin.com/",
                        "https://[invalid", None):
                db.execute("UPDATE apply_records SET job_url=? WHERE id=1", (url,))
                with self.assertRaises(RuntimeError):
                    guard.begin(db, 1, "selected_a")
            self.assertFalse(guard.recover(db))

    def test_stale_marker_cannot_reclassify_a_different_or_completed_job(self):
        for change in ("status='success'", "status='failed'", "status='unconfirmed'",
                       "session_id='other'", "job_url='https://www.liepin.com/job/1.shtml'"):
            with self.subTest(change=change), self.db as db:
                guard.begin(db, 1, "selected_a")
                db.execute("UPDATE apply_records SET " + change + ", error_message='keep' WHERE id=1")
                self.assertFalse(guard.recover(db))
                self.assertEqual(db.execute("SELECT error_message FROM apply_records WHERE id=1").fetchone()[0], "keep")
                db.rollback()

    def test_rollback_restores_reservation_and_record_together(self):
        with self.db as db:
            guard.begin(db, 2, "selected_a")
        self.assertTrue(guard.recover(self.db))
        self.db.rollback()
        self.assertEqual(self.statuses(self.db)[1], "approved")
        self.assertTrue(guard.finish(self.db, 2))
        self.db.rollback()
        with self.db as db:
            self.assertTrue(guard.recover(db))
