"""Authenticated local review console. Only scan explicit repositories."""

import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections import defaultdict
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import access
import artifacts
import compare
import connections
import governance
import inventory
import jobs
import lineage
import policy
import reports
from cryptogrep.scanner import create_scanner
from loguru import logger

logger.remove()
BASE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CG_DATA", BASE.parent / "data")).resolve()
PORT = int(os.getenv("CG_PORT", "8765"))
HOST = f"127.0.0.1:{PORT}"
TRIAL = os.getenv("CG_TRIAL") == "1"
os.umask(0o077)
ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)


@contextmanager
def db():
    c = sqlite3.connect(ROOT / "catalog.sqlite", timeout=15)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,url TEXT,ref TEXT,sha TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP,state TEXT,files INT DEFAULT 0,skipped INT DEFAULT 0);
        CREATE TABLE IF NOT EXISTS hits(id INTEGER PRIMARY KEY,run INT,path TEXT,line INT,col INT,symbol TEXT,lib TEXT,alg TEXT,op TEXT);
        CREATE INDEX IF NOT EXISTS by_run ON hits(run);
        CREATE TABLE IF NOT EXISTS edits(id INTEGER PRIMARY KEY,hit INT,alg TEXT,status TEXT,note TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS by_hit ON edits(hit,id);
        CREATE VIEW IF NOT EXISTS current_hits AS SELECT h.*,coalesce(e.alg,h.alg) effective,coalesce(e.status,'待复核') status,coalesce(e.note,'') note,coalesce(e.id,0) rev FROM hits h LEFT JOIN edits e ON e.id=(SELECT max(id) FROM edits WHERE hit=h.id);
        UPDATE runs SET state='上次扫描中断' WHERE state IN ('下载中','扫描中');
        """)

        jobs.init(c)
        inventory.init(c)
        artifacts.init(c)
        governance.init(c)
        access.init(c)
    inventory.cleanup(db, ROOT)


def check(url, ref, c=None):
    if len(url) > 500 or any(ord(ch) < 32 for ch in url):
        raise ValueError("无效的地址")
    p = urlsplit(url)
    if (
        p.scheme not in {"http", "https"}
        or not p.netloc
        or p.query
        or p.fragment
        or "?" in url
        or "#" in url
    ):
        raise ValueError("请填写已配置的仓库根地址，不含凭据、参数或片段")
    host = connections.site_key(p.scheme + "://" + p.netloc)
    if c is None:
        with db() as local:
            trusted = connections.hosts(local)
    else:
        trusted = connections.hosts(c)
    if host not in trusted:
        raise ValueError("请先在「托管连接」添加自建 GitLab，协议、主机和端口必须一致")
    parts = p.path.strip("/").removesuffix(".git").split("/")
    if (
        len(parts) < 2
        or (host == "github.com" and len(parts) != 2)
        or any(not re.fullmatch(r"[\w.][\w.-]*", s) or s in (".", "..") for s in parts)
    ):
        raise ValueError("请填写仓库根地址")
    if ref and (not re.fullmatch(r"[\w][\w./-]{0,180}", ref) or ".." in ref):
        raise ValueError("分支或标签格式错误")
    return connections.origin(host) + "/" + "/".join(parts)


def clone(url, ref, token, dest):
    if check(url, ref) != url:
        raise ValueError("请使用已配置的仓库地址")
    p = urlsplit(url)
    if token is connections.CLI and p.netloc != connections.GITHUB:
        raise ValueError("GitHub CLI 只能访问 github.com")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(ROOT),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": p.scheme,
        "LC_ALL": "C",
    }
    transport = []
    if p.scheme == "http":
        transport = ["-c", "http.proxy="]
    else:
        proxy = subprocess.run(
            ["git", "config", "--global", "--get-urlmatch", "http.proxy", url],
            capture_output=True,
            check=False,
            text=True,
        ).stdout.strip()
        if os.getenv("GIT_SSL_CAINFO"):
            env["GIT_SSL_CAINFO"] = os.environ["GIT_SSL_CAINFO"]
        if proxy:
            env["HTTPS_PROXY"] = proxy
    helper = "credential.helper="
    if token is connections.CLI:
        helper = "credential.helper=!gh auth git-credential"
        env["GH_CONFIG_DIR"] = os.environ.get(
            "GH_CONFIG_DIR", str(Path.home() / ".config/gh")
        )
        env["GH_PROMPT_DISABLED"] = "1"
    elif token:
        env.update(
            GIT_ASKPASS=str(BASE / "askpass.sh"),
            CG_LOGIN="x-access-token"
            if url.startswith("https://github.com/")
            else "oauth2",
            CG_PASS=token,
        )
    cmd = [
        "git",
        "-c",
        "credential.helper=",
        "-c",
        helper,
        "-c",
        "http.followRedirects=false",
        "-c",
        "core.hooksPath=/dev/null",
        *transport,
        "clone",
        "--quiet",
        "--depth=1",
        "--single-branch",
        "--no-tags",
    ]
    if ref:
        cmd += ["--branch", ref]
    subprocess.run(
        cmd + ["--", url + ".git", str(dest)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=900,
        check=True,
        cwd=ROOT,
    )


def scan(i, url, ref, token):
    dest = ROOT / str(i)
    stage = "下载失败，请检查地址、分支、权限与网络"
    try:
        clone(url, ref, token, dest)
        token = ""
        sha = subprocess.check_output(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], text=True
        ).strip()
        stage = "扫描失败，请检查语法包与项目大小"
        with db() as c:
            c.execute("UPDATE runs SET state='扫描中',sha=? WHERE id=?", (sha, i))
        out = subprocess.run(
            [sys.executable, str(BASE / "server.py"), "worker", str(i)],
            capture_output=True,
            timeout=480,
            check=True,
        )
        files, skipped, rows, documents = json.loads(out.stdout)
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            last = c.execute(
                "SELECT max(last,coalesce((SELECT max(id) FROM hits),0)) FROM highwater WHERE name='hits'"
            ).fetchone()[0]
            c.executemany(
                "INSERT INTO hits(id,run,path,line,col,symbol,lib,alg,op,module,detail,engine_alg) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ((last + n, *row) for n, row in enumerate(rows, 1)),
            )
            reports.save(c, i, documents)
            c.execute(
                "UPDATE runs SET state=?,files=?,skipped=? WHERE id=?",
                ("完成" if files else "无支持的源文件", files, skipped, i),
            )
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        if stage.startswith("下载失败"):
            shutil.rmtree(dest, ignore_errors=True)
        with db() as c:
            c.execute("UPDATE runs SET state=? WHERE id=?", (stage, i))


def worker(i, extended=False, history=False):
    ext = {suffix: lang for suffix, (lang, _) in lineage.grammars().items()}
    with db() as c:
        version = c.execute("SELECT policy FROM runs WHERE id=?", (i,)).fetchone()[0]
        rules = {
            tuple(r["key"]): r["alg"] for r in policy.snapshot(c, version)["changes"]
        }
    ext = {k: v for k, v in ext.items() if (v, "", "", "") not in rules}
    root = ROOT / str(i)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("扫描目录不可用")
    paths = []
    skipped = 0
    if history:
        with db() as c:
            old = [
                dict(h)
                for h in c.execute("SELECT * FROM hits WHERE run=? ORDER BY id", (i,))
            ]
        wanted = {h["path"] for h in old}
    else:
        wanted = None
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git" and not (Path(base) / d).is_symlink()]
        for f in files:
            p = Path(base) / f
            if p.suffix not in ext or (
                wanted is not None and str(p.relative_to(root)) not in wanted
            ):
                continue
            if p.is_symlink() or p.stat().st_size > 4000000:
                skipped += 1
            else:
                paths.append(p)
    rows, findings = [], []
    checker = reports.checks()
    if paths:
        scanner = create_scanner(sorted({ext[p.suffix] for p in paths}))
        result = scanner.scan(sorted(paths))
        skipped += len(result.unreadable)
        for h in result.findings:
            loc = h.location
            alg = policy.apply(rules, ext[loc.file.path.suffix], h)
            if not alg:
                continue
            findings.append(h)
            rows.append(
                {
                    "path": str(loc.file.path.relative_to(root)),
                    "line": loc.start_line,
                    "col": loc.start_column,
                    "symbol": h.symbol,
                    "lib": h.library,
                    "alg": alg,
                    "op": h.columns.operation or "—",
                    "module": h.module,
                    "engine_alg": h.columns.algorithm or "未知",
                    "info": reports.facts(h, checker, root),
                }
            )
        paths = list(set(paths) - set(result.unreadable))
    fields = ("path", "line", "col", "symbol", "lib", "alg", "op", "module")
    verified = True
    if history:
        # Link evidence only to an identical saved finding. Never change a review.
        def signature(r):
            return tuple(r[k] for k in fields[:-1])

        index = defaultdict(list)
        for r in rows:
            index[signature(r)].append(r)
        verified = len(old) == len(rows)
        for h in old:
            matches = index[signature(h)]
            if matches and (not h["module"] or matches[-1]["module"] == h["module"]):
                match = matches.pop()
                h.update(
                    info=match["info"],
                    module=match["module"],
                    engine_alg=match["engine_alg"],
                )
            else:
                verified = False
                h["engine_alg"] = ""
        rows = old
    lineage.analyze(root, rows)
    documents = reports.native(root, findings) if verified and extended else {}
    if history:
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM runs WHERE id=? AND state='完成'", (i,)
            ).fetchone():
                return
            c.executemany(
                "UPDATE hits SET detail=? WHERE id=? AND run=? AND detail IS NULL",
                [(json.dumps(h["info"]), h["id"], i) for h in rows],
            )
            reports.save(c, i, documents)
            access.audit(c, "本机分析", "补充静态证据", f"#{i} · {len(rows)} 条")
        return
    raw = [
        [i, *(h[k] for k in fields), json.dumps(h["info"]), h["engine_alg"]]
        for h in rows
    ]
    payload = [len(paths), skipped, raw]
    if extended:
        payload.append(documents)
    print(json.dumps(payload))


def backfill():
    with db() as c:
        ids = [
            r[0]
            for r in c.execute("""SELECT r.id FROM runs r WHERE r.state='完成' AND
            (EXISTS(SELECT 1 FROM hits h WHERE h.run=r.id AND h.detail IS NULL)
            OR (NOT EXISTS(SELECT 1 FROM hits h WHERE h.run=r.id)
            AND NOT EXISTS(SELECT 1 FROM reports d WHERE d.run=r.id))) ORDER BY r.id DESC""")
        ]
    for i in ids:
        try:
            subprocess.run(
                [sys.executable, str(BASE / "server.py"), "enrich", str(i)],
                check=True,
                timeout=480,
                capture_output=True,
            )
        except (subprocess.SubprocessError, OSError):
            print(f"历史分析 #{i} 未完成", file=sys.stderr)


def revise(x, actor="本机"):
    alg = x["alg"].strip()
    note = x["note"].strip()
    status = x["status"]
    if (
        not 0 < len(alg) <= 100
        or not 0 < len(note) <= 500
        or status not in ["已确认", "已修订", "误报", "待复核"]
    ):
        raise ValueError("请填写算法和复核理由")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        h = c.execute(
            "SELECT * FROM current_hits WHERE id=?", (int(x["id"]),)
        ).fetchone()
        if not h or h["rev"] != int(x["rev"]):
            raise ValueError("记录已更新，请刷新")
        if status == "已确认" and alg != h["effective"]:
            status = "已修订"
        access.audit(c, actor, "复核调用", f"#{h['run']} · 命中 {h['id']} · {status}")
        c.execute(
            "INSERT INTO edits(hit,alg,status,note) VALUES(?,?,?,?)",
            (h["id"], alg, status, note),
        )


def query(route):
    with db() as c:
        if m := re.fullmatch(r"/api/govern/(\d+)", route):
            c.execute("BEGIN")
            return governance.summary(c, int(m[1]))
        if route == "/api/orgs":
            return [
                dict(r)
                for r in c.execute(
                    "SELECT o.*,count(p.url) projects FROM orgs o LEFT JOIN projects p ON p.org=o.id GROUP BY o.id ORDER BY o.id"
                )
            ]
        if m := re.fullmatch(r"/api/org/(\d+)", route):
            c.execute("BEGIN")
            summary = inventory.summary(c, int(m[1]))
            summary["rows"] = [lineage.present(h) for h in summary["rows"]]
            return summary
        if route == "/api/rules":
            return policy.overview(c)
        if route == "/api/users":
            return [dict(r) for r in c.execute("SELECT name,role,enabled FROM users")]
        if m := re.fullmatch(r"/api/audit/(\d{1,9})", route):
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM audit WHERE id<? ORDER BY id DESC LIMIT 101",
                    (int(m[1]) or 999999999,),
                )
            ]
        if route == "/api/settings":
            return {
                "hosts": connections.hosts(c),
                "sites": [
                    r[0]
                    for r in c.execute("SELECT host FROM gitlab_sites ORDER BY host")
                ],
                "gh": not TRIAL and bool(shutil.which("gh")),
                "accounts": [dict(r) for r in c.execute("SELECT * FROM accounts")],
                "schedules": [
                    dict(r) for r in c.execute("SELECT * FROM schedules ORDER BY due")
                ],
            }
        if pair := re.fullmatch(r"/api/diff/(\d+)/(\d+)", route):
            return compare.compare(c, int(pair[1]), int(pair[2]))
        if route == "/api/runs":
            return [
                dict(r)
                for r in c.execute(
                    """SELECT r.*,coalesce(p.org,0) org,count(h.id) total,count(distinct CASE WHEN h.status!='误报' AND h.effective!='未知' THEN h.effective END) kinds FROM runs r LEFT JOIN projects p ON p.url=r.url LEFT JOIN current_hits h ON r.id=h.run GROUP BY r.id ORDER BY r.id DESC"""
                )
            ]
        if match := re.fullmatch(r"/api/source/(\d+)", route):
            hit = c.execute(
                "SELECT * FROM hits WHERE id=?", (int(match[1]),)
            ).fetchone()
            if not hit:
                raise ValueError("无效记录")
            folder = ROOT / str(hit["run"])
            source = folder / hit["path"]
            if (
                not source.resolve().is_relative_to(folder)
                or not source.is_file()
                or source.stat().st_size > 4000000
            ):
                raise ValueError("文件不可用")
            lines = source.read_text(errors="replace").splitlines()
            return [
                [n, lines[n - 1][:500]]
                for n in range(
                    max(1, hit["line"] - 2), min(len(lines), hit["line"] + 2) + 1
                )
            ]
        m = re.fullmatch(r"/api/(run|history)/(\d+)", route)
        if not m:
            raise ValueError("无效地址")
        if m[1] == "run":
            return [
                lineage.present(h)
                for h in c.execute(
                    "SELECT * FROM current_hits WHERE run=? ORDER BY path,line,col",
                    (int(m[2]),),
                )
            ]
        return [
            dict(h)
            for h in c.execute(
                "SELECT * FROM edits WHERE hit=? ORDER BY id DESC", (int(m[2]),)
            )
        ]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200, mime="application/json"):
        data = (
            obj
            if isinstance(obj, bytes)
            else json.dumps(obj, ensure_ascii=False).encode()
        )
        self.send_response(status)
        for k, v in {
            "Content-Type": mime + "; charset=utf-8",
            "Content-Length": str(len(data)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            "Cross-Origin-Resource-Policy": "same-origin",
        }.items():
            self.send_header(k, v)
        if hasattr(self, "cookie"):
            self.send_header(
                "Set-Cookie",
                f"{access.COOKIE}={self.cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={access.TTL if self.cookie else 0}",
            )
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != HOST:
            return self.reply({}, 403)
        files = {
            "/": ("index.html", "text/html"),
            "/icon.svg": ("icon.svg", "image/svg+xml"),
            "/workspace.js": ("workspace.js", "text/javascript"),
            "/workspace.css": ("workspace.css", "text/css"),
            "/explore.js": ("explore.js", "text/javascript"),
            "/explore.css": ("explore.css", "text/css"),
            "/guide.js": ("guide.js", "text/javascript"),
            "/artifacts.js": ("artifacts.js", "text/javascript"),
            "/artifacts.css": ("artifacts.css", "text/css"),
            "/guide.css": ("guide.css", "text/css"),
            "/govern.js": ("govern.js", "text/javascript"),
            "/govern.css": ("govern.css", "text/css"),
            "/app.js": ("app.js", "text/javascript"),
            "/platform.js": ("platform.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
        }
        if self.path in files:
            file, mime = files[self.path]
            return self.reply((BASE / file).read_bytes(), 200, mime)
        try:
            with db() as c:
                user = access.identity(c, self.headers)
                if self.path == "/api/session":
                    return self.reply(
                        {
                            **(
                                {"guide": access.guide(c, user["name"])}
                                if user and user["role"] == "admin"
                                else {}
                            ),
                            **({"trial": True} if TRIAL else {}),
                            "setup": access.unclaimed(c),
                            "name": user["name"] if user else None,
                            "role": user["role"] if user else None,
                        }
                    )
                if not user:
                    return self.reply({"error": "请先登录"}, 401)
                if user["role"] != "admin" and self.path.startswith(
                    ("/api/settings", "/api/audit", "/api/users")
                ):
                    return self.reply({"error": "仅管理员可用"}, 403)
                if re.fullmatch(r"/api/source/\d+", self.path):
                    access.audit(c, user["name"], "查看源码", self.path.split("/")[-1])
            self.reply(query(self.path))
        except ValueError:
            self.reply({}, 404)

    def do_POST(self):
        if (
            self.headers.get("Host") != HOST
            or self.headers.get("Origin") != "http://" + HOST
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.reply({}, 403)
        actor = "访客"
        audit_target = ""
        action = self.path.removeprefix("/api/")
        if not self.path.startswith("/api/") or action not in {
            *governance.ACTIONS,
            *artifacts.ACTIONS,
            "guide",
            "trace",
            "setup",
            "login",
            "logout",
            "password",
            "reviewer",
            "toggle",
            "edit",
            "org",
            "move",
            "delete",
            "lookup",
            "rule",
            "export",
            "scan",
            "batch",
            "schedule",
            "connect",
            "repos",
            "forget",
            "site",
            "unsite",
        }:
            return self.reply({}, 404)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n < (8 * 1024 * 1024 if action == "artifact-import" else 500000):
                raise ValueError("请求长度错误")
            x = json.loads(self.rfile.read(n))
            if not isinstance(x, dict):
                raise TypeError("输入格式错误")
            if action in {"setup", "login"}:
                with db() as c:
                    key = access.login(c, x, action == "setup")
                if not key:
                    if action == "setup":
                        return self.reply({"error": "管理员已创建，请刷新后登录"}, 403)
                    return self.reply(
                        {"error": "凭据无效或登录受限，连续失败 5 次暂停 15 分钟"}, 403
                    )
                self.cookie = key
                return self.reply({})
            with db() as c:
                if action not in {
                    *artifacts.READ,
                    "scan",
                    "batch",
                    "schedule",
                    "edit",
                    "lookup",
                    "repos",
                    "connect",
                }:
                    c.execute("BEGIN IMMEDIATE")
                user = access.identity(c, self.headers)
                if not user:
                    return self.reply({"error": "请先登录"}, 401)
                actor = user["name"]
                if user["role"] != "admin" and action not in {
                    *artifacts.READ,
                    "password",
                    "logout",
                    "edit",
                    "lookup",
                    "export",
                    "trace",
                }:
                    access.audit(c, actor, action, "", "拒绝")
                    return self.reply({"error": "需要管理员权限"}, 403)
                if action in {
                    "password",
                    "delete",
                    "reviewer",
                    "toggle",
                } and not access.check(c, actor, x["password"]):
                    access.audit(c, actor, action, "密码校验", "失败")
                    return self.reply({"error": "当前密码有误"}, 403)
                if action in {"logout", "password", "reviewer", "toggle"}:
                    output = access.manage(c, user, action, x)
                    if action in {"logout", "password"}:
                        self.cookie = ""
                elif action == "guide":
                    output = access.update_guide(c, actor, x)
                elif action in artifacts.ACTIONS:
                    output = artifacts.handle(c, action, x, actor)
                elif action in governance.ACTIONS:
                    output = governance.change(c, action, x, actor)
                elif action == "trace":
                    output = governance.trace(c, int(x["org"]), x["trace"], x["env"])
                elif action == "edit":
                    revise(x, actor)
                    output = {}
                elif action in {"scan", "batch", "schedule"}:
                    output = jobs.submit(c, x, check, action == "schedule", actor)
                elif action in {"site", "unsite"}:
                    output = (
                        connections.register(c, x)
                        if action == "site"
                        else connections.unregister(c, x)
                    )
                    access.audit(
                        c,
                        actor,
                        "添加 GitLab 站点" if action == "site" else "移除 GitLab 站点",
                        connections.origin(output["host"]),
                    )
                elif action == "connect":
                    if TRIAL and x.get("kind") == "gh":
                        raise ValueError("试用工作台不复用本机 GitHub CLI 登录")
                    host = x["host"]
                    if host not in connections.hosts(c):
                        raise ValueError("请先添加并选择托管站点")
                    audit_target = connections.origin(host)
                    # Reject stale clients that could submit to a different dropdown
                    # target while the user was still editing the self-hosted URL.
                    if x.get("kind", "pat") != "gh" and x.get("target") != audit_target:
                        raise ValueError(
                            "请刷新页面并核对令牌接收站点，本次未向托管平台发送令牌"
                        )
                    output = connections.connect(c, x)
                    access.audit(
                        c,
                        actor,
                        "保存托管连接",
                        output["host"] + " · " + output["login"],
                    )
                elif action == "repos":
                    output = connections.repos(c, x, check)
                    access.audit(
                        c,
                        actor,
                        "读取仓库列表",
                        connections.account(c, x["id"])["host"],
                    )
                elif action == "forget":
                    a = c.execute(
                        "SELECT * FROM accounts WHERE id=?", (x["id"],)
                    ).fetchone()
                    output = connections.forget(c, x["id"])
                    access.audit(
                        c, actor, "移除托管连接", a["host"] + " · " + a["login"]
                    )
                elif action in {"org", "move", "delete"}:
                    output = inventory.change(c, x, actor, action)
                elif action == "lookup":
                    output = policy.lookup(x)
                elif action == "rule":
                    output = policy.configure(c, x, actor)
                elif action == "export":
                    kind = {
                        "org": "组织清单",
                        "run": "项目清单",
                        "diff": "版本差异",
                        "cbom": "CBOM",
                        "sarif": "SARIF",
                    }[x["kind"]]
                    access.audit(
                        c,
                        actor,
                        "导出" + kind,
                        " / ".join(str(int(i)) for i in x["ids"][:2]),
                    )
                    if not isinstance(x["ids"], list) or not x["ids"]:
                        raise ValueError("请选择要导出的版本")
                    output = (
                        reports.read(c, int(x["ids"][0]), x["kind"])
                        if x["kind"] in {"cbom", "sarif"}
                        else {}
                    )
            if action == "delete":
                output["pending"] = inventory.cleanup(db, ROOT)
            if action in {"batch", "scan", "schedule"}:
                jobs.WAKE.set()
            self.reply(output)
        except Exception as err:  # noqa: BLE001 - sanitize errors at the HTTP boundary
            with db() as c:
                access.audit(c, actor, action, audit_target, "失败")
            if isinstance(
                err, (KeyError, TypeError, AttributeError, ValueError, OverflowError)
            ):
                self.reply(
                    {
                        "error": str(err)
                        if isinstance(err, ValueError) and not str(err).isascii()
                        else "输入格式错误"
                    },
                    400,
                )
            else:
                self.reply({"error": "请求未完成，请检查连接与本地存储"}, 500)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "worker":
        worker(int(sys.argv[2]), extended=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "enrich":
        worker(int(sys.argv[2]), extended=True, history=True)
    else:
        lock = (ROOT / ".server.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        init()
        threading.Thread(target=backfill, daemon=True).start()
        threading.Thread(target=jobs.run, args=(db, check, scan), daemon=True).start()
        print(f"CipherAtlas http://{HOST}", flush=True)
        httpd.serve_forever()
