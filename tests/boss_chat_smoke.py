"""Offline Chrome smoke tests. No external navigation or real user profile."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

from src.browser import Browser
from src.database import Database
from src.job_applier import JobApplier

URL = "https://www.zhipin.com/job_detail/example.html"
HTML = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'">
<button class="start-chat-btn" hidden>立即沟通</button>
<button class="start-chat-btn" onclick="counts.open++;chat.hidden=false">立即沟通</button>
<section id="chat" hidden>
  <header class="chat-header"><a href="LINK">测试职位</a></header>
  <div class="message-item">请问您是否已发送简历？</div>
  <textarea id="chat-input"></textarea>
  <button class="send-btn" onclick="counts.greet++">发送</button>
  <button onclick="quick.hidden=false">常用</button>
  <ul id="quick" class="quick-reply" hidden><li onclick="counts.greet++">您好，想了解一下这个岗位</li></ul>
  <button class="send-resume-btn" onclick="counts.resume++;PICK">发送简历</button>
  <div role="dialog" hidden id="picker">
    <label>默认简历<input type="radio" name="file" checked onchange="counts.changed++"></label>
    <label>其他简历<input type="radio" name="file" onchange="counts.changed++"></label>
    <button onclick="counts.confirm++;receipt.hidden=false">确认发送</button>
  </div>
  <div class="message-item" id="receipt" hidden>简历已发送</div>
</section>
<script>window.counts={open:0,greet:0,resume:0,confirm:0,changed:0}</script>
"""


class BossChatSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser({"search": {"platform": "boss"},
                               "browser": {"headless": True, "implicit_wait_seconds": 0}})
        cls.browser.init_driver()
        cls.addClassCleanup(cls.browser.close)

    def fixture(self, *, html=HTML, link=URL, pick="picker.hidden=false", common=False, local_file=False):
        browser = self.browser
        page = html.replace("LINK", link).replace("PICK", pick)
        browser.open_url = Mock(side_effect=lambda _: browser.driver.get("data:text/html," + quote(page)))
        browser.get_current_url = lambda: URL
        folder = self.enterContext(tempfile.TemporaryDirectory())
        db = Database(str(Path(folder) / "jobs.db"))
        resume = Path(folder) / "offline.pdf"
        if local_file:
            resume.write_bytes(b"offline test")
        worker = JobApplier({"search": {"platform":"boss"}, "apply": {
            "resume_file": str(resume) if local_file else "",
            "greeting":"您好，\n想了解一下这个岗位。", "boss_use_common_greeting":common
        }}, browser, db)
        worker._random_pause = Mock()
        with patch("src.job_applier.time.sleep"):
            status = worker.apply_job(dict(job_id="example", url=URL, title="测试职位", company="示例"))
        browser.open_url.assert_called_once_with(URL)
        counts = browser.execute_script("return window.counts")
        self.assertEqual(counts.pop("changed"), 0)
        return status, tuple(counts[k] for k in ("open", "greet", "resume", "confirm"))

    def test_hidden_duplicate_and_preselected_attachment(self):
        self.assertEqual(self.fixture(), ("success", (1, 1, 1, 1)))

    def test_quick_reply_only_fires_once(self):
        self.assertEqual(self.fixture(common=True), ("success", (1, 1, 1, 1)))

    def test_missing_receipt_cannot_click_entry_twice(self):
        self.assertEqual(self.fixture(pick=""), ("unconfirmed", (1, 1, 1, 0)))

    def test_wrong_chat_draft_or_verification_stops_before_greeting(self):
        self.assertEqual(self.fixture(link=URL.replace('example', 'different')), ("unconfirmed", (1, 0, 0, 0)))
        for html in (HTML.replace('</textarea>', '既有草稿</textarea>'),
                     HTML.replace('测试职位', '安全验证')):
            self.assertEqual(self.fixture(html=html), ("unconfirmed", (1, 0, 0, 0)))

    def test_no_default_among_multiple_attachments(self):
        self.assertEqual(self.fixture(html=HTML.replace(' checked', '')), ("unconfirmed", (1, 1, 1, 0)))

    def test_upload_never_uses_a_photo_field_or_ambiguous_resume_input(self):
        photo = '<label>图片<input type="file" onchange="counts.changed++"></label>'
        resume = '<label>上传简历<input type="file" onchange="counts.resume++;receipt.hidden=false"></label>'
        for count, expected in [(0, "unconfirmed"), (1, "success"), (2, "unconfirmed")]:
            with self.subTest(resume_fields=count):
                html = HTML.replace('</section>', photo + resume * count + '</section>')
                self.assertEqual(self.fixture(html=html, local_file=True),
                                 (expected, (1, 1, int(count == 1), 0)))


if __name__ == "__main__":
    unittest.main()
