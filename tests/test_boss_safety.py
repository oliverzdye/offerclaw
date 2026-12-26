"""Isolated Selenium doubles. No driver, accounts, network or live messages."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from src.database import Database
from src.job_applier import JobApplier


class BossSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(folder) / 'jobs.db'))
        self.browser = Mock()
        self.browser.driver = None
        self.browser.execute_script.return_value = {'chat': '', 'toast': ''}
        self.browser.get_page_source.return_value = '职位详情'
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/job_detail/1.html'
        self.button = Mock(text='立即沟通')
        self.browser.wait_for_clickable.return_value = self.button
        self.applier = a = JobApplier({'search': {'platform': 'boss'}, 'apply': {'resume_file': ''}},
                                     self.browser, self.db)
        a.boss_chat_matches = Mock(return_value=True)
        a.browser_actions = Mock()
        a.browser_actions.run.return_value = {'ok': True}
        for name in ('_random_pause', '_simulate_human_mouse_behavior', '_hover_random_elements',
                     '_scroll_page_smoothly', '_send_greeting', '_try_send_resume_from_chat'):
            setattr(a, name, Mock(return_value=True))
        self.enterContext(patch('src.job_applier.time.sleep'))
        self.jobs = [dict(job_id=str(i), title='岗位'+str(i), company='示例',
                          url=f'https://www.zhipin.com/job_detail/{i}.html') for i in (1, 2)]

    def test_verification_during_button_wait_is_not_a_timeout(self):
        def timeout(*args, **kwargs):
            self.browser.get_page_source.return_value = '安全验证'
            return None
        self.browser.wait_for_clickable.side_effect = timeout
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertIn('安全验证', self.applier.last_failure_reason)
        self.assertTrue(self.applier.last_job_metrics['manual_review'])
        self.applier._send_greeting.assert_not_called()

    def test_real_timeout_is_distinct(self):
        self.browser.wait_for_clickable.return_value = None
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertIn('沟通按钮', self.applier.last_failure_reason)
        self.assertNotIn('安全验证', self.applier.last_failure_reason)

    def test_only_one_worker_can_claim_a_position(self):
        barrier = Barrier(4)
        def claim(_):
            barrier.wait(timeout=3)
            return self.db.reserve_boss_contact(self.jobs[0])
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(sum(workers.map(claim, range(4))), 1)
        alias = dict(self.jobs[0], job_id='other', url=self.jobs[1]['url'])
        self.assertFalse(self.db.reserve_boss_contact(alias))

    def test_missing_local_resume_does_not_open_a_chat(self):
        self.applier.require_configured_resume = True
        self.applier.resume_file = str(Path(self.db.db_path).with_name('missing.pdf'))
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertIn('简历文件', self.applier.last_failure_reason)
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_wrong_job_link_never_opens_or_claims_the_position(self):
        self.jobs[0]['url'] = 'https://www.zhipin.com.example.invalid/job_detail/1.html'
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.applier.browser_actions.run_checked.assert_not_called()
        self.button.click.assert_not_called()
        self.assertFalse(self.db.is_applied('1'))

    def test_redirect_to_another_job_cannot_mark_requested_job_as_contacted(self):
        self.browser.get_current_url.return_value = self.jobs[1]['url']
        self.button.text = '继续沟通'
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'failed')
        self.assertFalse(self.db.is_applied('1'))
        self.button.click.assert_not_called()

    def test_sign_in_page_is_allowed_only_during_manual_login(self):
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/web/user/?ka=sign'
        self.browser.get_page_source.return_value = '短信验证码'
        self.assertFalse(self.applier.boss_logged_in())
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['failed'], 1)
        self.assertIn('登录状态', self.applier.last_failure_reason)
        self.applier.browser_actions.run_checked.assert_not_called()

    def test_login_expiry_after_entry_stops_batch_and_preserves_contact(self):
        def expire():
            self.browser.get_current_url.return_value = 'https://www.zhipin.com/web/passport/login'
        self.button.click.side_effect = expire
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['unconfirmed'], 1)
        self.assertIn('登录状态', self.applier.last_failure_reason)
        self.assertTrue(self.db.is_applied('1'))
        self.applier.browser_actions.run_checked.assert_called_once()
        self.applier._send_greeting.assert_not_called()

    def test_block_stops_batch_including_when_old_wait_setting_is_disabled(self):
        self.applier.search_config['stop_on_security_verification'] = False
        self.browser.get_page_source.return_value = '您已暂时被限制访问'
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['failed'], 1)
        self.assertIn('限制访问', self.applier.last_failure_reason)
        self.button.click.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_login_challenge_overrides_navigation_markers(self):
        self.browser.get_current_url.return_value = 'https://www.zhipin.com/'
        self.browser.get_page_source.return_value = '我的 消息 安全验证'
        with self.assertRaisesRegex(RuntimeError, '安全验证'):
            self.applier.login()
        self.browser.open_url.assert_not_called()
        self.browser.load_cookies.assert_not_called()

    def test_blocked_search_does_not_fall_back(self):
        self.applier.search_config['strict_browser_search'] = False
        self.browser.rotate_proxy.return_value = False
        self.browser.driver = Mock(page_source='job-list')
        self.browser.execute_script.return_value = '行为验证'
        self.browser.get_page_source.return_value = '行为验证'
        self.applier._fetch_page_source_via_http = Mock(return_value='')
        self.applier._load_jobs_from_cache = Mock(return_value=[])
        with self.assertRaisesRegex(RuntimeError, '验证'):
            self.applier.search_jobs()
        self.applier._fetch_page_source_via_http.assert_not_called()
        self.applier._load_jobs_from_cache.assert_not_called()

    def test_http_denial_is_terminal(self):
        self.applier.search_config['strict_browser_search'] = False
        for code in (403, 429):
            with self.subTest(code=code), patch('src.job_applier.urlopen',
                    side_effect=HTTPError('https://example.invalid/', code, '', {}, None)) as fetch:
                with self.assertRaisesRegex(RuntimeError, '限制访问'):
                    self.applier.search_jobs(browser_first=False)
                fetch.assert_called_once()

    def test_verification_after_click_stops_batch_without_replaying(self):
        def challenge():
            self.browser.get_page_source.return_value = '安全验证'
        self.button.click.side_effect = challenge
        result = self.applier.run_batch(self.jobs)
        self.assertEqual(result['unconfirmed'], 1)
        self.assertEqual(result['success'] + result['failed'], 0)
        self.assertIn('安全验证', self.applier.last_failure_reason)
        self.applier._send_greeting.assert_not_called()
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.button.click.assert_called_once()

    def test_lost_click_result_never_retries(self):
        self.button.click.side_effect = RuntimeError('stale after click')
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.button.click.assert_called_once()
        self.assertTrue(self.db.is_applied('1'))
        self.applier._send_greeting.assert_not_called()

    def test_unconfirmed_greeting_prevents_resume_and_duplicate_contact(self):
        self.applier._send_greeting.return_value = False
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.applier._try_send_resume_from_chat.assert_not_called()
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'skipped')
        self.assertTrue(self.db.is_applied('1'))

    def test_unconfirmed_early_resume_is_not_repeated(self):
        self.applier.boss_select_resume_before_greeting = True
        self.applier._try_send_resume_from_chat.return_value = False
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.applier._try_send_resume_from_chat.assert_called_once()
        self.applier._send_greeting.assert_not_called()

    def test_preexisting_receipt_never_causes_new_send(self):
        self.applier._page_contains_resume_sent_tokens = Mock(return_value=True)
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.applier._try_send_resume_from_chat.assert_not_called()
        self.applier._send_greeting.assert_not_called()

    def test_only_new_receipt_is_success(self):
        self.applier._page_contains_resume_sent_tokens = Mock(side_effect=[False, False, True])
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'success')
        self.assertEqual(self.db.get_job('1')['status'], 'applied')
        self.applier._try_send_resume_from_chat.assert_called_once()

    def test_no_receipt_no_success(self):
        self.applier._page_contains_resume_sent_tokens = Mock(return_value=False)
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'unconfirmed')
        self.assertEqual(self.db.get_job('1')['status'], 'chatting')
        self.applier._try_send_resume_from_chat.assert_called_once()

    def test_dry_run_does_not_access_browser(self):
        self.applier.dry_run = True
        self.assertEqual(self.applier.apply_job(self.jobs[0]), 'dry_run')
        self.assertFalse(self.browser.mock_calls)
        self.assertFalse(self.applier.browser_actions.mock_calls)
