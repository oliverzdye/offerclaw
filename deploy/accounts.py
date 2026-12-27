import hashlib
import hmac
import html
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import FastAPI, Form, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
PREFIX = "/mistfold"
COOKIE = "autojobfind_session"
CHANGE_COOKIE = "mistfold_account_changed"
MAX_ACCOUNTS = 50
SESSION_AGE = 7 * 86400


def private_mode():
    return os.getenv("MISTFOLD_PRIVATE") == "1"


def account_limit():
    if not private_mode():
        return MAX_ACCOUNTS
    # Unknown limits must not silently re-open registration.
    return 3 if os.getenv("MISTFOLD_ACCOUNT_LIMIT") == "3" else 1


def slot_enabled(slot):
    return 1 <= slot <= account_limit()


def foreign_submission(request: Request):
    if not private_mode():
        return False
    # SameSite alone does not prevent a cross-site login replacing the session.
    # The private gateway overwrites Host and X-Forwarded-Proto at the proxy.
    headers = request.headers
    if headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return True
    scheme = headers.get("x-forwarded-proto", request.url.scheme)
    expected = f"{scheme}://{request.url.netloc}"
    if "origin" in headers:
        return headers["origin"] != expected
    if "referer" in headers:
        return not headers["referer"].startswith(expected + "/")
    # Direct clients without browser provenance headers do not carry ambient browser cookies.
    return False


def submission_denied():
    return page(message="请从工作台重新打开登录页后再试。", status=403)


def database():
    conn = sqlite3.connect(os.environ["ACCOUNT_DB"])
    conn.execute("CREATE TABLE IF NOT EXISTS users (slot INTEGER PRIMARY KEY, email TEXT UNIQUE, salt BLOB, password BLOB)")
    conn.execute("CREATE TABLE IF NOT EXISTS sessions (token BLOB PRIMARY KEY, slot INTEGER, expires INTEGER)")
    if account_limit() == 3:
        conn.execute("CREATE TABLE IF NOT EXISTS claimed_slots (slot INTEGER PRIMARY KEY)")
    return conn


def next_private_slot(conn):
    # The owning account cannot be claimed even if its row is missing. Include
    # legacy sessions and permanent reservations so deleting a login never
    # makes the previous user's workspace available to someone else.
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    taken = set()
    for table in ("users", "sessions", "claimed_slots"):
        if table in tables:
            taken.update(row[0] for row in conn.execute(f"SELECT slot FROM {table} WHERE slot IN (2,3)"))
    return next((slot for slot in (2, 3) if slot not in taken), None)


def registration_full():
    """Read-only hint for the form. Signup checks again under the write lock."""
    if account_limit() != 3:
        return False
    from pathlib import Path
    path = Path(os.environ["ACCOUNT_DB"])
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return next_private_slot(conn) is None


def digest(value):
    return hashlib.sha256(value.encode()).digest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


# The public form uses the app's compiled stylesheet. Scripts and workspace
# data stay behind the account boundary.
SCRIPT = r"""
const form = document.querySelector('form');
const email = form.elements.email;
const password = form.elements.password;
const toggle = document.querySelector('#toggle');
const submit = document.querySelector('.submit');
const indicator = submit.querySelector('svg');
const arrow = indicator.querySelector('path').getAttribute('d');
const error = document.querySelector('#account-error');
toggle.hidden = false;
toggle.addEventListener('click', () => {
  const show = password.type === 'password';
  password.type = show ? 'text' : 'password';
  toggle.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
  toggle.querySelector('path').style.display = show ? '' : 'none';
});
form.addEventListener('input', () => {
  email.removeAttribute('aria-invalid');
  password.removeAttribute('aria-invalid');
  error.textContent = '';
  error.hidden = true;
});
form.noValidate = true;
form.addEventListener('submit', event => {
  const invalid = !email.validity.valid || !/^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$/.test(email.value.trim())
    ? email : !password.validity.valid || Array.from(password.value).length < 8 ? password : null;
  if (invalid) {
    event.preventDefault();
    invalid.setAttribute('aria-invalid', 'true');
    error.hidden = false;
    error.textContent = invalid === email ? '请输入完整的邮箱地址' : '密码需要至少 8 个字符';
    invalid.focus();
    return;
  }
  form.setAttribute('aria-busy', 'true');
  toggle.disabled = submit.disabled = true;
  submit.setAttribute('aria-busy', 'true');
  indicator.querySelector('path').setAttribute('d', 'M21 12a9 9 0 1 1-9-9');
  indicator.classList.add('animate-spin');
});
window.addEventListener('pageshow', () => {
  form.removeAttribute('aria-busy');
  toggle.disabled = submit.disabled = false;
  submit.removeAttribute('aria-busy');
  indicator.querySelector('path').setAttribute('d', arrow);
  indicator.classList.remove('animate-spin');
});
"""


# The authenticated app consumes the same one-use notification after sign-in.
# The public login page consumes it after logout. It contains no session data.
CHANGE_SCRIPT = """
if (typeof BroadcastChannel === 'function') {
  const channel = new BroadcastChannel('mistfold-account');
  channel.onmessage = event => {
    if (event.data === 'changed') window.location.replace('/mistfold/');
  };
  const changed = () => document.cookie.split(';').some(part => part.trim() === 'mistfold_account_changed=1');
  if (changed()) {
    document.cookie = 'mistfold_account_changed=; Max-Age=0; Path=/mistfold/; Secure; SameSite=Strict';
    if (!changed()) channel.postMessage('changed');
  }
}
"""


def icon(paths, size=18):
    return (f'<svg aria-hidden="true" width="{size}" height="{size}" viewBox="0 0 24 24" '
            f'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
            f'stroke-linejoin="round">{paths}</svg>')


MAIL = icon('<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m3 6 9 6 9-6"/>')
LOCK = icon('<rect x="4" y="10" width="16" height="12" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 15v2"/>')
EYE = icon('<path d="M3 3 21 21" style="display:none"/><path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3"/>')
ARROW = icon('<path d="M4 12h16m-7-7 7 7-7 7"/>')
SHIELD = icon('<path d="M12 2q4 3 9 4v5q0 7-9 11-9-4-9-11V6q5-1 9-4ZM8 12l3 3 5-6"/>', 15)


def page(register=False, message="", status=200, email=""):
    limit = account_limit()
    full = limit == 3 and registration_full()
    if full:
        register = False
    action = "register" if register else "login"
    heading = "创建账号" if register else "登录工作台"
    intro = "使用邮箱和至少 8 个字符的密码注册。" if register else "查看搜索方案和历史记录。"
    label = "注册并登录" if register else "登录"
    switch = ""
    if full and not message:
        intro = "注册名额已满，已有账号请直接登录。"
    elif limit > 1 and not full:
        other = "login" if register else "register"
        other_label = "返回登录" if register else "注册账号"
        prompt = "已有账号？" if register else "还没有账号？"
        switch = f'<div class="switch-login">{prompt}<a href="{PREFIX}/account/{other}">{other_label}</a></div>'
    return HTMLResponse(f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark"><meta name="theme-color" content="#080810">
<title>{heading} · MistFold</title><link rel="icon" type="image/svg+xml" href="{PREFIX}/favicon.svg">
<link rel="stylesheet" href="{PREFIX}/account.css">
</head>
<body><main class="welcome"><section>
<a class="mistfold-brand" href="{PREFIX}/"><img width="36" height="36" src="{PREFIX}/favicon.svg" alt=""><strong>MistFold</strong></a>
<form method="post" action="{PREFIX}/account/{action}">
<h1>{heading}</h1><p>{intro}</p>
<label class="label" for="email">邮箱</label>
<div class="login-field">{MAIL}
<input class="input" id="email" name="email" type="email" value="{html.escape(email)}" autocomplete="username"
       autocapitalize="none" spellcheck="false" enterkeyhint="next" placeholder="name@example.com" required maxlength="254" aria-describedby="account-error">
</div>
<label class="label" for="password">密码</label>
<div class="login-field">{LOCK}
<input class="input" id="password" name="password" type="password" required minlength="8" maxlength="128"
       autocomplete="{'new-password' if register else 'current-password'}" aria-describedby="account-error"
       autocapitalize="none" spellcheck="false" enterkeyhint="go" placeholder="{'至少 8 个字符' if register else '请输入密码'}">
<button class="icon-button" id="toggle" type="button" aria-label="显示密码" aria-controls="password" hidden>{EYE}</button>
</div>
<div role="alert" aria-atomic="true" id="account-error"{'' if message else ' hidden'}>{html.escape(message)}</div>
<button class="btn btn-primary submit" type="submit">{label}{ARROW}</button>
{switch}
</form>
<small>{SHIELD}{'共用设备时，请在使用后退出登录' if limit == 1 else '每个账号独立保存设置和历史记录'}</small>
</section></main>
<script>{SCRIPT}{CHANGE_SCRIPT if limit == 3 else ''}</script></body></html>""", status_code=status, headers={"Cache-Control": "no-store"})


@app.exception_handler(RequestValidationError)
async def invalid_form(request: Request, exc):
    # Validation errors can otherwise include the submitted password.
    if foreign_submission(request):
        return submission_denied()
    registering = request.url.path.endswith("/register")
    if registering and account_limit() == 1:
        return registration_closed()
    if registering and registration_full():
        return full_page(409)
    return page(registering, "请检查邮箱地址，密码需为 8 至 128 个字符", 400)


def registration_closed():
    return page(message="请使用已有账号登录。", status=403)


def full_page(status):
    return page(message="注册名额已满，已有账号请直接登录。", status=status)


@app.get("/account/login")
def login_page():
    return page()


@app.get("/account/register")
def register_page():
    if account_limit() == 1:
        return registration_closed()
    return page(register=True)


@app.post("/account/register")
def register(request: Request, email: str = Form(max_length=254), password: str = Form(min_length=8, max_length=128)):
    if foreign_submission(request):
        return submission_denied()
    limit = account_limit()
    if limit == 1:
        return registration_closed()
    if registration_full():
        return full_page(409)
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", email):
        return page(True, "请输入完整的邮箱地址", 400, email)
    salt = secrets.token_bytes(16)
    hashed_password = None if limit == 3 else password_hash(password, salt)
    try:
        with closing(database()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if limit == 3:
                slot = next_private_slot(conn)
            else:
                used = {row[0] for row in conn.execute("SELECT slot FROM users")}
                slot = next((i for i in range(1, limit + 1) if i not in used), None)
            if slot is not None:
                if limit == 3:
                    conn.execute("INSERT INTO claimed_slots(slot) VALUES (?)", (slot,))
                    # Bound concurrent password hashing to the two available places.
                    hashed_password = password_hash(password, salt)
                conn.execute("INSERT INTO users VALUES (?, ?, ?, ?)", (slot, email, salt, hashed_password))
                # The reservation, login and account must all succeed together.
                return start_session(conn, slot)
    except sqlite3.IntegrityError:
        if limit == 3:
            return page(True, "未能注册，请检查邮箱或使用已有账号登录。", 409, email)
        return page(True, "这个邮箱已经注册过了，请返回登录", 409, email)
    # Render only after releasing the transaction, including races for the final slot.
    if limit == 3:
        return full_page(409)
    return page(True, "暂时无法创建新账号，请稍后再试", 409, email)


@app.post("/account/login")
def login(request: Request, email: str = Form(max_length=254), password: str = Form(max_length=128)):
    if foreign_submission(request):
        return submission_denied()
    with closing(database()) as conn, conn:
        row = conn.execute("SELECT slot, salt, password FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if row and slot_enabled(row[0]) and hmac.compare_digest(password_hash(password, row[1]), row[2]):
            return start_session(conn, row[0])
    return page(message="邮箱或密码有误，请重新输入", status=401, email=email)


def notify_change(response):
    if account_limit() == 3:
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(CHANGE_COOKIE, "1", max_age=60, path=f"{PREFIX}/", secure=True, samesite="strict")


def start_session(conn, slot):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    conn.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (digest(token), slot, now + SESSION_AGE))
    response = RedirectResponse(f"{PREFIX}/", 303)
    response.set_cookie(COOKIE, token, max_age=SESSION_AGE, path=f"{PREFIX}/", secure=True, httponly=True, samesite="strict")
    notify_change(response)
    return response


@app.post("/account/logout")
def logout(request: Request):
    if foreign_submission(request):
        return submission_denied()
    with closing(database()) as conn, conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (digest(request.cookies.get(COOKIE, "")),))
    response = RedirectResponse(f"{PREFIX}/", 303)
    response.delete_cookie(COOKIE, path=f"{PREFIX}/", secure=True, httponly=True, samesite="strict")
    notify_change(response)
    return response


@app.get("/verify")
def verify(request: Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return Response(status_code=401)
    marker = hashlib.sha256(("workspace:" + token).encode()).hexdigest()[:32]
    view = request.headers.get("X-Mistfold-View")
    if view and view != marker:
        return Response(status_code=401)
    with closing(database()) as conn:
        row = conn.execute(
            "SELECT slot FROM sessions JOIN users USING (slot) WHERE token=? AND expires>?",
            (digest(token), int(time.time())),
        ).fetchone()
    if row is None or not slot_enabled(row[0]):
        return Response(status_code=401)
    headers = {
        "X-Autojob-Port": str(18500 + row[0]),
        "X-Mistfold-Session": marker,
    }
    if private_mode():
        headers["X-Mistfold-Account"] = str(row[0])
    return Response(status_code=204, headers=headers)


@app.get("/preview")
def preview():
    # Unauthenticated visitors can sign in directly from /mistfold/.
    return page()
