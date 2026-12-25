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
PREFIX = "/autofinder"
COOKIE = "autojobfind_session"
MAX_ACCOUNTS = 50
SESSION_AGE = 7 * 86400


def database():
    conn = sqlite3.connect(os.environ["ACCOUNT_DB"])
    conn.execute("CREATE TABLE IF NOT EXISTS users (slot INTEGER PRIMARY KEY, email TEXT UNIQUE, salt BLOB, password BLOB)")
    conn.execute("CREATE TABLE IF NOT EXISTS sessions (token BLOB PRIMARY KEY, slot INTEGER, expires INTEGER)")
    return conn


def digest(value):
    return hashlib.sha256(value.encode()).digest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


# The account gateway renders before an authenticated slot is available.
# Keep the page independent of the protected app bundle and third-party assets.
STYLE = """
*{box-sizing:border-box}
:root{color-scheme:light;--blue:#315be3;--muted:#53657f;--soft:#697993;--danger:#c13748}
body{margin:0;color:#17233d;background:white;font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif}
main{min-height:100vh;min-height:100dvh;display:grid;grid-template-columns:52% 1fr;padding:22px;gap:20px}
.art{position:relative;overflow:hidden;border-radius:24px;background:#c3ddff}
.art img{position:absolute;inset:0;height:100%;width:100%;object-fit:cover;object-position:72% 50%}
section{display:grid;place-items:center;padding:40px 7%;min-width:0}
form{width:100%;max-width:386px;min-width:0}
.brand{display:inline-flex;align-items:center;gap:9px;color:#17294c;font:750 26px/1.1 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;letter-spacing:-1px}
.brand img{width:36px;height:36px}
h1{font-size:30px;font-weight:700;letter-spacing:-.025em;line-height:1.3;margin:clamp(35px,6vh,68px) 0 9px}
p{font-size:15px;color:var(--muted);margin:0 0 32px}
a{color:var(--blue);text-decoration:none;font-weight:550}
button,input{font:inherit;color:inherit;background:white;border:0}
button{display:inline-flex;align-items:center;justify-content:center;cursor:pointer;border-radius:10px;padding:0}
button:disabled{opacity:.58;cursor:not-allowed}
button[hidden],[hidden]{display:none}
:focus-visible{outline:3px solid #4875f5;outline-offset:3px}
label{display:block;font-weight:550;margin-bottom:7px}
.field{position:relative;display:flex;align-items:center;color:var(--soft)}
.field+label{margin-top:20px}
.field>svg{position:absolute;left:15px;pointer-events:none}
input{height:49px;width:100%;min-width:0;padding:0 12px 0 44px;font-size:16px;border-radius:11px;border:1px solid #ced7e6;color:#17233d}
input::placeholder{color:#8592a9}
input:hover{border-color:#95a7c3}
input:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px #315be326}
input[aria-invalid=true]{border-color:var(--danger);box-shadow:0 0 0 3px #ce3f5115}
#password{padding-right:46px}
.field button{position:absolute;right:6px;width:38px;height:38px;color:var(--soft)}
.field button:hover{background:#edf2fa;color:#17233d}
.field:focus-within>svg{color:var(--blue)}
[role=alert]{margin-top:12px;color:var(--danger);font-size:13px}
[role=alert]:empty{display:none}
.submit{height:49px;gap:12px;width:100%;font-size:16px;font-weight:550;margin-top:28px;border-radius:11px;background:var(--blue);color:white;box-shadow:0 2px 4px #1c4cc425,inset 0 1px #ffffff20}
.submit:hover:not(:disabled){background:#244bc9}
.switch{margin-top:14px;text-align:center;color:var(--muted)}
.switch a{display:inline-block;padding:10px 4px}
.switch a:hover{text-decoration:underline}
small{display:flex;align-items:center;justify-content:center;gap:6px;color:var(--soft);font-size:12px;padding-top:22px;border-top:1px solid #eff2f7;margin-top:clamp(24px,5vh,56px)}
@media(max-width:800px){
  main{grid-template-columns:100%;grid-template-rows:clamp(135px,27svh,286px) auto;gap:0;padding:0;align-content:start}
  .art{border-radius:0}
  .art img{object-position:54% 52%}
  section{padding:28px clamp(22px,7vw,40px) max(26px,env(safe-area-inset-bottom))}
  .brand{font-size:22px}
  .brand img{width:30px;height:30px}
  h1{font-size:25px;margin:23px 0 5px}
  p{margin-bottom:22px;font-size:14px}
  .field+label{margin-top:16px}
  .submit{margin-top:22px}
  small{margin-top:16px;padding-top:17px}
}
@media(max-height:690px) and (max-width:800px){
  main{grid-template-rows:128px auto}
  section{padding-top:18px}
  h1{margin-top:16px}
}
"""

SCRIPT = r"""
const form = document.querySelector('form');
const email = form.elements.email;
const password = form.elements.password;
const toggle = document.querySelector('#toggle');
const submit = document.querySelector('.submit');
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
});
form.noValidate = true;
form.addEventListener('submit', event => {
  const invalid = !email.validity.valid ? email : !password.validity.valid ? password : null;
  if (invalid) {
    event.preventDefault();
    invalid.setAttribute('aria-invalid', 'true');
    error.textContent = invalid === email ? '请输入完整的邮箱地址' : '密码需要至少 8 个字符';
    invalid.focus();
    return;
  }
  submit.disabled = true;
  submit.setAttribute('aria-busy', 'true');
});
window.addEventListener('pageshow', () => {
  submit.disabled = false;
  submit.removeAttribute('aria-busy');
});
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
    action = "register" if register else "login"
    heading = "创建账号" if register else "登录工作台"
    intro = "设置邮箱和密码即可使用，无需验证邮箱。" if register else "查看任务进度，处理待确认事项。"
    label = "注册并登录" if register else "登录"
    other = "login" if register else "register"
    other_label = "返回登录" if register else "注册账号"
    return HTMLResponse(f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{heading} · AutoFinder</title><link rel="icon" type="image/svg+xml" href="{PREFIX}/favicon.svg">
<style>{STYLE}</style></head>
<body><main>
<div class="art"><img src="{PREFIX}/flight.jpg" alt=""></div>
<section><form method="post" action="{PREFIX}/account/{action}">
<a class="brand" href="{PREFIX}/"><img src="{PREFIX}/favicon.svg" alt="">AutoFinder</a>
<h1>{heading}</h1><p>{intro}</p>
<label for="email">邮箱</label>
<div class="field">{MAIL}
<input id="email" name="email" type="email" value="{html.escape(email)}" autocomplete="username"
       placeholder="name@example.com" required maxlength="254" aria-describedby="account-error">
</div>
<label for="password">密码</label>
<div class="field">{LOCK}
<input id="password" name="password" type="password" required minlength="8" maxlength="128"
       autocomplete="{'new-password' if register else 'current-password'}" aria-describedby="account-error"
       placeholder="{'至少 8 个字符' if register else '请输入密码'}">
<button id="toggle" type="button" aria-label="显示密码" hidden>{EYE}</button>
</div>
<div role="alert" id="account-error">{html.escape(message)}</div>
<button class="submit" type="submit">{label}{ARROW}</button>
<div class="switch">{'已有账号？' if register else '还没有账号？'}<a href="{PREFIX}/account/{other}">{other_label}</a></div>
<small>{SHIELD}每个账号独立保存设置和历史记录</small>
</form></section></main>
<script>{SCRIPT}</script></body></html>""", status_code=status, headers={"Cache-Control": "no-store"})


@app.exception_handler(RequestValidationError)
async def invalid_form(request: Request, exc):
    # Validation errors can otherwise include the submitted password.
    return page(request.url.path.endswith("/register"), "请检查邮箱地址，密码需为 8 至 128 个字符", 400)


@app.get("/account/login")
def login_page():
    return page()


@app.get("/account/register")
def register_page():
    return page(register=True)


@app.post("/account/register")
def register(email: str = Form(max_length=254), password: str = Form(min_length=8, max_length=128)):
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", email):
        return page(True, "请输入完整的邮箱地址", 400, email)
    salt = secrets.token_bytes(16)
    hashed_password = password_hash(password, salt)
    try:
        with closing(database()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            used = {row[0] for row in conn.execute("SELECT slot FROM users")}
            slot = next((i for i in range(1, MAX_ACCOUNTS + 1) if i not in used), None)
            if slot is None:
                return page(True, "暂时无法创建新账号，请稍后再试", 409, email)
            conn.execute("INSERT INTO users VALUES (?, ?, ?, ?)", (slot, email, salt, hashed_password))
    except sqlite3.IntegrityError:
        return page(True, "这个邮箱已经注册过了，请返回登录", 409, email)
    return start_session(slot)


@app.post("/account/login")
def login(email: str = Form(max_length=254), password: str = Form(max_length=128)):
    with closing(database()) as conn, conn:
        row = conn.execute("SELECT slot, salt, password FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not row or not hmac.compare_digest(password_hash(password, row[1]), row[2]):
            return page(message="邮箱或密码有误，请重新输入", status=401, email=email)
    return start_session(row[0])


def start_session(slot):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(database()) as conn, conn:
        conn.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (digest(token), slot, now + SESSION_AGE))
    response = RedirectResponse(f"{PREFIX}/", 303)
    response.set_cookie(COOKIE, token, max_age=SESSION_AGE, path=f"{PREFIX}/", secure=True, httponly=True, samesite="strict")
    return response


@app.post("/account/logout")
def logout(request: Request):
    with closing(database()) as conn, conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (digest(request.cookies.get(COOKIE, "")),))
    response = RedirectResponse(f"{PREFIX}/", 303)
    response.delete_cookie(COOKIE, path=f"{PREFIX}/", secure=True, httponly=True, samesite="strict")
    return response


@app.get("/verify")
def verify(request: Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return Response(status_code=401)
    with closing(database()) as conn:
        row = conn.execute("SELECT slot FROM sessions WHERE token=? AND expires>?", (digest(token), int(time.time()))).fetchone()
    if row is None or not 1 <= row[0] <= MAX_ACCOUNTS:
        return Response(status_code=401)
    return Response(status_code=204, headers={"X-Autojob-Port": str(18500 + row[0])})


@app.get("/preview")
def preview():
    # Unauthenticated visitors can sign in directly from /autofinder/.
    return page()
