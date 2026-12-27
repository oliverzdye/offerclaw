"""Exercise CLI stop handling without a browser, a live scheduler, or disk writes."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

import main
from src.job_applier import JobApplier
from src.boss_local_state import BLOCKED, LOGIN, NO_BUTTON, UNCONFIRMED, VERIFY, BossSecurityStop


class CliDefaultsTests(unittest.TestCase):
    def test_first_cli_run_requires_explicit_confirmation(self):
        cfg = main.load_config(Path(__file__).resolve().parents[1] / "config/config.example.yaml")
        worker = JobApplier.__new__(JobApplier)
        worker.require_confirmation = cfg["apply"]["require_confirmation"]
        with patch("builtins.input", side_effect=["", "n", "y"]):
            self.assertFalse(worker._confirm_before_apply({}, "你好"))
            self.assertFalse(worker._confirm_before_apply({}, "你好"))
            self.assertTrue(worker._confirm_before_apply({}, "你好"))


class BossSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.config = {"search": {"platform": "boss"}, "schedule": {"times": ["09:00", "14:00"]}}
        self.browser = self.enterContext(patch.object(main, "Browser"))
        db = self.enterContext(patch.object(main, "Database")).return_value
        db.get_today_applied_count.return_value = 0
        jobs = [{"job_id": "one"}, {"job_id": "two"}]
        job_filter = self.enterContext(patch.object(main, "JobFilter")).return_value
        job_filter.filter_jobs.return_value = jobs
        self.worker = self.enterContext(patch.object(main, "JobApplier")).return_value
        self.worker.login.return_value = True
        self.worker.search_jobs.return_value = jobs
        self.worker.prepare_apply_queue.return_value = jobs
        self.worker.run_batch.return_value = dict(success=0, failed=0, skipped=0, unconfirmed=1)
        self.worker.last_failure_reason = ""
        self.enterContext(patch.object(main, "open", mock_open()))
        self.enterContext(patch.object(main.os, "makedirs"))
        self.enterContext(patch.object(main, "logger"))
        self.prompt = self.enterContext(patch("builtins.input"))
        self.scheduler = Mock()
        module = Mock()
        module.BlockingScheduler.return_value = self.scheduler
        self.enterContext(patch.dict(sys.modules, {"apscheduler.schedulers.blocking": module}))

    def slots(self):
        main.run_scheduled(self.config)
        first, second = self.scheduler.add_job.call_args_list[-2:]
        return [lambda job=job: job.args[0](*job.kwargs["args"]) for job in (first, second)]

    def tearDown(self):
        self.prompt.assert_not_called()

    def test_cli_detects_challenge_while_loading_first_detail(self):
        self.worker.get_job_detail.side_effect = BossSecurityStop(VERIFY)
        self.assertEqual(main.run_once(self.config), VERIFY)
        self.worker.get_job_detail.assert_called_once_with("one")
        self.worker.prepare_apply_queue.assert_not_called()
        self.worker.run_batch.assert_not_called()
        self.browser.return_value.close.assert_called_once()

    def test_security_exception_pauses_scheduled_search_and_pending_callbacks(self):
        self.worker.search_jobs.side_effect = BossSecurityStop(BLOCKED)
        first, queued = self.slots()
        first()
        queued()
        self.scheduler.pause.assert_called_once()
        self.worker.search_jobs.assert_called_once_with(1)
        self.worker.get_job_detail.assert_not_called()
        self.browser.return_value.close.assert_called_once()

    def test_failed_login_pauses_without_waiting_for_terminal_input(self):
        self.worker.login.return_value = False
        first, second = self.slots()
        first()
        second()
        self.worker.login.assert_called_once()
        self.worker.search_jobs.assert_not_called()
        self.scheduler.pause.assert_called_once()

    def test_unconfirmed_batch_with_challenge_needs_explicit_restart(self):
        for reason in (BLOCKED, LOGIN, VERIFY):
            with self.subTest(reason=reason):
                self.scheduler.reset_mock()
                self.worker.reset_mock()
                self.worker.last_failure_reason = reason
                first, second = self.slots()
                first()
                second()
                self.scheduler.pause.assert_called_once()
                self.worker.run_batch.assert_called_once()
                self.worker.last_failure_reason = ""
                restarted, _ = self.slots()
                restarted()
                self.assertEqual(self.worker.run_batch.call_count, 2)

    def test_overlapping_slot_is_skipped_but_ordinary_failure_does_not_pause(self):
        first, second = self.slots()
        self.worker.last_failure_reason = NO_BUTTON
        self.worker.login.side_effect = lambda: second() or True
        first()
        self.worker.login.assert_called_once()
        self.worker.login.side_effect = None
        self.worker.last_failure_reason = UNCONFIRMED
        second()
        self.assertEqual(self.worker.run_batch.call_count, 2)
        self.scheduler.pause.assert_not_called()

    def test_liepin_keeps_its_own_scheduler_behavior(self):
        self.config["search"]["platform"] = "lp"
        self.worker.dry_run = True
        self.worker.last_failure_reason = "猎聘安全验证"
        first, second = self.slots()
        first()
        second()
        self.assertEqual(self.worker.run_batch.call_count, 2)
        self.scheduler.pause.assert_not_called()
