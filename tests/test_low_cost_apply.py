import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from src.ai_assistant import ApplyAIAssistant
from src.boss_local_state import DEFAULT_GREETING, LEGACY_GREETING, classify_chat_button
from src.job_applier import JobApplier
from src.database import Database


class BossLocalStateTests(unittest.TestCase):
    def test_existing_chat_is_not_a_new_contact(self):
        self.assertEqual(classify_chat_button("继续沟通"), "contacted")
        self.assertEqual(classify_chat_button("立即沟通"), "new")
        self.assertEqual(classify_chat_button("已下线"), "unavailable")

class GreetingCostTests(unittest.TestCase):
    def test_review_preview_does_not_call_model(self):
        applier = JobApplier.__new__(JobApplier)
        applier.apply_config = {"ai": {"enabled": True}, "auto_greet": True}
        applier.ai_assistant = SimpleNamespace(generate_message=Mock(return_value="AI 招呼"))
        job = {"title": "产品经理"}
        self.assertEqual(applier._resolve_greeting(job, allow_ai=False), "您好，我对这个职位很感兴趣。")
        applier.ai_assistant.generate_message.assert_not_called()
        self.assertEqual(applier._resolve_greeting(job), "AI 招呼")

    def test_reviewed_message_is_sent_without_new_model_call(self):
        applier = JobApplier.__new__(JobApplier)
        applier.apply_config = {"ai": {"enabled": True}, "auto_greet": True}
        applier.ai_assistant = SimpleNamespace(generate_message=Mock(return_value="AI 招呼"))
        self.assertEqual(applier._resolve_greeting({"_ai_message": "已审核的招呼"}), "已审核的招呼")
        applier.ai_assistant.generate_message.assert_not_called()

    def test_queue_uses_template_without_model_call(self):
        applier = JobApplier.__new__(JobApplier)
        applier.apply_config = {"ai": {"enabled": True}, "auto_greet": True}
        applier.ai_assistant = SimpleNamespace(generate_message=Mock(return_value="AI 招呼"))
        applier.require_confirmation = True
        applier.db = Mock()
        applier.db.is_applied.return_value = False
        applier.db.is_applied_by_company_title.return_value = False
        applier.db.has_successful_apply_record.return_value = False
        applier.db.has_contacted_apply_record.return_value = False
        queue = applier.prepare_apply_queue([{
            "job_id": "j1", "title": "产品经理", "company": "公司", "url": "https://www.zhipin.com/job_detail/j1.html"
        }])
        self.assertEqual(queue[0]["_ai_message"], "您好，我对这个职位很感兴趣。")
        applier.ai_assistant.generate_message.assert_not_called()

    def test_bs_uses_only_template_and_retires_the_default_attachment_message(self):
        applier = JobApplier.__new__(JobApplier)
        applier.platform = "boss"
        applier.apply_config = {"ai": {"enabled": True}, "auto_greet": True}
        applier.ai_assistant = SimpleNamespace(generate_message=Mock(return_value="AI 招呼"))
        self.assertEqual(applier._resolve_greeting({}), DEFAULT_GREETING)
        self.assertEqual(applier._resolve_greeting({"_ai_message": LEGACY_GREETING}), DEFAULT_GREETING)
        applier.apply_config["greeting"] = "自定义内容"
        self.assertEqual(applier._resolve_greeting({}), "自定义内容")
        self.assertEqual(applier._resolve_greeting({"_reviewed_greeting": "用户确认"}), "用户确认")
        applier.ai_assistant.generate_message.assert_not_called()

    def test_model_usage_is_counted_per_response(self):
        assistant = ApplyAIAssistant({"apply": {"ai": {"enabled": False}}})
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="您好"))],
            usage=SimpleNamespace(prompt_tokens=120, completion_tokens=12),
        )
        assistant.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response)))
        )
        assistant.generate_message({"title": "产品经理"})
        self.assertEqual(assistant.usage_totals(), {"model_calls": 1, "input_tokens": 120, "output_tokens": 12})

    def test_existing_boss_chat_stops_before_send(self):
        applier = JobApplier.__new__(JobApplier)
        applier.db = Mock()
        applier.db.is_applied.return_value = False
        applier.db.is_applied_by_company_title.return_value = False
        applier.db.has_successful_apply_record.return_value = False
        applier.db.has_contacted_apply_record.return_value = False
        applier._check_stopped = Mock(return_value=False)
        applier._below_score_threshold = Mock(return_value=False)
        applier._resolve_greeting = Mock(return_value="您好")
        applier._confirm_before_apply = Mock(return_value=True)
        applier._random_pause = Mock()
        applier._simulate_human_mouse_behavior = Mock()
        applier._hover_random_elements = Mock()
        applier._scroll_page_smoothly = Mock()
        applier._send_greeting = Mock()
        applier._report_progress = Mock()
        applier._set_skip_reason = Mock()
        applier.dry_run = False
        applier.require_configured_resume = False
        applier.wait_for_boss_button = Mock(return_value=("contacted", SimpleNamespace(text="继续沟通")))
        applier.browser_actions = SimpleNamespace(
            run_checked=Mock(), run=Mock(return_value={"ok": True})
        )
        applier.browser = SimpleNamespace(
            get_current_url=Mock(return_value="https://www.zhipin.com/job_detail/j1.html"),
            get_page_source=Mock(return_value=""),
        )
        status = applier._apply_job_boss({
            "job_id": "j1", "title": "产品经理", "company": "公司", "url": "https://www.zhipin.com/job_detail/j1.html"
        })
        self.assertEqual(status, "skipped")
        applier._send_greeting.assert_not_called()
        applier.db.update_status.assert_called_with("j1", "chatting")

    def test_metric_summary_counts_model_usage_and_manual_review(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / "jobs.db"))
            db.log_action("j1", "automation_metrics", "recorded", json.dumps({
                "status": "success", "model_calls": 1, "input_tokens": 100,
                "output_tokens": 10, "manual_review": False,
            }))
            db.log_action("j2", "automation_metrics", "recorded", json.dumps({
                "status": "failed", "model_calls": 0, "input_tokens": 0,
                "output_tokens": 0, "manual_review": True,
            }))
            self.assertEqual(db.get_automation_metrics()["tokens_per_success"], 110)
            self.assertEqual(db.get_automation_metrics()["manual_review_count"], 1)


if __name__ == "__main__":
    unittest.main()
