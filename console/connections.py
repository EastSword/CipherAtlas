"""Read-only repository discovery. Never follow a URL supplied by an API response."""

import ipaddress
import json
import os
import re
import socket
import subprocess
import uuid
from urllib.parse import urlencode, urlsplit

import httpx
import keyring

SERVICE = "CipherAtlas"
GITHUB = "github.com"
CLI = object()


# Preserve the host-only keys of existing HTTPS accounts. A plaintext origin
# always has an explicit scheme, including when its hostname is identical.
def origin(host):
    return host if host.startswith("http://") else "https://" + host


def site_key(address):
    address = address.strip()
    if len(address) > 280 or not re.fullmatch(
        r"(?i)(?:https?://)?[a-z0-9.-]+(?::[0-9]{1,5})?/?", address
    ):
        raise ValueError("请输入 GitLab 根地址，不含账号、仓库路径或查询参数")
    p = urlsplit(address if "://" in address else "https://" + address)
    hostname = p.hostname
    if (
        not hostname
        or len(hostname) > 253
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in hostname.split(".")
        )
    ):
        raise ValueError("GitLab 主机名不正确")
    try:
        port = p.port
    except ValueError:
        raise ValueError("端口应为 1 至 65535") from None
    if port == 0:
        raise ValueError("端口应为 1 至 65535")
    if p.scheme == "http" and hostname in {GITHUB, "gitlab.com", "api.github.com"}:
        raise ValueError("公共托管平台只允许 HTTPS")
    if port and port != (80 if p.scheme == "http" else 443):
        hostname += ":" + str(port)
    return ("http://" if p.scheme == "http" else "") + hostname


def defaults():
    values = [GITHUB, "gitlab.com"]
    custom = os.getenv("CG_GITLAB_HOST", "")
    if custom:
        try:
            key = site_key(custom)
        except ValueError:
            return values
        if key not in values:
            values.append(key)
    return values


def hosts(c=None):
    values = defaults()
    if c is not None:
        values.extend(
            row[0]
            for row in c.execute("SELECT host FROM gitlab_sites ORDER BY host")
            if row[0] not in values
        )
    return values


INTRANET = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
)


def private_target(host):
    """Resolve once per operation and connect to the checked IPv4 address directly."""
    p = urlsplit(host)
    try:
        answers = socket.getaddrinfo(
            p.hostname, p.port or 80, socket.AF_INET, socket.SOCK_STREAM
        )
    except OSError:
        raise ValueError("无法解析内网 GitLab，请检查域名、内网或 VPN") from None
    addresses = [ipaddress.ip_address(a[4][0]) for a in answers]
    if not addresses or any(not any(ip in net for net in INTRANET) for ip in addresses):
        raise ValueError("HTTP 只允许内网 IPv4 或回环地址，公网请使用 HTTPS")
    return str(addresses[0])


def register(c, x):
    host = site_key(x["address"])
    if host in defaults():
        raise ValueError("此站点已在托管平台列表中")
    if host.startswith("http://"):
        if x.get("allow_http") is not True:
            raise ValueError("请确认 HTTP 明文传输风险")
        private_target(host)
    c.execute("INSERT OR IGNORE INTO gitlab_sites(host) VALUES(?)", (host,))
    return {"host": host}


def unregister(c, x):
    host = x["host"]
    if c.execute("SELECT 1 FROM accounts WHERE host=?", (host,)).fetchone():
        raise ValueError("请先移除这个站点的托管连接")
    prefix = origin(host) + "/"
    if c.execute(
        """SELECT 1 FROM runs WHERE instr(url,?)=1 AND state IN ('排队中','下载中','扫描中')
                    UNION ALL SELECT 1 FROM schedules WHERE instr(url,?)=1""",
        (prefix, prefix),
    ).fetchone():
        raise ValueError("请先停用站点的扫描计划，并等待当前任务结束")
    if not c.execute("DELETE FROM gitlab_sites WHERE host=?", (host,)).rowcount:
        raise ValueError("站点不存在")
    return {"host": host}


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


def secret(account, c):
    if account["host"] not in hosts(c):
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


def request(host, token, route, c):
    if host not in hosts(c) or not token:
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
            url = origin(host) + "/api/v4/" + route
            headers = {"PRIVATE-TOKEN": token}
            if host.startswith("http://"):
                ip = private_target(host)
                target = urlsplit(host)
                url = f"http://{ip}:{target.port or 80}/api/v4/" + route
                headers["Host"] = target.netloc
        with httpx.Client(
            timeout=20, follow_redirects=False, trust_env=not host.startswith("http://")
        ) as client:
            response = client.get(url, headers=headers)
            if response.is_redirect:
                raise ValueError("站点返回重定向，请改用 GitLab 最终根地址")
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
    if host not in hosts(c) or kind not in ("gh", "pat"):
        raise ValueError("无效连接")
    if host.startswith("http://") and x.get("allow_http") is not True:
        raise ValueError("使用 HTTP 前请确认令牌明文传输风险")
    token = CLI if kind == "gh" else x["token"].strip()
    user = request(host, token, "user", c)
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
    if not row or row["host"] not in hosts(c):
        raise ValueError("请重新选择连接")
    if url and not url.startswith(origin(row["host"]) + "/"):
        raise ValueError("仓库和令牌的协议、主机或端口不一致，请分开导入")
    return row


def verify(a, c):
    token = secret(a, c)
    if token is CLI and request(a["host"], token, "user", c)["login"] != a["login"]:
        raise ValueError("GitHub CLI 当前账号已切换，请重新连接")
    return token


def repos(c, x, check):
    a = account(c, x["id"])
    host = a["host"]
    token = verify(a, c)
    page = int(x.get("page", 1))
    if not 1 <= page <= 10000:
        raise ValueError("页码不正确")
    route = (
        "user/repos?sort=full_name&"
        if host == GITHUB
        else "projects?membership=true&order_by=id&sort=asc&"
    )
    items = request(host, token, route + urlencode({"per_page": 100, "page": page}), c)
    found = []
    for item in items:
        path = item["full_name" if host == GITHUB else "path_with_namespace"]
        try:
            url = check(origin(host) + "/" + path, "", c)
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
