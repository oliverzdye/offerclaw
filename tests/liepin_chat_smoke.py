"""Offline Chrome test. Run with PYTHONPATH=. python tests/liepin_chat_smoke.py."""
import unittest
from unittest.mock import Mock
from urllib.parse import quote

from src.browser import Browser
from src.job_applier import JobApplier
from src.liepin import delivery_config


URL = "https://www.liepin.com/a/123.shtml"
HTML = """<!doctype html><meta charset="utf-8">
<div class="header-quick-menu-login"><span class="header-quick-menu-username">Test</span></div>
<div class="job-apply-operate">
 <a data-selector="chat-chat" onclick="counts.open++;chat.hidden=false">ENTRY</a>
</div>
<div id="chat" role="dialog" class="im-ui-basic-chat-modal" hidden>
 <div class="im-ui-chat-container">
  <span>TITLE</span>
  <div class="im-ui-message-list-wrapper">
    <div class="im-ui-system-tip">您可以修改打招呼语</div>
    <div class="im-ui-message-item-send">HISTORY</div>
    <div class="im-ui-system-tip" hidden id="receipt">简历已发送</div>
  </div>
  <div class="im-ui-chat-input">
   <span class="im-ui-action-button action-item action-resume"
         onclick="counts.resume++;picker.hidden=false"><span>发简历</span></span>
   <textarea class="im-ui-textarea"></textarea>
   <button class="im-ui-basic-send-btn" onclick="counts.greeting++">发送</button>
  </div>
 </div>
 <div class="im-ui-contact-list-wrapper">其他人的简历已发送</div>
</div>
<div role="dialog" class="ant-im-modal" id="picker" hidden>
  选择附件简历<input type="radio" name="resume">
  <button onclick="counts.confirm++;setTimeout(()=>receipt.hidden=false,450)">确认发送</button>
</div>
<script>window.counts={open:0,greeting:0,resume:0,confirm:0}</script>"""


class LiepinChatSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser(delivery_config({"search": {"platform": "liepin"},
                                               "apply": {"greeting": "demo"}}, visible=False))
        cls.browser.init_driver()
        cls.addClassCleanup(cls.browser.close)

    def run_fixture(self, entry="继续聊", title="测试职位", history="自动问候", retry=True, receipt=None):
        page = HTML.replace("ENTRY", entry).replace("TITLE", title).replace("HISTORY", history)
        if receipt is not None:
            page = page.replace('<div class="im-ui-system-tip" hidden id="receipt">简历已发送</div>', receipt)
        browser = self.browser
        browser.open_url = Mock(side_effect=lambda _: browser.driver.get("data:text/html," + quote(page)))
        browser.get_current_url = lambda: URL if browser.driver.current_url.startswith("data:") else ""
        db = Mock()
        for check in ("is_applied", "is_applied_by_company_title", "has_successful_apply_record",
                      "has_contacted_apply_record"):
            getattr(db, check).return_value = False
        applier = JobApplier(browser.config, browser, db)
        applier._liepin_pause = Mock()
        applier._liepin_micro_pause = Mock()
        self.assertTrue(applier.prepare_liepin_job(URL))
        result = applier.apply_job({"url": URL, "job_id": "123", "title": "测试职位",
                                    "score": 85, "_retry_liepin_chat": retry})
        browser.open_url.assert_called_once_with(URL)
        return result, browser.execute_script("return counts")

    def test_first_contact_and_explicit_recovery(self):
        for entry, retry in [("聊一聊", False), ("继续聊", True)]:
            with self.subTest(entry=entry):
                self.assertEqual(self.run_fixture(entry=entry, retry=retry),
                                 ("success", dict(open=1, greeting=0, resume=1, confirm=1)))

    def test_toast_outside_the_chat_after_submit(self):
        toast = '<div class="ant-im-message" hidden id="receipt">简历发送成功</div>'
        # Render the portal outside of the chat tree on confirmation.
        with unittest.mock.patch(__name__ + ".HTML", HTML.replace(
                "setTimeout(()=>receipt.hidden=false,450)",
                "document.body.append(receipt);setTimeout(()=>receipt.hidden=false,450)")):
            self.assertEqual(self.run_fixture(receipt=toast),
                             ("success", dict(open=1, greeting=0, resume=1, confirm=1)))

    def test_outgoing_resume_card_and_unconfirmed_receipts(self):
        bubble = '<div hidden id="receipt" class="im-ui-message-item-send" data-status="sent"><div class="im-ui-resume-card">附件简历</div></div>'
        once = dict(open=1, greeting=0, resume=1, confirm=1)
        self.assertEqual(self.run_fixture(receipt=bubble), ("success", once))
        read = bubble.replace('data-status="sent"', '').replace('附件简历', '在线简历 · 对方已读')
        self.assertEqual(self.run_fixture(receipt=read), ("success", once))
        for ambiguous in (bubble.replace('sent', 'pending'), bubble.replace('item-send', 'item-receive'),
                          bubble.replace('附件简历', '简历发送失败'), bubble.replace('resume-card', 'document')):
            with self.subTest(receipt=ambiguous):
                self.assertEqual(self.run_fixture(receipt=ambiguous), ("unconfirmed", once))
        self.assertEqual(self.run_fixture(history='<div class="im-ui-resume-card">已读</div>'),
                         ("skipped", dict(open=1, greeting=0, resume=0, confirm=0)))

    def test_unrelated_chat_and_previous_resume_are_never_sent_to(self):
        self.assertEqual(self.run_fixture(title="其他职位"),
                         ("failed", dict(open=1, greeting=0, resume=0, confirm=0)))
        self.assertEqual(self.run_fixture(history="已发送简历"),
                         ("skipped", dict(open=1, greeting=0, resume=0, confirm=0)))
        self.assertEqual(self.run_fixture(retry=False),
                         ("skipped", dict(open=0, greeting=0, resume=0, confirm=0)))


if __name__ == "__main__":
    unittest.main()
