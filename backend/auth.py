"""Local accounts. The browser only receives an opaque, revocable session token."""
import asyncio
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1] / "data"
COOKIE = "offerclaw_session"
TTL = 7 * 86400
router = APIRouter(prefix="/api/auth")
attempts = {}
hash_slots = asyncio.Semaphore(2)


def database():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    return sqlite3.connect(ROOT / "accounts.sqlite3")


def initialize():
    with closing(database()) as db:
        (ROOT / "accounts.sqlite3").chmod(0o600)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users(
              id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
              salt BLOB NOT NULL, password BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
              digest BLOB PRIMARY KEY, uid TEXT NOT NULL REFERENCES users(id),
              expires INTEGER NOT NULL);
        """)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def view_marker(token):
    """Identify the session that opened a tab. This cannot authenticate a request."""
    return hashlib.sha256(b"mistfold-view:" + token.encode()).hexdigest()[:32]


def identify(token):
    if not token:
        return None
    with closing(database()) as db:
        return db.execute(
            "SELECT id,email FROM sessions JOIN users ON uid=id WHERE digest=? AND expires>?",
            (digest(token), time.time()),
        ).fetchone()


def same_origin(connection):
    origin = connection.headers.get("origin")
    if not origin:
        return connection.scope["type"] == "http"
    try:
        parsed = urlsplit(origin)
        return parsed.scheme in ("http", "https") and parsed.netloc == connection.headers.get("host")
    except ValueError:
        return False


class Credentials(BaseModel):
    email: str
    password: str


def derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=67108864)


@router.post("/register")
@router.post("/login")
async def authenticate(data: Credentials, request: Request, response: Response):
    email = data.email.strip().lower()
    register = request.url.path.endswith("/register")
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", email):
        raise HTTPException(400, "请输入有效的邮箱地址")
    if not 8 <= len(data.password) <= 128:
        raise HTTPException(400, "密码需要 8 至 128 个字符")

    now = time.monotonic()
    queue = attempts.setdefault(request.client.host if request.client else "local", deque())
    while queue and queue[0] < now - 60:
        queue.popleft()
    if len(queue) >= 20:
        raise HTTPException(429, "尝试次数过多，请一分钟后重试")
    queue.append(now)
    with closing(database()) as db:
        row = db.execute("SELECT id,salt,password FROM users WHERE email=?", (email,)).fetchone()
        salt = secrets.token_bytes(16) if register or not row else row[1]
        async with hash_slots:
            key = await asyncio.to_thread(derive, data.password, salt)
        with db:
            if register:
                uid = secrets.token_hex(16)
                try:
                    db.execute("INSERT INTO users VALUES(?,?,?,?)", (uid, email, salt, key))
                except sqlite3.IntegrityError:
                    raise HTTPException(409, "该邮箱已注册，请直接登录")
            else:
                if not row or not hmac.compare_digest(row[2], key):
                    raise HTTPException(401, "邮箱或密码不正确")
                uid = row[0]
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?",
                       (time.time(), digest(request.cookies.get(COOKIE, ""))))
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), uid, int(time.time()) + TTL))
    response.set_cookie(COOKIE, token, max_age=TTL, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https" or request.headers.get("origin","").startswith("https://"))
    return {"email": email}


@router.get("/me")
async def me(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    user = identify(token)
    if user:
        response.headers["X-Mistfold-Session"] = view_marker(token)
    return {"email": user[1] if user else None}


@router.post("/logout")
async def logout(request: Request, response: Response):
    with closing(database()) as db, db:
        db.execute("DELETE FROM sessions WHERE digest=?", (digest(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE)
    return {"success": True}
