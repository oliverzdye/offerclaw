"""Run approved delivery against temporary SQLite files and a fake task tab."""
import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from backend import api, auth


def row(key, score=90, **fields):
    return dict(job_url=f"https://www.zhipin.com/job_detail/{key}.html",
                job_title="AI产品经理", company=f"公司{key}", location="北京",
                message="已审核的招呼语", score=score, **fields)


class BossDirectEntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(api, "external_slot", False))
        self.space = api.Workspace("delivery-test")
        self.state = self.space.state
        self.addCleanup(api._current.reset, api._current.set(self.space))
        api.init_db()
        cfg = api.load_config()
        cfg["apply"].update(min_score=55, dry_run=False)
        cfg["apply"]["ai"]["enabled"] = False
        api.save_config(cfg)

        self.address = "about:blank"
        self.window = Mock()
        self.window.get_current_url.side_effect = lambda: self.address
        self.window.open_url.side_effect = self.navigate
        self.window.boss_entry_settling.return_value = False
        self.window.boss_page_blank.return_value = False
        self.window.execute_script.side_effect = (
            lambda script: True if "nav-figure" in script else {"text": "职位详情"})
        self.factory = self.enterContext(patch.object(api, "Browser", return_value=self.window))
        self.interval = self.enterContext(patch.object(api, "wait_for_next_platform_apply", return_value=True))

    def navigate(self, url):
        self.address = url

    async def select(self, *ids):
        await api.decide_review_jobs(api.ReviewDecisionPayload(record_ids=list(ids), decision="approved"))
        await asyncio.wait_for(self.state["current_task"], 4)

    def statuses(self):
        with closing(api.get_db()) as db:
            return [r[0] for r in db.execute("SELECT status FROM apply_records ORDER BY id")]

    async def test_first_eligible_job_is_the_only_login_entry(self):
        jobs = [row("low", 5), row("prior", 99), row("invalid", 98), row("first~"), row("second", 80), row("other")]
        jobs[2]["job_url"] = "https://www.zhipin.com/beijing/?seoRefer=index"
        self.assertEqual(api.save_apply_records(jobs, "review"), 6)
        db = api.Database(str(self.space.jobs))
        db.save_job({"job_id": "prior", "title": "AI产品经理", "company": "公司prior"})
        db.update_status("prior", "chatting")

        with patch.object(api.JobApplier, "apply_job", return_value="success") as submit:
            await self.select(1, 2, 3, 4, 5)
        self.window.init_driver.assert_called_once()
        self.window.open_url.assert_called_once_with(jobs[3]["job_url"])
        self.assertEqual([c.args[0]["job_id"] for c in submit.call_args_list], ["first~", "second"])
        self.interval.assert_awaited_once()
        self.assertEqual(self.statuses(), ["skipped", "skipped", "failed", "success", "success", "pending"])
        self.assertEqual(api.build_runtime_stats()["last_delivery_counts"],
                         dict(success=2, dry_run=0, failed=1, skipped=2, unconfirmed=0))
        self.assertEqual(self.state["task_phase"], "review_pending")

    async def test_only_confirmed_greetings_count_as_success_and_uncertain_rows_never_replay(self):
        jobs = [row("sent", 95), row("unknown", 85), row("pending", 75)]
        jobs[0]["message"] = jobs[2]["message"] = api.boss.LEGACY_GREETING
        api.save_apply_records(jobs, "review")
        pending = (await api.get_pending_review_jobs())["records"]
        self.assertEqual([r["message"] for r in pending],
                         [api.boss.DEFAULT_GREETING, jobs[1]["message"], api.boss.DEFAULT_GREETING])
        actual = {"sent": "来自 BS 的第一条常用语", "unknown": "尝试发送的招呼语"}

        def deliver(job):
            job["_delivery_greeting"] = actual[job["job_id"]]
            return "success" if job["job_id"] == "sent" else "unconfirmed"

        with patch.object(api.JobApplier, "apply_job", side_effect=deliver) as submit:
            await self.select(1, 2)
            first, second = [call.args[0] for call in submit.call_args_list]
            self.assertEqual(first["_reviewed_greeting"], api.boss.DEFAULT_GREETING)
            self.assertEqual(first["_ai_message"], api.boss.DEFAULT_GREETING)
            self.assertEqual(second["_reviewed_greeting"], jobs[1]["message"])
            self.assertEqual(self.statuses(), ["success", "unconfirmed", "pending"])
            self.assertEqual((await api.get_record_detail(1))["message"], actual["sent"])
            self.assertEqual((await api.get_record_detail(2))["message"], actual["unknown"])
            self.assertEqual((await api.get_record_detail(3))["message"], api.boss.DEFAULT_GREETING)
            self.assertEqual(api.get_records_by_session_and_status("review", "pending")[0]["message"],
                             api.boss.LEGACY_GREETING)
            stats = api.build_runtime_stats()
            self.assertEqual(stats["success_count"], 1)
            self.assertEqual(stats["last_delivery_counts"],
                             dict(success=1, dry_run=0, failed=0, skipped=0, unconfirmed=1))
            logs = [event["message"] for event in self.state["logs"]]
            self.assertTrue(any("公司sent" in log and "招呼语已发出" in log for log in logs))
            self.assertTrue(any("公司unknown" in log and "核实招呼语" in log for log in logs))
            self.assertNotIn("简历", str(logs))
            self.assertNotIn(jobs[0]["message"], str(logs))
            self.assertNotIn(actual["sent"], str(logs))
            self.assertNotIn(actual["unknown"], str(logs))
            self.assertEqual(api.save_apply_records(jobs, "another_search"), 0)
            with self.assertRaises(api.HTTPException):
                await api.retry_records(api.RetryRecordsPayload(record_ids=[2], platform="boss"))
            await api.confirm_delivery(2)
            self.assertEqual(api.build_runtime_stats()["success_count"], 2)
            self.assertEqual(self.statuses(), ["success", "success", "pending"])
            self.assertEqual((await api.get_record_detail(2))["message"], actual["unknown"])
            self.assertEqual(submit.call_count, 2)

    def test_legacy_template_is_replaced_only_for_unsent_bs_records(self):
        old = api.boss.LEGACY_GREETING
        for status in ("pending", "approved", "failed", "unconfirmed", "success", "skipped", "rejected"):
            record = dict(row("first"), message=old, status=status,
                          _delivery_greeting="internal", _reviewed_greeting="internal", _ai_message="internal")
            detail = api.public_record(record)
            expected = api.boss.DEFAULT_GREETING if status in {"pending", "approved", "failed"} else old
            self.assertEqual(detail["message"], expected)
            self.assertNotIn("internal", str(detail))
            self.assertEqual(api.public_record(dict(record, message=old + "谢谢。"))["message"], old + "谢谢。")
            self.assertEqual(api.public_record(dict(record, job_url="https://www.liepin.com/job/1.shtml"))["message"], old)

    async def test_selected_common_phrase_is_local_and_matches_review_and_delivery(self):
        selected = "您好，想和您聊聊这个岗位。"
        (self.space.root / "boss_greeting.txt").write_text(selected, encoding="utf-8")
        config = await api.get_config()
        self.assertEqual(config["apply"]["boss_saved_greeting"], selected)
        self.assertNotIn("boss_saved_greeting", api.preferences(config)["apply"])
        old = dict(row("first"), message=api.boss.LEGACY_GREETING, status="pending")
        api.save_apply_records([old], "review")
        self.assertEqual((await api.get_record_detail(1))["message"], selected)
        self.assertEqual(api.public_record(dict(old, message="已自定义"))["message"], "已自定义")
        for status in ("unconfirmed", "success"):
            self.assertEqual(api.public_record(dict(old, status=status))["message"], old["message"])
        lp = dict(old, job_url="https://www.liepin.com/job/1.shtml")
        self.assertEqual(api.public_record(lp)["message"], old["message"])
        token = api._current.set(api.Workspace("another-user"))
        try:
            self.assertEqual(api.public_record(old)["message"], api.boss.DEFAULT_GREETING)
            self.assertNotIn("boss_saved_greeting", (await api.get_config())["apply"])
        finally:
            api._current.reset(token)
        with patch.object(api.JobApplier, "apply_job", return_value="success") as submit:
            await self.select(1)
            self.assertEqual(submit.call_args.args[0]["_reviewed_greeting"], selected)

    async def test_no_repeat_navigation_in_batch_or_parked_tab(self):
        jobs = [row("first~", 95), row("malformed", 94), row("next", 92), row("parked", 90)]
        jobs[1]["job_url"] = "https://other.zhipin.com/job_detail/malformed.html"
        api.save_apply_records(jobs, "review")
        button = Mock()
        with patch.object(api.boss, "read_chat_button", return_value=("contacted", button)):
            await self.select(1, 2, 3)
            self.assertEqual(self.statuses(), ["skipped", "failed", "skipped", "pending"])
            self.assertEqual(self.window.open_url.call_args_list,
                             [call(jobs[0]["job_url"]), call(jobs[2]["job_url"])])
            self.interval.assert_awaited_once()
            self.assertIs(self.state["boss_check"], self.window)
            await self.select(4)
        self.window.init_driver.assert_called_once()
        self.assertEqual(self.window.open_url.call_args_list,
                         [call(jobs[i]["job_url"]) for i in (0, 2, 3)])
        self.interval.assert_awaited_once()
        button.click.assert_not_called()
        self.assertEqual(self.statuses(), ["skipped", "failed", "skipped", "skipped"])

    async def test_recheck_limit_after_login_before_claim(self):
        api.save_apply_records([row("first"), row("second")], "review")
        with patch.object(api, "get_platform_apply_gate", side_effect=[(True, ""), (False, "达到上限")]), \
             patch.object(api.JobApplier, "apply_job") as submit:
            await self.select(1, 2)
        self.window.open_url.assert_called_once_with(row("first")["job_url"])
        submit.assert_not_called()
        self.interval.assert_not_called()
        self.assertEqual(self.statuses(), ["approved", "approved"])

    async def test_parked_challenge_cannot_be_replaced_by_an_approval(self):
        self.address = "https://www.zhipin.com/web/common/403.html"
        self.state["boss_check"] = self.window
        api.save_apply_records([row("first"), row("second")], "review")
        with patch.object(api.JobApplier, "apply_job") as submit:
            await self.select(1, 2)
        submit.assert_not_called()
        self.factory.assert_not_called()
        self.window.open_url.assert_not_called()
        self.assertEqual(self.statuses(), ["approved", "approved"])
        self.assertTrue(self.state["interrupted_task_resumable"])
        self.assertIs(self.state["boss_check"], self.window)

    async def test_direct_entry_blocked_before_contact_preserves_approval(self):
        api.save_apply_records([row("first")], "review")
        self.window.execute_script.return_value = {"text": "您暂时无法继续访问"}
        self.window.execute_script.side_effect = None
        with patch.object(api.JobApplier, "apply_job") as submit:
            await self.select(1)
        self.window.open_url.assert_called_once_with(row("first")["job_url"])
        submit.assert_not_called()
        self.assertEqual(self.statuses(), ["approved"])
        self.assertEqual(self.state["task_phase"], "interrupted")
        self.assertTrue(self.state["interrupted_task_resumable"])
        self.assertIsNone(api.build_runtime_stats()["last_delivery_counts"])

    async def test_invalid_entry_or_simulation_never_opens_chrome(self):
        invalid = row("invalid")
        invalid["job_url"] = "https://other.zhipin.com/job_detail/invalid.html"
        api.save_apply_records([invalid, row("ok"), row("another")], "review")
        await self.select(1)
        self.assertEqual(self.statuses(), ["failed", "pending", "pending"])
        self.assertEqual(api.build_runtime_stats()["last_delivery_counts"]["failed"], 1)
        cfg = api.load_config()
        cfg["apply"]["dry_run"] = True
        api.save_config(cfg)
        await self.select(2, 3)
        self.assertEqual(self.statuses(), ["failed", "dry_run", "dry_run"])
        self.assertEqual(api.build_runtime_stats()["last_delivery_counts"],
                         dict(success=0, dry_run=2, failed=0, skipped=0, unconfirmed=0))
        self.window.init_driver.assert_not_called()
        self.window.open_url.assert_not_called()
        self.interval.assert_not_called()

    def test_safe_record_hints_do_not_expose_browser_messages(self):
        for status, reason, expected in [
            ("failed", api.boss.NO_BUTTON, "未找到可用的沟通按钮"),
            ("failed", api.boss.AMBIGUOUS_BUTTON, "哪个沟通按钮"),
            ("failed", api.boss.WRONG_JOB, "核对 BS 职位链接"),
            ("skipped", "已与招聘方沟通（页面显示继续沟通），避免重复打招呼", "未重复发送"),
            ("skipped", "当前职位不可沟通", "查看招聘状态"),
            ("unconfirmed", api.boss.NO_BUTTON, "核实招呼语是否已发出"),
            ("failed", api.boss.MISSING_RESUME, "只发送招呼语"),
        ]:
            detail = api.public_record(row("first", status=status, error_message=reason))
            self.assertIn(expected, detail["failure_hint"])
            self.assertNotIn("error_message", detail)
        for status in ("failed", "skipped"):
            detail = api.public_record(row("first", status=status, error_message="private"))
            self.assertNotIn("private", str(detail))
            self.assertNotIn("failure_hint", detail)

    async def test_public_milestones_hide_page_content(self):
        self.state.update(task_running=True, current_platform="boss")
        callback = api.make_progress_callback(asyncio.get_running_loop())
        for marker in ("准备查找沟通按钮", "已找到沟通按钮，准备点击", "正在核对会话职位",
                       "准备发送招呼语", "正在核对招呼语发送结果", "准备发送简历"):
            await asyncio.to_thread(callback, f"BOSS投递进度: {marker} private")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(len(self.state["logs"]), 5)
        self.assertIn("正在核对招呼语是否已发出", str(self.state["logs"]))
        self.assertNotIn("简历", str(self.state["logs"]))
        self.assertNotIn("private", str(self.state["logs"]))
        self.state["current_platform"] = "liepin"
        callback = api.make_progress_callback(asyncio.get_running_loop())
        await asyncio.to_thread(callback, "猎聘投递进度: 准备发送简历")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(self.state["logs"][-1]["message"], "正在发送简历")
