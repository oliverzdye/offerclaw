import hashlib
import hmac
import html
import os
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
STYLE = """<style>
*{box-sizing:border-box} body{margin:0;background:#0a0a12;color:#f3f4fa;font:16px system-ui,sans-serif}
a{color:#00e5cc;text-decoration:none} h1{margin:16px 0} p,small{color:#a6a7bb}
.brand{font-size:22px;font-weight:750;color:#f3f4fa}
main,aside,article,.metrics div{background:#12121e;border:1px solid #2a2a3d;border-radius:16px;padding:24px}
main{max-width:420px;margin:10vh auto;width:calc(100% - 32px)}
label,input,button,small{display:block;width:100%} input,button,.button{padding:11px 15px;border-radius:9px}
input{margin:7px 0 18px;background:#191929;border:1px solid #35354c;color:#fff}
button,.button{background:#00e5cc;color:#071715;border:0;font:inherit;font-weight:650;display:inline-block;cursor:pointer}
button{margin:0 0 18px} header{display:flex;justify-content:space-between;align-items:center;padding:16px 5%;border-bottom:1px solid #2a2a3d}
nav{display:flex;align-items:center;gap:20px}.workspace{display:grid;grid-template-columns:210px 1fr;gap:24px;max-width:1200px;margin:30px auto;padding:0 16px}
.metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.metrics strong{display:block;margin-top:12px;font-size:24px}
@media(max-width:650px){.workspace{display:block}aside{display:none}.metrics div{padding:10px}}
</style>"""

PREFIX = "/dayfold"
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


def page(register=False, message="", status=200):
    action = "register" if register else "login"
    label = "注册" if register else "登录"
    other = "login" if register else "register"
    other_label = "返回登录" if register else "注册账号"
    hint = "<small>至少 8 个字符</small>" if register else ""
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{label} · Dayfold</title>
{STYLE}
<main><a class="brand" href="{PREFIX}/">Dayfold</a><h1>{label}</h1><p role="status">{html.escape(message)}</p>
<form method="post" action="{PREFIX}/account/{action}">
<label>邮箱<input type="email" name="email" autocomplete="username" required maxlength="254"></label>
<label>密码{hint}<input type="password" name="password" autocomplete="{'new-password' if register else 'current-password'}" required minlength="8" maxlength="128"></label>
<button>{label}</button></form><a href="{PREFIX}/account/{other}">{other_label}</a></main></html>""", status_code=status)


@app.get("/account/login")
def login_page():
    return page()


@app.get("/account/register")
def register_page():
    return page(register=True)


@app.post("/account/register")
def register(email: str = Form(max_length=254), password: str = Form(min_length=8, max_length=128)):
    email = email.strip().lower()
    if "@" not in email:
        return page(True, "请输入有效邮箱。", 400)
    salt = secrets.token_bytes(16)
    hashed_password = password_hash(password, salt)
    try:
        with closing(database()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            used = {row[0] for row in conn.execute("SELECT slot FROM users")}
            slot = next((i for i in range(1, MAX_ACCOUNTS + 1) if i not in used), None)
            if slot is None:
                return page(True, "50 个注册名额已满。", 409)
            conn.execute("INSERT INTO users VALUES (?, ?, ?, ?)", (slot, email, salt, hashed_password))
    except sqlite3.IntegrityError:
        return page(True, "该邮箱已注册。", 409)
    return start_session(slot)


@app.post("/account/login")
def login(email: str = Form(max_length=254), password: str = Form(max_length=128)):
    with closing(database()) as conn, conn:
        row = conn.execute("SELECT slot, salt, password FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not row or not hmac.compare_digest(password_hash(password, row[1]), row[2]):
            return page(message="邮箱或密码有误。", status=401)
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
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Dayfold · 日常工作台</title>
{STYLE}<header><a class="brand" href="{PREFIX}/">Dayfold</a><nav>
<a href="{PREFIX}/account/login">登录</a><a class="button" href="{PREFIX}/account/register">注册</a>
</nav></header><section class="workspace"><aside><h2>工作台</h2><p>任务概览</p><p>历史记录</p><p>搜索设置</p></aside>
<article><h1>日常工作台</h1><p>集中管理任务、待确认事项和历史记录。</p>
<div class="metrics"><div>已完成<strong>—</strong></div><div>待审核<strong>—</strong></div><div>历史记录<strong>—</strong></div></div>
<p>登录后查看并管理你的工作台。</p><a class="button" href="{PREFIX}/account/login">登录工作台</a>
</article></section></html>""")
