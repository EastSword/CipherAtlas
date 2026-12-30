"""Local console accounts, opaque sessions and security events."""

import hashlib
import os
import re
import secrets
import time
import unicodedata
from http.cookies import CookieError, SimpleCookie

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from zxcvbn import zxcvbn

HASH = PasswordHasher()
TTL = 8 * 3600


def init(c, root):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY COLLATE NOCASE, verifier TEXT, role TEXT, enabled INT DEFAULT 1, failures INT DEFAULT 0, until_at INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, name TEXT, expires INT);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, actor TEXT, action TEXT, target TEXT, result TEXT);
    """)
    if unclaimed(c):
        path = root / "setup-code.txt"
        if not path.exists():
            with os.fdopen(
                os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
            ) as f:
                f.write(secrets.token_urlsafe(24))
    else:
        (root / "setup-code.txt").unlink(missing_ok=True)


def unclaimed(c):
    return not c.execute("SELECT 1 FROM users LIMIT 1").fetchone()


def audit(c, actor, action, target="", result="成功"):
    c.execute(
        "INSERT INTO audit(actor,action,target,result) VALUES(?,?,?,?)",
        (actor, action, str(target)[:600], result),
    )


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def identity(c, headers):
    jar = SimpleCookie()
    try:
        jar.load(headers.get("Cookie", ""))
    except CookieError:
        return None
    if "atlas" not in jar:
        return None
    return c.execute(
        """SELECT u.name,u.role,s.digest FROM sessions s JOIN users u ON u.name=s.name
                     WHERE digest=? AND expires>? AND enabled=1 AND until_at<=?""",
        (digest(jar["atlas"].value), time.time(), time.time()),
    ).fetchone()


def normalize(password):
    if not isinstance(password, str) or len(password) > 256:
        raise ValueError("密码长度超限")
    return unicodedata.normalize("NFC", password)


def strong(name, password):
    p = normalize(password)
    if (
        not 15 <= len(p) <= 128
        or not p.strip()
        or name.casefold() in p.casefold()
        or "cipheratlas" in p.casefold()
        or zxcvbn(p[:72], user_inputs=[name, "cipheratlas"])["score"] < 3
    ):
        raise ValueError(
            "请使用 15 至 128 个字符，避免包含用户名、产品名、常见短语和重复序列"
        )
    return HASH.hash(p)


def create(c, name, password, role):
    if (
        not re.fullmatch(r"[\w.-]{3,32}", name)
        or c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone()
    ):
        raise ValueError(
            "用户名已存在或格式不符，请用 3 至 32 个字母、数字、汉字或 . _ -"
        )
    c.execute(
        "INSERT INTO users(name,verifier,role) VALUES(?,?,?)",
        (name, strong(name, password), role),
    )


def check(c, name, password):
    row = c.execute(
        "SELECT * FROM users WHERE name=? AND enabled=1", (name,)
    ).fetchone()
    now = int(time.time())
    if not row or row["until_at"] > now:
        return None
    try:
        HASH.verify(row["verifier"], normalize(password))
    except VerificationError:
        failed = row["failures"] + 1
        c.execute(
            "UPDATE users SET failures=?,until_at=? WHERE name=?",
            (failed % 5, now + 900 if failed >= 5 else 0, name),
        )
        if failed >= 5:
            c.execute("DELETE FROM sessions WHERE name=?", (row["name"],))
            audit(c, row["name"], "登录保护", "暂停登录 15 分钟", "锁定")
        return None
    c.execute("UPDATE users SET failures=0,until_at=0 WHERE name=?", (name,))
    return row


def login(c, x, root, setup):
    c.execute("BEGIN IMMEDIATE")
    name = x["name"].strip()
    if setup:
        if not unclaimed(c) or not secrets.compare_digest(
            (root / "setup-code.txt").read_bytes(), x["code"].strip().encode()
        ):
            audit(c, "访客", "初始化", "", "失败")
            return None
        create(c, name, x["password"], "admin")
        audit(c, name, "创建管理员")
    else:
        user = check(c, name, x["password"])
        if not user:
            known = c.execute("SELECT name FROM users WHERE name=?", (name,)).fetchone()
            audit(c, known[0] if known else "访客", "登录", "", "失败")
            return None
        name = user["name"]
    key = secrets.token_urlsafe(32)
    c.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
    c.execute(
        "INSERT INTO sessions VALUES(?,?,?)",
        (digest(key), name, int(time.time()) + TTL),
    )
    audit(c, name, "登录")
    return key


def manage(c, user, action, x):
    name = user["name"]
    if action == "logout":
        c.execute("DELETE FROM sessions WHERE digest=?", (user["digest"],))
        audit(c, name, "退出")
    elif action == "password":
        if normalize(x["new"]) == normalize(x["password"]):
            raise ValueError("新密码不能与原密码相同")
        c.execute(
            "UPDATE users SET verifier=? WHERE name=?", (strong(name, x["new"]), name)
        )
        c.execute("DELETE FROM sessions WHERE name=?", (name,))
        audit(c, name, "修改密码")
    elif action == "reviewer":
        who = x["name"].strip()
        create(c, who, x["new"], "review")
        audit(c, name, "创建复核账号", who)
    elif action == "toggle":
        who = c.execute(
            "SELECT name,enabled FROM users WHERE name=? AND role='review'",
            (x["name"],),
        ).fetchone()
        if not who:
            raise ValueError("找不到复核账号")
        c.execute("UPDATE users SET enabled=1-enabled WHERE name=?", (who[0],))
        c.execute("DELETE FROM sessions WHERE name=?", (who[0],))
        audit(c, name, "停用账号" if who[1] else "启用账号", who[0])
    return {}
