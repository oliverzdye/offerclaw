"""Offline Chrome smoke tests. No external navigation or real user profile."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

from src.browser import Browser
from src.boss_local_state import DEFAULT_GREETING, HOME_URL, LEGACY_GREETING, LOGIN_URL
from src.database import Database
from src.job_applier import JobApplier

URL = "https://www.zhipin.com/job_detail/example.html"
GREETING = "您好，想了解一下这个岗位。"
OPEN = '<button class="start-chat-btn" onclick="counts.open++;chat.hidden=false">立即沟通</button>'
SEND = '<button class="send-btn" onclick="sendGreeting()">发送</button>'
HEAD = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'">
"""
# The message list starts empty. Both clearing the composer and rendering
# a new outbound bubble are simulated independently from the send click.
SCRIPT = """
<script>
window.counts = {open:0,greet:0,resume:0,confirm:0,changed:0};
window.sentText = '';
function bubble(text, classes='item-myself') {
  const message = document.createElement('li');
  message.className = 'message-item ' + classes;
  const content = document.createElement('span');
  content.className = 'text';
  content.textContent = text;
  message.append(content);
  document.querySelector('.message-list').append(message);
}
function sendGreeting() {
  counts.greet++;
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const text = editor.value ?? editor.innerText;
  window.sentText = text;
  if (editor.isContentEditable) editor.textContent = '';
  else editor.value = '';
  bubble(text);
}
</script>
"""
HTML = HEAD + '<button class="start-chat-btn" hidden>立即沟通</button>' + OPEN + """
<section id="chat" hidden>
  <header class="chat-header"><a href="LINK">测试职位</a></header>
  <ul class="message-list"></ul>
  <textarea id="chat-input"></textarea>
  """ + SEND + """
  <button onclick="counts.changed++;quick.hidden=false">常用</button>
  <ul id="quick" class="quick-reply" hidden><li onclick="counts.changed++">其他常用语</li></ul>
  <button class="send-resume-btn" onclick="counts.resume++;picker.hidden=false">发送简历</button>
  <div role="dialog" hidden id="picker">
    <label>默认简历<input type="radio" name="file" checked onchange="counts.changed++"></label>
    <button onclick="counts.confirm++">确认发送</button>
  </div>
</section>
""" + SCRIPT

# The detail popup has neither a job link nor a title in its header. Its
# recipient must match the original job and recruiter behind the dialog.
POPUP = HEAD + """
<div class="job-primary detail-box">
  <h1>测试职位</h1>
  <div class="job-op"><div class="btn btn-startchat-wrap">
    <a class="btn btn-startchat" onclick="counts.open++;this.innerText='继续沟通';popup.hidden=false">立即沟通</a>
  </div></div>
</div>
<div class="job-boss-info"><span class="name">李经理</span><p>示例·招聘负责人</p></div>
<button onclick="counts.resume++">新增附件简历</button>
<div id="popup" class="dialog-wrap" role="dialog" hidden>
  <div class="dialog-header"><span class="name">李经理</span><p>示例·招聘负责人</p></div>
  <div class="dialog-body">
    <ul class="message-list"></ul>
    <div class="composer">
      <textarea placeholder="请简短描述您的问题" oninput="submitGreeting.disabled=!this.value.trim()"></textarea>
      <button id="submitGreeting" disabled onclick="sendGreeting()">发送</button>
    </div>
    <aside><strong>订阅回复消息</strong><p>在微信上实时收到他的回复</p></aside>
  </div>
</div>
""" + SCRIPT


BS_DETAIL_POPUP = POPUP[:POPUP.index('<div id="popup"')] + """
<div id="popup" class="dialog-wrap startchat-dialog" hidden>
  <div class="dialog-container">
    <div class="dialog-title"><div class="startchat-title">
      <span class="name">李经理</span><p>示例·猎头顾问</p>
    </div></div>
    <div class="dialog-con"><div class="startchat-content">
      <div class="left">
        <div class="message"><ul class="message-list"></ul></div>
        <div class="edit-area">
          <textarea class="input-area" placeholder="请简短描述您的问题"
              oninput="submitGreeting.classList.toggle('disabled',!this.value.trim())"></textarea>
          <div id="submitGreeting" class="send-message disabled" onclick="sendPopupGreeting()">发送</div>
        </div>
      </div>
      <div class="wechat-qrcode">订阅回复消息</div>
    </div></div>
  </div>
</div>
""" + SCRIPT + """
<script>
function sendPopupGreeting() {
  counts.greet++;
  const box = document.querySelector('textarea.input-area');
  window.sentText = box.value;
  box.value = '';
  const li = document.createElement('li');
  li.className = 'message-item';
  li.innerHTML = '<span class="status success">已发送</span><p class="text"></p>';
  li.querySelector('p').textContent = window.sentText;
  document.querySelector('.message-list').append(li);
}
</script>
"""

COMMON_PHRASE = "您好，这是第一条常用语。"
CHAT_URL = "https://www.zhipin.com/web/geek/chat"
# The full conversation page replaces the detail page. Only its own dictionary
# belongs to this recipient. Selecting a phrase sends it directly in this case.
CONVERSATION = HEAD + """
<main id="job">
  <div class="job-primary detail-box">
    <h1>测试职位</h1><div class="job-op">
      <a class="btn btn-startchat" onclick="counts.open++;job.remove();conversation.hidden=false">立即沟通</a>
    </div>
  </div>
  <div class="job-boss-info"><span class="name">李经理</span><p>示例·招聘负责人</p></div>
</main>
<section class="chat-conversation" id="conversation" hidden>
  <div class="top-info-content">
    <div class="base-info"><span class="name-text">李经理</span><span>示例</span></div>
    <div class="position-name">测试职位</div>
  </div>
  <div class="chat-record">
    <ul class="im-list message-list"><li class="message-item item-friend"><span class="text">您好</span></li></ul>
  </div>
  <div class="message-controls">
    <div class="chat-editor">
      <div class="chat-controls">
        <div class="toolbar-btn-content">
          <button class="btn-dict" title="常用语" onclick="window.openedDict++;phrases.hidden=false">常用语</button>
          <div class="sentence-panel" id="phrases" hidden>
            <ul>
              <li onclick="usePhrase(this)">""" + COMMON_PHRASE + """</li>
              <li onclick="counts.changed++">另一条常用语</li>
            </ul>
          </div>
        </div>
      </div>
      <div class="editor-container">
        <div id="chat-input" class="chat-input" contenteditable="true"></div>
        <div class="chat-op"><button class="btn-send" onclick="counts.changed++">发送</button></div>
      </div>
    </div>
  </div>
</section>
<aside>
  <button class="btn-dict" title="常用语" onclick="counts.changed++">常用语</button>
  <div class="dict-panel"><ul class="dict-list"><li onclick="counts.changed++">旁边的常用语</li></ul></div>
</aside>
<script>
window.openedDict = 0;
function usePhrase(el) {
  counts.greet++;
  window.sentText = el.innerText;
  phrases.hidden = true;
  bubble(window.sentText);
}
</script>
""" + SCRIPT


class BossTaskTabSmoke(unittest.TestCase):
    def setUp(self):
        self.browser = Browser({"search": {"platform": "boss"}, "browser": {
            "headless": True, "implicit_wait_seconds": 0, "keep_task_tab": True,
        }})
        self.addCleanup(self.browser.close)
        self.browser.init_driver()
        self.browser.random_delay = Mock()

    def test_login_and_search_retain_the_same_tab_and_session(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        login = folder / "login.html"
        search = folder / "search.html"
        login.write_text("""<!doctype html><meta charset="utf-8">
            <form class="login-form"><button type="button" id="login">登录</button></form>
            <script>document.getElementById('login').onclick = () => {
              sessionStorage.setItem('signed-in', 'yes');
              document.body.innerHTML = '<span class="nav-figure">个人中心</span>';
            }</script>""", encoding="utf-8")
        search.write_text("""<!doctype html><meta charset="utf-8">
            <body><script>document.body.innerText =
              sessionStorage.getItem('signed-in') === 'yes' ? '职位列表' : '请重新登录';
            </script></body>""", encoding="utf-8")
        browser, driver = self.browser, self.browser.driver
        session, original = driver.session_id, driver.current_window_handle
        worker = JobApplier.__new__(JobApplier)
        worker.platform, worker.browser = "boss", browser
        local_pages = {login.as_uri(), search.as_uri()}
        with patch.object(Browser, "is_boss_url", side_effect=local_pages.__contains__):
            browser.open_url(login.as_uri())
            self.assertFalse(worker.boss_logged_in())
            driver.find_element("id", "login").click()
            self.assertTrue(worker.boss_logged_in())
            browser.init_driver()
            worker.open_boss_session()
            self.assertEqual(driver.current_url, login.as_uri())
            browser.open_url(search.as_uri())
        self.assertEqual(browser.driver.session_id, session)
        self.assertEqual(driver.window_handles, [original])
        self.assertEqual(driver.current_window_handle, original)
        self.assertEqual(driver.find_element("tag name", "body").text, "职位列表")

    def test_closing_task_tab_does_not_rebuild_or_adopt_another(self):
        browser, driver = self.browser, self.browser.driver
        task = driver.current_window_handle
        driver.switch_to.new_window("tab")
        other = driver.current_window_handle
        driver.get("data:text/html,<title>untouched</title>")
        driver.switch_to.window(task)
        driver.close()
        driver.switch_to.window(other)
        with patch.object(browser, "init_driver") as create:
            self.assertFalse(browser.task_window_open())
            self.assertFalse(browser.is_session_alive())
            self.assertFalse(browser.ensure_session())
            self.assertFalse(browser.adopt_latest_window())
            with self.assertRaises(RuntimeError):
                browser.open_url("data:text/html,<title>replacement</title>")
            create.assert_not_called()
        self.assertEqual(driver.window_handles, [other])
        self.assertEqual(driver.title, "untouched")


class BossChatSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser({"search": {"platform": "boss"}, "browser": {
            "headless": True, "implicit_wait_seconds": 0, "keep_task_tab": True,
        }})
        cls.browser.init_driver()
        cls.addClassCleanup(cls.browser.close)

    def fixture(self, *, html=HTML, link=URL, common=False, local_file=None, reviewed="", replay=False,
                expected_message=None, selected=None, inbox=None):
        browser = self.browser
        # Each case starts on its own signed-in list, independent of whether
        # another case left a sign-in dialog or a challenge in this driver.
        browser.driver.get("data:text/html," + quote('<span class="nav-figure">个人中心</span>'))
        page = html.replace("LINK", link) + '<span class="nav-figure">个人中心</span>'
        def open_local(url):
            if url == URL:
                browser.driver.get("data:text/html," + quote(page))
            else:
                self.assertEqual(url, CHAT_URL)
                self.assertIsNotNone(inbox)
                self.assertEqual(browser.execute_script("return counts.open"), 1)
                browser.driver.get("data:text/html," + quote(inbox))

        browser.open_url = Mock(side_effect=open_local)

        def current_url():
            if not browser.open_url.called:
                return HOME_URL
            if browser.open_url.call_args.args[0] == CHAT_URL:
                return CHAT_URL
            if 'id="conversation"' in html and browser.execute_script("return !conversation.hidden"):
                return CHAT_URL
            return URL

        browser.get_current_url = current_url
        folder = self.enterContext(tempfile.TemporaryDirectory())
        db = Database(str(Path(folder) / "jobs.db"))
        resume = Path(folder) / "offline.pdf"
        if local_file:
            resume.write_bytes(b"offline test")
        if selected:
            (Path(folder) / "boss_greeting.txt").write_text(selected, encoding="utf-8")
        worker = JobApplier({"_storage_dir": folder, "search": {"platform":"boss"}, "apply": {
            "resume_file": str(resume) if local_file is not None else "",
            "boss_select_resume_before_greeting": local_file is not None,
            "greeting": "" if common else GREETING, "boss_use_common_greeting": common
        }}, browser, db)
        worker._random_pause = Mock()
        # Keep real asynchronous DOM changes but bound negative cases to one
        # second, without spinning the driver when a control is absent.
        wait, sleep = worker._wait_boss_state, time.sleep
        worker._wait_boss_state = lambda read, timeout: wait(read, min(timeout, 1))
        with patch("src.job_applier.time.sleep", side_effect=lambda seconds: sleep(min(seconds, .025))):
            job = dict(job_id="example", url=URL, title="测试职位", company="示例", _ai_message=reviewed)
            status = worker.apply_job(job)
            if replay:
                self.assertEqual(worker.apply_job(job), "skipped")
        self.assertEqual([call.args[0] for call in browser.open_url.call_args_list],
                         [URL, CHAT_URL] if inbox else [URL])
        counts = browser.execute_script("return window.counts")
        for kind in ("resume", "confirm", "changed"):
            self.assertEqual(counts[kind], 0, kind)
        if counts["greet"]:
            expected = expected_message or reviewed or (COMMON_PHRASE if common else GREETING)
            self.assertEqual(browser.execute_script("return window.sentText"), expected)
        return status, counts["open"], counts["greet"]

    def test_desktop_detail_uses_only_the_link_inside_the_action_wrapper(self):
        real = """
        <div class="job-primary detail-box"><div class="info-primary">
          <div class="job-op"><div class="btn-container">
            <div class="btn btn-startchat-wrap" onclick="if(event.target===this)counts.changed++">
              <a class="btn btn-startchat" ka="go_chat_done_123"
                 onclick="counts.open++;chat.hidden=false">立即沟通</a>
            </div>
          </div></div>
        </div></div>
        <aside><a class="btn btn-startchat" onclick="counts.changed++">立即沟通</a></aside>
        <div class="sticky"><button class="start-chat-btn" onclick="counts.changed++">立即沟通</button></div>
        """
        self.assertEqual(self.fixture(html=HTML.replace(OPEN, real)), ("success", 1, 1))
        self.assertEqual(self.fixture(html=HTML.replace(OPEN, real.replace("立即沟通", "继续沟通", 1))),
                         ("skipped", 0, 0))

    def test_detail_readiness_and_pre_click_guard_consider_only_this_job(self):
        from src import boss_local_state as boss
        browser = self.browser
        browser.get_current_url = lambda: URL + "?source=list"
        worker = JobApplier({"search": {"platform": "boss"}}, browser, Mock())
        body = ('<meta charset="utf-8"><span class="nav-figure">个人中心</span>'
                '<div class="job-primary detail-box"><div class="job-op">MAIN</div></div>'
                '<aside><button class="start-chat-btn">立即沟通</button></aside>')
        link = '<a class="btn btn-startchat">立即沟通</a>'

        def load(inner):
            browser.driver.get("data:text/html," + quote(body.replace("MAIN", inner)))
            return worker.inspect_boss_page()["chat_button_found"]

        for inner, state in [
            ("", "missing"), (link + link, "ambiguous"),
            ('<a class="btn btn-startchat disabled">立即沟通</a>', "unavailable"),
            ('<button aria-disabled="true" class="start-chat-btn">立即沟通</button>', "unavailable"),
            ('<span>职位已下线</span>' + link, "unavailable"),
            ('<div class="btn-startchat-wrap">立即沟通</div>', "missing"),
            ('<a class="btn btn-startchat">立即沟通其他职位</a>', "unavailable"),
        ]:
            with self.subTest(state=state, body=inner):
                self.assertFalse(load(inner))
                self.assertEqual(boss.read_chat_button(browser)[0], state)
                if state in {"ambiguous", "missing"}:
                    self.assertEqual(worker.wait_for_boss_button("example", timeout=0)[0], state)
        self.assertTrue(load('<button class="start-chat-btn" hidden>立即沟通</button>' + link))
        state, action = worker.wait_for_boss_button("example")
        self.assertEqual(state, "new")
        self.assertTrue(worker.boss_button_still_ready("example", action))
        browser.execute_script("arguments[0].outerHTML=arguments[0].outerHTML;", action)
        self.assertFalse(worker.boss_button_still_ready("example", action))
        self.assertEqual(worker.wait_for_boss_button("different")[0], "wrong_job")
        self.assertTrue(load('<button>立即沟通</button>'))
        self.assertFalse(load('<a class="btn btn-startchat" style="opacity:0">立即沟通</a>'))

    def test_cli_review_prefetch_uses_the_detail_link_and_cannot_read_another_job(self):
        browser = self.browser
        html = ('<meta charset="utf-8"><span class="nav-figure">个人中心</span>'
                '<aside><div class="job-sec-text">推荐职位</div></aside>'
                '<div class="job-detail"><div class="job-sec-text">岗位描述</div></div>')
        browser.driver.get("data:text/html," + quote(html))
        browser.open_url = Mock()
        browser.get_current_url = lambda: URL if browser.open_url.called else HOME_URL
        worker = JobApplier({"search": {"platform": "boss"}}, browser, Mock())
        worker._random_pause = Mock(side_effect=AssertionError("unnecessary pause"))
        self.assertEqual(worker.get_job_detail("example"), "岗位描述")
        self.assertEqual(worker.get_job_detail("example"), "岗位描述")
        self.assertEqual(worker.get_job_detail("../other"), "")
        browser.open_url.assert_called_once_with(URL)
        self.assertEqual(worker.get_job_detail("different"), "")
        self.assertEqual(browser.open_url.call_count, 2)

    def test_matching_detail_is_not_reloaded_or_paused(self):
        browser = self.browser
        browser.get_current_url = lambda: URL + "?source=list"
        browser.open_url = Mock(side_effect=AssertionError("must reuse this page"))
        browser.driver.get("data:text/html," + quote(
            '<meta charset="utf-8"><span class="nav-figure">个人中心</span>'
            '<div class="job-primary detail-box"><div class="job-op">'
            '<button class="btn-startchat" hidden>继续沟通</button></div></div>'
            '<script>setTimeout(()=>document.querySelector("button").hidden=false,120)</script>'))
        db = Database(str(Path(self.enterContext(tempfile.TemporaryDirectory())) / "jobs.db"))
        worker = JobApplier({"search": {"platform": "boss"}}, browser, db)
        worker._random_pause = Mock(side_effect=AssertionError("must not sleep before the action"))
        result = worker.apply_job(dict(job_id="example", url=URL, title="测试职位", company="示例"))
        self.assertEqual(result, "skipped")
        self.assertIn("继续沟通", worker.last_skip_reason)
        worker._random_pause.assert_not_called()
        browser.open_url.assert_not_called()

    def test_template_and_outgoing_bubble_are_sufficient_without_resume(self):
        self.assertEqual(self.fixture(replay=True), ("success", 1, 1))

    def test_detail_popup_with_recruiter_company_and_no_job_link(self):
        self.assertEqual(self.fixture(html=POPUP, reviewed="已审核的打招呼模板", replay=True),
                         ("success", 1, 1))

    def test_plain_div_send_belongs_to_the_current_popup_editor_only(self):
        other = '<div class="edit-area"><div class="send-message" onclick="counts.changed++">发送</div></div>'
        html = BS_DETAIL_POPUP.replace('<div class="wechat-qrcode">', other + '<div class="wechat-qrcode">')
        self.assertEqual(self.fixture(html=html, replay=True), ("success", 1, 1))
        for block in ("disabled", "hidden", 'aria-disabled="true"'):
            with self.subTest(block=block):
                blocked = html.replace('id="submitGreeting"', f'id="submitGreeting" {block}')
                self.assertEqual(self.fixture(html=blocked, replay=True), ("unconfirmed", 1, 0))

    def test_finish_existing_draft_only_when_explicit_exact_and_empty(self):
        browser = self.browser
        browser.get_current_url = lambda: URL
        worker = JobApplier({"search":{"platform":"boss"}}, browser, Mock())
        job = dict(job_id="example", url=URL, title="测试职位", company="示例")
        for resume, draft, history, expected in [
            (False, GREETING, "", False), (True, GREETING + "尾注", "", False),
            (True, GREETING, "<li>已有消息</li>", False), (True, "", "", False),
            (True, GREETING, "", True),
        ]:
            with self.subTest(resume=resume, draft=draft, history=history):
                html = BS_DETAIL_POPUP.replace('<ul class="message-list"></ul>', f'<ul class="message-list">{history}</ul>')
                browser.driver.get("data:text/html," + quote(html))
                self.assertTrue(worker.remember_boss_detail(job))
                browser.execute_script("""
                    popup.hidden = false;
                    document.querySelector('textarea').value = arguments[0];
                    submitGreeting.classList.remove('disabled');
                    document.querySelector('textarea').oninput = () => counts.changed++;
                """, draft)
                self.assertEqual(worker._send_boss_template(job, GREETING, resume_draft=resume), expected)
                counts = browser.execute_script("return counts")
                self.assertEqual((counts["greet"], counts["changed"]), (int(expected), 0))
                if expected:
                    self.assertFalse(worker._send_boss_template(job, GREETING, resume_draft=True))
                    self.assertEqual(browser.execute_script("return counts.greet"), 1)

    def test_popup_delivery_needs_positive_status_and_the_same_text(self):
        for original, replacement in [
            ('status success', 'status sending'), ('已发送', '发送失败'),
            ('已发送', '发送中'), ('已发送', '已撤回'),
            ("li.className = 'message-item'", "li.className = 'message-item item-friend'"),
            ('li.querySelector(\'p\').textContent = window.sentText', "li.querySelector('p').textContent = '其他消息'"),
        ]:
            with self.subTest(replacement=replacement):
                html = BS_DETAIL_POPUP.replace(original, replacement)
                self.assertNotEqual(html, BS_DETAIL_POPUP)
                self.assertEqual(self.fixture(html=html, replay=True), ("unconfirmed", 1, 1))

    def test_detail_popup_header_outside_nested_editor_container(self):
        html = POPUP.replace('class="dialog-body"', 'class="dialog-body dialog-container"')
        self.assertEqual(self.fixture(html=html, selected=COMMON_PHRASE, common=True, replay=True),
                         ("success", 1, 1))

    def test_new_contact_without_detail_dialog_can_use_the_matching_empty_inbox_row(self):
        detail = POPUP.replace("popup.hidden=false", "")
        item = """<li onclick="this.parentElement.remove();conversation.hidden=false">
                    <span>李经理</span><span>示例</span><p>您正在与Boss李经理沟通</p></li>"""
        for label, items, sent in [
            ("new", item, 1),
            ("duplicate", item + item, 0),
            ("unrelated", item.replace('示例', '示例分公司'), 0),
            ("has history", item.replace('您正在与Boss李经理沟通', '[送达] 您好'), 0),
        ]:
            with self.subTest(label=label):
                inbox = CONVERSATION + f"""<ul class="user-list">{items}</ul>
                    <script>job.remove();</script>"""
                self.assertEqual(self.fixture(html=detail, inbox=inbox, common=True,
                                              selected=COMMON_PHRASE, replay=True),
                                 ("success" if sent else "unconfirmed", 0, sent))

    def test_detail_popup_rejects_mismatched_identity_before_typing(self):
        for part, replacement in [
            ('<h1>测试职位</h1>', '<h1>不同职位</h1>'),
            ('<span class="name">李经理</span>', '<span class="name">张经理</span>'),
            ('<p>示例·招聘负责人</p>', '<p>示例分公司·招聘负责人</p>'),
        ]:
            with self.subTest(replacement=replacement):
                # For the recruiter and company variations change the dialog only.
                before, _, after = POPUP.rpartition(part)
                self.assertEqual(self.fixture(html=before + replacement + after), ("unconfirmed", 1, 0))
                self.assertEqual(self.browser.execute_script("return document.querySelector('textarea').value"), "")

    def test_full_conversation_uses_only_first_common_phrase_once(self):
        for reviewed in ("", DEFAULT_GREETING, LEGACY_GREETING):
            with self.subTest(default=reviewed):
                self.assertEqual(self.fixture(html=CONVERSATION, common=True, reviewed=reviewed,
                                              replay=True, expected_message=COMMON_PHRASE), ("success", 1, 1))
                self.assertEqual(self.browser.execute_script("return window.openedDict"), 1)

    def test_saved_native_first_phrase_uses_one_click_and_recognizes_delivery_label(self):
        html = CONVERSATION.replace("content.className = 'text';", """
            const status = document.createElement('span');
            status.textContent = '送达';
            message.append(status);""")
        self.assertEqual(self.fixture(html=html, common=True, selected=COMMON_PHRASE,
                                      reviewed=COMMON_PHRASE, replay=True), ("success", 1, 1))
        self.assertEqual(self.browser.execute_script("return window.openedDict"), 1)

    def test_native_menu_never_acts_on_a_message_that_arrived_while_opening(self):
        html = CONVERSATION.replace("phrases.hidden=false", "phrases.hidden=false;bubble('之前发过的消息')")
        self.assertEqual(self.fixture(html=html, common=True, selected=COMMON_PHRASE,
                                      reviewed=COMMON_PHRASE, replay=True), ("unconfirmed", 1, 0))

    def test_reviewed_template_bypasses_full_conversation_quick_replies(self):
        html = CONVERSATION.replace('class="btn-send" onclick="counts.changed++"',
                                    'class="btn-send" onclick="sendGreeting()"')
        self.assertEqual(self.fixture(html=html, common=True, reviewed="您好，这是本人审核过的招呼语。"),
                         ("success", 1, 1))
        self.assertEqual(self.browser.execute_script("return window.openedDict"), 0)

    def test_popup_without_dictionary_uses_the_default_template(self):
        for reviewed in ("", LEGACY_GREETING):
            with self.subTest(default=reviewed):
                self.assertEqual(self.fixture(html=POPUP, common=True, reviewed=reviewed,
                                              expected_message=DEFAULT_GREETING), ("success", 1, 1))

    def test_same_saved_phrase_in_popup_and_full_chat_even_if_native_list_changes(self):
        selected = "您好，" + "这是已确认的模板。" * 14 + "希望聊聊这个岗位"
        full = CONVERSATION.replace('class="btn-send" onclick="counts.changed++"',
                                    'class="btn-send" onclick="sendGreeting()"')
        for kind, html in (("full", full), ("popup", POPUP)):
            with self.subTest(kind=kind):
                self.assertEqual(self.fixture(html=html, common=True, reviewed=LEGACY_GREETING,
                                              selected=selected, expected_message=selected, replay=True),
                                 ("success", 1, 1))

    def test_unavailable_phrase_list_does_not_fall_back_to_manual_send(self):
        html = CONVERSATION.replace("phrases.hidden=false", "phrases.hidden=true")
        self.assertEqual(self.fixture(html=html, common=True, replay=True), ("unconfirmed", 1, 0))
        self.assertEqual(self.browser.execute_script("return window.openedDict"), 1)

    def test_mismatched_full_conversation_does_not_open_the_dictionary(self):
        for text, other in [
            ("李经理", "张经理"), ("<span>示例</span>", "<span>其他</span>"), ("测试职位", "其他职位")
        ]:
            with self.subTest(changed=other):
                before, _, after = CONVERSATION.rpartition(text)
                self.assertEqual(self.fixture(html=before + other + after, common=True),
                                 ("unconfirmed", 1, 0))
                self.assertEqual(self.browser.execute_script("return window.openedDict"), 0)

    def test_common_phrase_click_without_bubble_is_not_success(self):
        html = CONVERSATION.replace("bubble(window.sentText);", "")
        self.assertEqual(self.fixture(html=html, common=True, replay=True), ("unconfirmed", 1, 1))
        self.assertEqual(self.browser.execute_script("return window.openedDict"), 1)

    def test_only_the_target_chat_can_confirm_an_outgoing_message(self):
        html = CONVERSATION.replace(
            "bubble(window.sentText);",
            "bubble(window.sentText);document.querySelector('aside').append(document.querySelector('.item-myself'));"
        )
        self.assertEqual(self.fixture(html=html, common=True), ("unconfirmed", 1, 1))

    def test_delayed_nested_header_and_bubble_are_read_without_replaying(self):
        html = (HTML.replace("chat.hidden=false", "setTimeout(()=>chat.hidden=false,120)")
                .replace('<a href="LINK">测试职位</a>', '<div class="chat-job-info">测试职位<br>示例</div>')
                .replace("bubble(text);", "setTimeout(()=>bubble(text),120);"))
        self.assertEqual(self.fixture(html=html), ("success", 1, 1))

    def test_changed_recipient_at_receipt_time_cannot_be_counted(self):
        html = HTML.replace("bubble(text);", """document.querySelector('.chat-header a').href =
            'https://www.zhipin.com/job_detail/other.html';bubble(text);""")
        self.assertEqual(self.fixture(html=html), ("unconfirmed", 1, 1))

    def test_independent_conversation_headers_are_ambiguous(self):
        html = HTML.replace('</header>', '</header><div class="chat-header">另一家公司</div>')
        self.assertEqual(self.fixture(html=html), ("unconfirmed", 1, 0))

    def test_reviewed_message_wins_over_default_and_unrelated_send_button(self):
        html = HTML + '<button class="send-btn" onclick="counts.changed++">发送</button>'
        self.assertEqual(self.fixture(html=html, common=True, reviewed="你好，已审核的消息"), ("success", 1, 1))

    def test_no_other_form_can_send_a_draft_when_chat_send_is_missing(self):
        html = (HTML.replace(SEND, '')
                + '<form><button class="send-btn" type="button" onclick="counts.changed++">发送</button></form>')
        self.assertEqual(self.fixture(html=html), ("unconfirmed", 1, 0))

    def test_blank_redirect_can_leave_the_original_window_open(self):
        browser = self.browser
        driver = browser.driver
        page = """<!doctype html><form><input id="sign-in"></form>
            <script>setTimeout(() => location.replace('about:blank'), 3000)</script>"""
        driver.get("data:text/html," + quote(page))
        original = driver.current_window_handle
        self.assertFalse(browser.boss_page_blank())
        time.sleep(3.6)
        self.assertEqual(driver.current_url, "about:blank")
        self.assertEqual(driver.current_window_handle, original)
        self.assertTrue(browser.task_window_open())
        self.assertTrue(browser.boss_page_blank())

    def test_login_page_survives_rechecks_without_navigation_or_focus_changes(self):
        browser = self.browser
        html = """<!doctype html><meta charset="utf-8">
        <form class="login-form"><input id="demo" autocomplete="off"></form>"""
        driver = browser.driver
        driver.get("about:blank")
        browser.get_current_url = lambda: LOGIN_URL if driver.current_url.startswith("data:") else "about:blank"
        browser.open_url = Mock(side_effect=lambda _: driver.get("data:text/html," + quote(html)))
        worker = JobApplier.__new__(JobApplier)
        worker.platform, worker.browser = 'boss', browser
        worker.open_boss_session()
        field = driver.find_element("id", "demo")
        field.send_keys("offline")
        handle = driver.current_window_handle
        for _ in range(3):
            worker.open_boss_session()
            self.assertFalse(worker.boss_logged_in())
            self.assertEqual(driver.switch_to.active_element, field)
            self.assertEqual(field.get_attribute("value"), "offline")
            self.assertEqual(driver.window_handles, [handle])
        browser.open_url.assert_called_once_with(HOME_URL)

    def test_guest_navigation_does_not_confirm_login_after_a_redirect(self):
        browser = self.browser
        browser.get_current_url = lambda: HOME_URL
        worker = JobApplier.__new__(JobApplier)
        worker.platform, worker.browser = "boss", browser
        for nav, signed_in in [
            ('<span>首页</span>', False),
            ('<span class="nav-figure">登录 / 注册</span>', False),
            ('<span class="nav-figure">个人中心</span>', True),
            ('<span class="nav-figure">个人中心</span><div class="login-form">登录</div>', False),
        ]:
            html = '<!doctype html><meta charset="utf-8"><div class="user-nav">' + nav + '</div>'
            browser.driver.get('data:text/html,' + quote(html))
            self.assertEqual(worker.boss_logged_in(), signed_in)

    def test_empty_editor_failed_pending_or_unrelated_bubble_is_not_proof(self):
        for action in [
            "",
            "bubble(text, 'item-myself send-failed');",
            "bubble(text, 'item-myself sending');",
            "bubble(text, 'item-friend');",
            "bubble(text + '补充内容');",
            "bubble('简历已发送');",
        ]:
            with self.subTest(action=action):
                html = POPUP.replace("bubble(text);", action)
                self.assertEqual(self.fixture(html=html, replay=True), ("unconfirmed", 1, 1))

    def test_preexisting_matching_message_is_never_replayed(self):
        html = POPUP.replace('popup.hidden=false', f"popup.hidden=false;bubble('{GREETING}')")
        status, opened, sent = self.fixture(html=html, replay=True)
        self.assertIn(status, ("skipped", "unconfirmed"))
        self.assertEqual((opened, sent), (1, 0))

    def test_wrong_chat_draft_or_verification_stops_before_greeting(self):
        self.assertEqual(self.fixture(link=URL.replace('example', 'different')), ("unconfirmed", 1, 0))
        for html in (HTML.replace('</textarea>', '既有草稿</textarea>'),
                     HTML.replace('测试职位', '安全验证')):
            self.assertEqual(self.fixture(html=html), ("unconfirmed", 1, 0))

    def test_legacy_resume_settings_do_not_require_or_upload_a_file(self):
        uploads = ('<label>图片<input type="file" onchange="counts.changed++"></label>'
                   '<label>上传简历<input type="file" onchange="counts.resume++"></label>')
        for exists in (True, False):
            with self.subTest(local_resume_exists=exists):
                html = HTML.replace('</section>', uploads + '</section>')
                self.assertEqual(self.fixture(html=html, local_file=exists), ("success", 1, 1))


if __name__ == "__main__":
    unittest.main()
