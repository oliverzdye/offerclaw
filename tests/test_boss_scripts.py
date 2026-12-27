"""Exercise both legacy BOSS entry points with an offline, in-memory browser."""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import boss_dedicated_greet as greet, boss_resident_ctl as ctl, boss_resident_daemon as daemon
from src.boss_local_state import BLOCKED, VERIFY, BossSecurityStop
from src.database import Database
from src.job_applier import JobApplier


class JobLinkTests(unittest.TestCase):
    def test_only_one_exact_visible_link_can_be_clicked(self):
        applier = Mock()
        applier._check_stopped.return_value = False
        job = {"job_id": "sample"}
        target = Mock()
        target.get_attribute.return_value = "https://www.zhipin.com/job_detail/sample.html"
        unrelated = Mock()
        unrelated.get_attribute.return_value = "https://example.invalid/job_detail/sample.html"
        applier.browser.find_elements_safe.return_value = [target, target, unrelated]
        self.assertFalse(greet.click_visible_job_card(applier, job))
        target.click.assert_not_called()
        applier.browser.find_elements_safe.return_value = [target, unrelated]
        with patch.object(greet.time, "sleep"):
            self.assertTrue(greet.click_visible_job_card(applier, job))
        target.click.assert_called_once()
        unrelated.click.assert_not_called()


class BossScriptTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(greet.time, "sleep"))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(directory) / "jobs.db"))
        self.summary = dict(skipped_existing=0, skipped_state=0, failed=0, unconfirmed=0)
        self.job = dict(job_id="sample", title="职位", company="示例公司")
        self.button = Mock(text="立即沟通")
        self.applier = JobApplier.__new__(JobApplier)
        self.browser = self.applier.browser = Mock(driver=None)
        self.browser.get_page_source.return_value = "职位详情"
        self.browser.get_current_url.return_value = "https://www.zhipin.com/job_detail/sample.html"
        self.read_button = self.enterContext(patch("src.boss_local_state.read_chat_button",
                                                    return_value=("new", self.button)))
        self.applier.boss_logged_in = Mock(return_value=True)
        self.applier._current_job_deadline = None
        self.applier.human_like_config = {}
        self.applier.dry_run = self.applier.require_confirmation = False
        self.applier.search_config = {}
        self.applier.platform = "boss"
        self.applier.apply_config = {"greeting": "已核对模板"}
        self.applier._should_stop = False
        self.applier.boss_chat_matches = Mock(return_value=True)
        self.applier._send_greeting = Mock(return_value=True)
        self.card = self.enterContext(patch.object(greet, "click_visible_job_card", return_value=True))

    def contact(self):
        return greet.contact_job(self.applier, self.db, self.job, self.summary)

    def assert_no_replay(self, status="unconfirmed"):
        self.assertTrue(self.db.is_applied("sample"))
        self.browser.get_page_source.return_value = "职位详情"
        self.assertEqual(self.contact(), "skipped")
        self.card.assert_called_once()
        self.button.click.assert_called_once()
        with closing(sqlite3.connect(self.db.db_path)) as connection:
            rows = connection.execute("SELECT result FROM apply_logs WHERE action='apply'").fetchall()
        self.assertEqual(rows, [(status,)])
        self.assertEqual(self.summary["unconfirmed"], int(status=="unconfirmed"))

    def test_continue_skips_chat_and_records_contact(self):
        self.button.text = "继续沟通"
        self.read_button.return_value = ("contacted", self.button)
        self.assertEqual(self.contact(), "skipped")
        self.assertTrue(self.db.is_applied("sample"))
        self.assertEqual(self.summary["skipped_existing"], 1)
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_challenge_while_waiting_is_not_a_missing_button(self):
        def wait(_):
            self.browser.get_page_source.return_value = "安全验证"
            return "missing", None

        self.read_button.side_effect = wait
        with self.assertRaisesRegex(BossSecurityStop, "安全验证"):
            self.contact()
        self.assertEqual(self.summary["failed"], 0)
        self.assertFalse(self.db.is_applied("sample"))
        self.applier._send_greeting.assert_not_called()

    def test_only_confirmed_greeting_is_counted_once(self):
        self.assertEqual(self.contact(), "success")
        self.assertEqual(self.summary["contacted"], 1)
        self.assertEqual(self.db.get_job("sample")["status"], "applied")
        self.assertGreaterEqual(self.read_button.call_count, 3)
        self.assertEqual(self.applier.boss_chat_matches.call_count, 2)
        self.applier.boss_chat_matches.assert_called_with(self.job)
        self.assert_no_replay("success")
        self.applier._send_greeting.assert_called_once_with(self.job, "已核对模板")

    def test_job_changed_while_waiting_for_button(self):
        def change(_):
            self.browser.get_current_url.return_value = "https://www.zhipin.com/job_detail/different.html"
            return "new", self.button

        self.read_button.side_effect = change
        self.assertEqual(self.contact(), "skipped")
        self.assertFalse(self.db.is_applied("sample"))
        self.button.click.assert_not_called()

    def test_chat_mismatch_halts_without_greeting_or_replay(self):
        self.applier.wait_for_boss_chat = Mock(return_value=False)
        with self.assertRaises(greet.ContactUnconfirmed):
            self.contact()
        self.assert_no_replay()
        self.applier._send_greeting.assert_not_called()

    def test_stop_after_click_blocks_greeting(self):
        self.button.click.side_effect = self.applier.stop
        with self.assertRaises(greet.ContactUnconfirmed):
            self.contact()
        self.applier._send_greeting.assert_not_called()
        self.assertTrue(self.db.is_applied("sample"))

    def test_another_worker_claimed_job_while_waiting(self):
        def concurrent_contact(_):
            self.read_button.side_effect = None
            self.assertTrue(self.db.reserve_boss_contact(self.job))
            return "new", self.button

        self.read_button.side_effect = concurrent_contact
        self.assertEqual(self.contact(), "skipped")
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_missing_quick_reply_never_retries(self):
        self.applier._send_greeting.return_value = False
        with self.assertRaises(greet.ContactUnconfirmed):
            self.contact()
        self.assert_no_replay()
        self.applier._send_greeting.assert_called_once_with(self.job, "已核对模板")

    def test_lost_click_result_prevents_recontact(self):
        self.button.click.side_effect = TimeoutError()
        with self.assertRaises(greet.ContactUnconfirmed):
            self.contact()
        self.assert_no_replay()
        self.applier._send_greeting.assert_not_called()

    def test_challenge_after_chat_stops_before_quick_reply(self):
        def challenge():
            self.browser.get_page_source.return_value = "安全验证"

        self.button.click.side_effect = challenge
        with self.assertRaisesRegex(BossSecurityStop, "安全验证"):
            self.contact()
        self.assert_no_replay()
        self.applier._send_greeting.assert_not_called()

    def test_block_after_quick_reply_is_not_success(self):
        def block(job, greeting):
            self.browser.get_page_source.return_value = "已暂时被限制访问"
            return True

        self.applier._send_greeting.side_effect = block
        with self.assertRaisesRegex(BossSecurityStop, "限制访问"):
            self.contact()
        self.assert_no_replay()
        self.applier._send_greeting.assert_called_once_with(self.job, "已核对模板")


class BossScriptRunTests(unittest.TestCase):
    def setUp(self):
        self.state = self.enterContext(patch.object(daemon, "write_state"))
        self.wait = self.enterContext(patch.object(daemon, "sleep_with_stop", side_effect=AssertionError))
        self.handlers = self.enterContext(patch.object(daemon.signal, "signal"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.applier = Mock()
        self.browser = Mock()
        self.config = {}
        for script in (daemon, greet):
            self.enterContext(patch.object(script, "parse_args", return_value=Mock(max_contacts_per_round=2)))
            self.enterContext(patch.object(script, "load_config", return_value=self.config))
            self.enterContext(patch.object(script, "Browser", return_value=self.browser))
            self.enterContext(patch.object(script, "JobApplier", return_value=self.applier))
            self.enterContext(patch.object(script, "Database"))

    def test_unattended_scripts_cannot_override_user_preferences(self):
        for key in ("dry_run", "require_confirmation", "boss_review_first"):
            self.config.clear()
            self.config["search" if key == "boss_review_first" else "apply"] = {key: True}
            for script in (daemon, greet):
                with self.subTest(script=script.__name__, key=key):
                    self.assertNotEqual(script.main(), 0)
                    script.Browser.assert_not_called()
                    self.applier.login.assert_not_called()

    def test_launcher_checks_mode_before_preparing_browser(self):
        with patch.object(ctl, "ensure_runtime_dir"), patch.object(ctl, "read_pid", return_value=None), \
                patch.object(ctl.subprocess, "run") as run, patch.object(ctl.subprocess, "Popen") as start:
            for key in ("dry_run", "require_confirmation", "boss_review_first"):
                self.config.clear()
                self.config["search" if key == "boss_review_first" else "apply"] = {key: True}
                self.assertEqual(ctl.start_agent(Mock(prepare_login=True, prepare_current_chrome=True)), 2)
            run.assert_not_called()
            start.assert_not_called()

    def test_launcher_omits_deprecated_retry_flag(self):
        args = Mock(prepare_login=False, prepare_current_chrome=False, use_user_chrome_profile=False)
        with patch.object(ctl, "ensure_runtime_dir"), patch.object(ctl, "read_pid", return_value=None), \
                patch.object(ctl, "PID_FILE"), patch.object(ctl, "open"), \
                patch.object(ctl.subprocess, "Popen") as start:
            self.assertEqual(ctl.start_agent(args), 0)
        self.assertNotIn("--blocked-retry-seconds", start.call_args.args[0])

    def test_sigterm_stops_applier(self):
        def stop():
            handlers = dict(call.args for call in self.handlers.call_args_list)
            handlers[daemon.signal.SIGTERM](daemon.signal.SIGTERM, None)
            return True

        self.applier.login.side_effect = stop
        self.assertEqual(daemon.main(), 0)
        self.applier.stop.assert_called_once()
        self.assertEqual(self.state.call_args.args[0]["status"], "stopped")

    def test_dedicated_stops_before_navigating_away_from_verification(self):
        self.applier.ensure_boss_access.side_effect = BossSecurityStop(VERIFY)
        self.assertEqual(greet.main(), 1)
        result = json.loads(self.output.getvalue())
        self.assertFalse(result["success"])
        self.assertTrue(result["security_required"])
        self.assertFalse(result["recommend_processed"])
        self.browser.open_url.assert_not_called()
        self.browser.close.assert_not_called()

    def test_resident_does_not_poll_or_restart_after_security_stop(self):
        with patch.object(daemon, "collect_search_jobs", side_effect=BossSecurityStop(BLOCKED)) as search, \
                patch.object(daemon, "collect_recommend_jobs") as recommend:
            self.assertEqual(daemon.main(), 1)
        search.assert_called_once()
        recommend.assert_not_called()
        self.wait.assert_not_called()
        self.assertEqual(self.state.call_args.args[0]["status"], "blocked")
        self.browser.close.assert_not_called()

    def test_resident_stops_immediately_if_verification_appears_in_chat(self):
        with patch.object(daemon, "collect_search_jobs", return_value=[{}, {}]), \
                patch.object(daemon, "collect_recommend_jobs", return_value=[]), \
                patch.object(daemon, "contact_job", side_effect=BossSecurityStop(VERIFY)) as contact:
            self.assertEqual(daemon.main(), 1)
        contact.assert_called_once()
        self.wait.assert_not_called()
        self.assertEqual(self.state.call_args.args[0]["status"], "verification")
        self.browser.close.assert_not_called()
