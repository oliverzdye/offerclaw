"""Read the BS job, chat recipient, composer and outbound greeting in one tab.

Only controls inside the identified conversation are eligible. The operations
here are observations. The caller reserves the contact and owns every click.
"""
import re
from urllib.parse import urlsplit

from . import boss_local_state as boss

INBOX_URL = "https://www.zhipin.com/web/geek/chat"


def _compact(value):
    return re.sub(r"\s+", "", str(value or ""))


_DOM = r"""
const visible = el => !!el && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility === 'visible' &&
    el.checkVisibility?.({checkOpacity:true, checkVisibilityCSS:true}) !== false &&
    !el.closest('[hidden],[inert],[aria-hidden="true"]');
const all = (scope, selector) => [...scope.querySelectorAll(selector)].filter(visible);
const one = items => items.length === 1 ? items[0] : null;
const text = el => (el?.innerText || '').trim();
const label = el => (el ? [...el.childNodes].filter(n => n.nodeType === 3)
    .map(n => n.textContent).join('').trim() : '') || text(el).split('\n')[0];
const editors = (root) => all(root, 'textarea, [contenteditable="true"], [contenteditable=""], [contenteditable="plaintext-only"]')
    .filter(el => !el.closest('aside,.search-form,.user-list'));
const isPopupEditor = el => ['placeholder','data-placeholder','aria-label'].some(
    key => (el.getAttribute(key) || '').trim() === '请简短描述您的问题') ||
    !!el.closest('.dialog-wrap,.dialog-container,.dialog-chat,.chat-dialog,.chat-pop,[role="dialog"]')
        ?.innerText.includes('订阅回复消息');
const detail = () => {
    const titles = all(document, '.job-primary h1,.job-detail-header h1,.job-banner h1,.job-primary .job-name h2');
    const names = all(document, '.job-boss-info .name, .job-boss-info .boss-name, ' +
        '.boss-info-attr h2.name, .job-boss-info .name-text, .job-boss-info h2, ' +
        '.job-boss-info h3.name, .boss-info-attr .boss-name, .boss-info-attr .name-text')
        .filter(el => !el.closest('aside,.job-recommend,.job-card-wrapper,.job-list'));
    const leaves = names.filter(n => !names.some(m => m!==n && n.contains(m)));
    return {title:label(one(titles)), recruiter:label(one(leaves))};
};
"""


def capture_detail(browser):
    """Bind a later title-less popup to the recruiter on the selected job."""
    result = browser.execute_script(_DOM + """
        return {...detail(), open: editors(document).some(isPopupEditor) ||
            !!all(document, '.chat-conversation, .chat-dialog, .dialog-chat').length};
    """)
    return result if isinstance(result, dict) else {}


def same_detail_without_chat(browser, job, original):
    """A new chat can be created without mounting a usable detail dialog."""
    current = capture_detail(browser)
    name, title = _compact(original.get("recruiter")), _compact(job.get("title"))
    return bool(name and title and not current.get("open")
                and title == _compact(original.get("title")) == _compact(current.get("title"))
                and name == _compact(current.get("recruiter"))
                and browser.execute_script(_DOM + """
                    return !editors(document).length &&
                        !all(document,'[role="dialog"],.dialog-wrap,.dialog-container,.chat-window,.chat-header').length;
                """) is True)


def new_contact(browser, job, original):
    """Only select a unique, still-empty contact on the blank inbox screen."""
    name, company = _compact(original.get("recruiter")), _compact(job.get("company"))
    if not name or not company or not _compact(job.get("title")):
        return None
    return browser.execute_script(_DOM + r"""
        if (editors(document).length || all(document,'.chat-conversation,[role="dialog"]').length) return null;
        const [name, company] = arguments;
        const compact = s => s.replace(/\s/g,'');
        const items = all(document, '.user-list li,.user-list .user-item,.user-list .friend-item,' +
            '.user-list .list-item,.chat-user-list .user-item,.user-list [role="listitem"],.geek-user-list li');
        const matches = items.filter(el => {
            const fields = all(el,'span,div,p,strong,.name,.company-name').map(n=>compact(text(n)));
            return fields.includes(name) && fields.includes(company)
                && compact(text(el)).includes('您正在与Boss'+name+'沟通');
        });
        return one(matches.filter(el=>!matches.some(child=>el!==child && el.contains(child))));
    """, name, company)


_CHAT = _DOM + r"""
const full = all(document, '.chat-conversation');
const popupEditors = editors(document).filter(isPopupEditor);
const legacy = all(document,
    '.chat-header, .chat-job, .chat-job-info, .chat-wrap .job-info, .chat-con .job-info')
    .filter(el => !el.closest('aside,.user-list'));
const headers = legacy.filter(el => !legacy.some(parent => parent !== el && parent.contains(el)));
let root, header, meta = {}, box;
if (full.length) {
    root = one(full);
    if (!root || popupEditors.length || headers.some(el => !root.contains(el))) return null;
    header = one(all(root,'.top-info-content'));
    if (!header) return null;
    meta = {kind:'full', title:text(one(all(header,'.position-name'))),
        company:text(one(all(header,'.base-info > span:not(.base-title,.name-text)'))),
        recruiter:text(one(all(header,'.base-info .name-text')))};
} else if (popupEditors.length) {
    box = one(popupEditors);
    if (!box) return null;
    // The editor and the subscription column can be inside a nested
    // .dialog-container, with the recipient in a sibling header.
    const heading = '.dialog-header,.chat-header,.chat-top,.boss-info,.chat-head,.dialog-title,.chat-top-info';
    const containers = [];
    for (let p=box.parentElement; p && p!==document.body; p=p.parentElement) {
        if (p.querySelector('.job-primary,.job-detail-header,.job-banner')) break;
        if (p.matches('[role="dialog"],.dialog-container,.dialog-wrap,.dialog-chat,.chat-dialog,.chat-pop,.chat-window')
            || p.innerText.includes('订阅回复消息')) containers.push(p);
    }
    root = containers.find(p => all(p,heading).some(h=>!h.contains(box))) ||
        containers.find(p=>p.innerText.includes('订阅回复消息')) || containers[0];
    if (!root || root.querySelector('.job-primary') || headers.some(el => !root.contains(el))) return null;
    header = all(root,heading).find(h=>!h.contains(box) && !h.closest('.message-list,.im-list,.chat-record'));
    if (!visible(header)) {
        // Read only the heading above the composer, never message bodies.
        header = [...root.children].find(el => visible(el) && !el.contains(box)
            && !el.querySelector('.message-list,.im-list,.chat-record') && text(el));
    }
    if (!header) return null;
    meta = {kind:'popup', detail:detail(), lines:text(header).split('\n').map(s=>s.trim()).filter(Boolean),
        recruiter:label(one(all(header,'.name,.name-text,.boss-name')))};
} else {
    header = one(headers);
    if (!header) return null;
    root = header.closest('#chat,.chat-container,.chat-window,.chat-box,.chat-con,.chat-wrap,.chat-dialog,[role="dialog"]')
        || header.parentElement;
    meta = {kind:'legacy', lines:text(header).split('\n').map(s=>s.trim()).filter(Boolean)};
}
if (!root || root === document.body || root === document.documentElement) return null;
const selector = 'a[href*="/job_detail/"]';
meta.links = all(header,selector).map(a=>a.href);
if (header.matches(selector)) meta.links.push(header.href);
const state = {meta, root};
if (arguments[0] === 'identity') return state;

const enabled = el => visible(el) && !el.closest(':disabled,[disabled],.disabled,.unable,[aria-disabled="true"],[readonly]') &&
    getComputedStyle(el).pointerEvents !== 'none';
const controls = meta.kind==='full' ? one(all(root,'.message-controls')) : root;
if (!controls) return null;
if (meta.kind==='full' && (!one(all(root,'.chat-record')) ||
        all(root,'.chat-record [aria-busy="true"],.chat-record .loading-history').length)) return null;
const own = all(root, '.message-item.item-myself,.message-item.item-me,.message-item.self,' +
    '.message-item.is-self,.message-item.outgoing,.message-list .msg-me,.chat-record .msg-me,' +
    '.message-list .message-self,.message-list [data-direction="outgoing"],.chat-record .item-myself,' +
    '.message-list .item-myself,.chat-list .item-myself,.chat-list .item-me,.chat-record .item-me,' +
    '.im-list .item-myself,.im-list .item-me,.message-list .item-me,.chat-list .message-self')
    .filter(el => !el.closest('aside,.item-friend,.quick-reply,.dict-panel,.sentence-panel,.chat-controls'));
// In the job-detail popup an outgoing message has no item-myself class.
// Its delivery status is a sibling of the message body. Count in-flight
// and failed attempts too, but require a successful status for a receipt.
const popupRows = meta.kind === 'popup' ? all(root,'.startchat-content .left .message-list > li.message-item')
    .filter(el => !el.closest('aside,.item-friend,.incoming,[data-direction="incoming"]') &&
        el.querySelector(':scope > span.status')) : [];
const needle = arguments[1];
const normalize = s => (s||'').replace(/[\u200b\ufeff]/g,'').replace(/\s+/g,' ').trim();
const failed = '.send-failed,.send-fail,.failed,.error,.message-fail,.icon-fail,.resend,' +
    '.sending,.pending,.loading,.message-sending,[data-status="sending"],[data-status="failed"],[aria-busy="true"]';
const outgoing = new Set([...own, ...popupRows]);
state.outgoing = outgoing.size;
state.confirmed = !!needle && [...outgoing].some(el => {
    if (el.matches(failed) || el.querySelector(failed) || /发送失败|重新发送|发送中|已撤回/.test(text(el))) return false;
    if (popupRows.includes(el)) {
        const status = one(all(el,':scope > span.status'));
        const body = one(all(el,':scope > p.text'));
        return !!status && status.classList.contains('success') && /^(已发送|已送达|送达|已读)$/.test(text(status))
            && !!body && normalize(text(body)) === normalize(needle);
    }
    const parts = all(el,'.text,.text-content,.message-text,.msg-text,.message-content,.message-bubble,.bubble,.chat-text,.message-body,.text-message');
    // The desktop client can render the delivery label and body as
    // separate unclassed siblings inside the same outgoing bubble.
    if (all(el,'span,div').some(p=>/^(送达|已送达|已读)$/.test(text(p)))) {
        parts.push(...all(el,'span,div,p'));
    }
    return [el,...parts].some(p=>normalize(text(p))===normalize(needle));
});
if (arguments[0] === 'receipt') return state;
const fields = editors(controls).filter(el=>isPopupEditor(el) ||
    el.matches('#chat-input, #chat-input *, .chat-input, .chat-input *, .chat-editor [contenteditable="true"]'));
box = one(fields);
if (!box || !enabled(box)) return state;
state.box = box;
const rawDraft = box.value ?? box.innerText ?? '';
state.draft = rawDraft.replace(/[\u200b\ufeff]/g,'').trim();
const wrapper = box.parentElement.closest('.editor-container,.chat-input-wrap,.chat-editor,.chat-input-area,' +
    '.chat-box-ft,.chat-footer,.composer,form');
// The detail popup uses a plain div next to textarea.input-area. It has
// neither a button role nor a button tag. Never use a different edit area.
const editArea = meta.kind === 'popup' ? box.closest('.edit-area') : null;
const area = meta.kind === 'popup' ? editArea || root : wrapper && root.contains(wrapper) ? wrapper : box.parentElement;
const owner = el => el.closest('form,[role="dialog"],.dialog,.modal');
const sendSelectors = '.send-btn,.btn-send,.chat-send,.send-button,button,[role="button"],a.btn,.chat-op .btn';
const sends = all(area, editArea ? sendSelectors + ',:scope > div.send-message' : sendSelectors)
    .filter(el => enabled(el) && owner(el)===owner(box) && !el.closest('aside,.message-list,.chat-record') &&
        /^(发送|发送消息)$/.test(text(el) || el.getAttribute('aria-label') || ''));
state.send = one(sends);
if (editArea) {
    const history = one(all(root,'.startchat-content .left .message-list'));
    state.emptyPopupHistory = !!history && history.children.length === 0 && !history.textContent.trim();
    state.exactDraft = rawDraft === state.draft;
}
if (meta.kind === 'full') {
    const triggers = all(controls,'.chat-controls .btn-dict,.chat-controls [title="常用语"],.chat-controls [aria-label="常用语"]');
    state.hasDict = triggers.length > 0;
    state.trigger = one(triggers.filter(enabled));
    const lists = all(controls,'.sentence-panel ul,.dict-list,.dict-panel ul,.chat-dict ul,.dict-box ul,.dict-wrap ul,' +
        '.dict-content ul,.dict-pop ul,.dict-container ul,.common-list,.quick-reply,.common-phrase-list');
    const list = one(lists.filter(el=>!lists.some(n=>n!==el && el.contains(n))));
    if (list) {
        const first = all(list, 'li,.dict-item,[role="option"]')[0];
        if (first && enabled(first)) {
            const content = first.querySelector('.dict-text,.phrase-text,.text,.content,.dict-content,.phrase-content') || first;
            const phrase = text(content);
            if (phrase && phrase.length<=500 && !/^(添加|新增|编辑|删除|管理|设置|常用语|常用)$/.test(phrase)) {
                state.phrase = phrase;
                state.choice = first;
            }
        }
    }
}
return state;
"""


def _matches(meta, current, job, original):
    job_id = str(job.get("job_id") or "")
    title, company = (_compact(job.get(k)) for k in ("title", "company"))
    links = meta.get("links") or []
    if not job_id or any(not boss.matches_job_url(link, job_id) for link in links):
        return False
    detail = boss.matches_job_url(current, job_id)
    if not detail and urlsplit(current).path.rstrip("/") != "/web/geek/chat":
        return False
    if meta.get("kind") == "legacy" and links:
        return True
    if not title or not company:
        return False
    fields = [_compact(s) for s in meta.get("lines", [])]
    name = _compact(original.get("recruiter"))
    if meta.get("kind") == "popup":
        now = meta.get("detail", {})
        if not (detail and name and _compact(original.get("title")) == title
                and _compact(now.get("title")) == title and _compact(now.get("recruiter")) == name):
            return False
        if meta.get("recruiter") and _compact(meta["recruiter"]) != name:
            return False
        labels = {re.split(r"[·•|｜]", line, 1)[0] for line in fields}
        return (name + company in labels or
                ((name in fields or _compact(meta.get("recruiter")) == name) and company in labels))
    if meta.get("kind") == "full":
        return (_compact(meta.get("title")) == title and _compact(meta.get("company")) == company
                and (not name or _compact(meta.get("recruiter")) == name))
    return title in fields and company in fields


def read(browser, current, job, original, *, mode="identity", message=""):
    """Never return controls from an unrelated chat, even during a re-render."""
    state = browser.execute_script(_CHAT, mode, message)
    if not isinstance(state, dict) or not _matches(state.get("meta") or {}, current, job, original or {}):
        return None
    return state
