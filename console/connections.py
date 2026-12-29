"""Read-only repository discovery. Never follow a URL supplied by an API response."""

import json
import os
import re
import subprocess
import uuid
from urllib.parse import urlencode, urlsplit

import httpx
import keyring

SERVICE = "CipherAtlas"
GITHUB = "github.com"
CLI = object()


def hosts():
    values = [GITHUB, "gitlab.com"]
    custom = os.getenv("CG_GITLAB_HOST", "")
    if (
        custom
        and custom not in values
        and re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", custom)
    ):
        values.append(custom)
    return values


def store():
    backend = keyring.get_keyring()
    if backend.__class__.__module__ not in {
        "keyring.backends.macOS",
        "keyring.backends.SecretService",
        "keyring.backends.Windows",
        "keyring.backends.kwallet",
    }:
        raise ValueError("系统钥匙串不可用，请改用临时令牌")
    return backend


def secret(account):
    if account["host"] not in hosts():
        raise ValueError("连接主机已不在配置中")
    if account["kind"] == "gh":
        return CLI
    try:
        token = store().get_password(SERVICE, account["id"])
    except (keyring.errors.KeyringError, ValueError, RuntimeError, OSError):
        token = None
    if not token:
        raise ValueError("无法读取令牌，请解锁系统钥匙串或更新连接")
    return token


def request(host, token, route):
    if host not in hosts() or not token:
        raise ValueError("需要受信站点和令牌")
    try:
        if token is CLI:
            if host != GITHUB:
                raise ValueError("GitHub CLI 只能访问 github.com")
            result = subprocess.run(
                ["gh", "api", "--hostname", GITHUB, route],
                capture_output=True,
                timeout=30,
                check=True,
            )
            return json.loads(result.stdout)
        if host == GITHUB:
            url = "https://api.github.com/" + route
            headers = {"Authorization": "Bearer " + token}
        else:
            url = f"https://{host}/api/v4/" + route
            headers = {"PRIVATE-TOKEN": token}
        with httpx.Client(timeout=20, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            if response.status_code in (401, 403):
                raise ValueError("令牌失效或权限不足，请检查 API 读取权限与组织授权")
            if response.status_code == 429:
                raise ValueError("平台限流，请稍后再试")
            response.raise_for_status()
            return response.json()
    except (
        httpx.HTTPError,
        subprocess.SubprocessError,
        OSError,
        UnicodeError,
        json.JSONDecodeError,
    ):
        raise ValueError("未能访问托管平台，请检查网络、登录状态及 API 权限") from None


def connect(c, x):
    host = x["host"]
    kind = x.get("kind", "pat")
    if host not in hosts() or kind not in ("gh", "pat"):
        raise ValueError("无效连接")
    token = CLI if kind == "gh" else x["token"].strip()
    user = request(host, token, "user")
    login = user["login" if host == GITHUB else "username"]
    prior = c.execute(
        "SELECT id FROM accounts WHERE host=? AND login=? AND kind=?",
        (host, login, kind),
    ).fetchone()
    uid = prior[0] if prior else uuid.uuid4().hex
    if kind == "pat":
        try:
            store().set_password(SERVICE, uid, token)
        except (keyring.errors.KeyringError, ValueError, RuntimeError, OSError):
            raise ValueError("未能保存到系统钥匙串，已取消连接") from None
    c.execute(
        "INSERT OR IGNORE INTO accounts VALUES (?,?,?,?)", (uid, host, login, kind)
    )
    return {"id": uid, "host": host, "login": login}


def account(c, uid, url=None):
    row = c.execute("SELECT * FROM accounts WHERE id=?", (uid,)).fetchone()
    if not row or row["host"] not in hosts():
        raise ValueError("请重新选择连接")
    if url and urlsplit(url).netloc != row["host"]:
        raise ValueError("仓库与所选令牌不属于同一主机，请分开导入")
    return row


def verify(a):
    token = secret(a)
    if token is CLI and request(a["host"], token, "user")["login"] != a["login"]:
        raise ValueError("GitHub CLI 当前账号已切换，请重新连接")
    return token


def repos(c, x, check):
    a = account(c, x["id"])
    host = a["host"]
    token = verify(a)
    page = int(x.get("page", 1))
    if not 1 <= page <= 10000:
        raise ValueError("页码不正确")
    route = (
        "user/repos?sort=full_name&"
        if host == GITHUB
        else "projects?membership=true&order_by=id&sort=asc&"
    )
    items = request(host, token, route + urlencode({"per_page": 100, "page": page}))
    found = []
    for item in items:
        path = item["full_name" if host == GITHUB else "path_with_namespace"]
        try:
            url = check("https://" + host + "/" + path, "")
        except ValueError:
            continue
        found.append(
            {
                "url": url,
                "private": item.get("private", item.get("visibility") != "public"),
                "branch": item.get("default_branch"),
            }
        )
    return {"items": found, "more": len(items) == 100}


def forget(c, uid):
    a = c.execute("SELECT * FROM accounts WHERE id=?", (uid,)).fetchone()
    if not a:
        raise ValueError("连接不存在")
    if c.execute(
        "SELECT 1 FROM runs WHERE account=? AND state IN ('排队中','下载中','扫描中')",
        (uid,),
    ).fetchone():
        raise ValueError("有关联任务正在执行，请稍后移除")
    if a["kind"] == "pat":
        try:
            backend = store()
            if backend.get_password(SERVICE, uid) is not None:
                backend.delete_password(SERVICE, uid)
        except (keyring.errors.KeyringError, ValueError, RuntimeError, OSError):
            raise ValueError("无法清除钥匙串中的令牌，请解锁后重试") from None
    c.execute("DELETE FROM schedules WHERE account=?", (uid,))
    c.execute("DELETE FROM accounts WHERE id=?", (uid,))
    return {}
