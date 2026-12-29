"""Single-user local review console. Only scan explicit repositories."""

import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import compare
import connections
import jobs
from cryptogrep.languages import available_languages
from cryptogrep.scanner import create_scanner
from loguru import logger

logger.remove()
BASE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CG_DATA", BASE.parent / "data")).resolve()
PORT = int(os.getenv("CG_PORT", "8765"))
HOST = f"127.0.0.1:{PORT}"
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


def check(url, ref):
    if len(url) > 500 or any(ord(ch) < 32 for ch in url):
        raise ValueError("无效的地址")
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.query
        or p.fragment
        or p.netloc not in connections.hosts()
        or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", p.netloc)
    ):
        raise ValueError("请使用受支持站点的 HTTPS 仓库地址，地址中不能包含凭据")
    parts = p.path.strip("/").removesuffix(".git").split("/")
    if (
        len(parts) < 2
        or (p.netloc == "github.com" and len(parts) != 2)
        or any(not re.fullmatch(r"[\w.][\w.-]*", s) or s in (".", "..") for s in parts)
    ):
        raise ValueError("请填写仓库根地址")
    if ref and (not re.fullmatch(r"[\w][\w./-]{0,180}", ref) or ".." in ref):
        raise ValueError("分支或标签格式错误")
    return "https://" + p.netloc + "/" + "/".join(parts)


def clone(url, ref, token, dest):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(ROOT),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "LC_ALL": "C",
    }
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
        files, skipped, rows = json.loads(out.stdout)
        with db() as c:
            c.executemany(
                "INSERT INTO hits(run,path,line,col,symbol,lib,alg,op) VALUES(?,?,?,?,?,?,?,?)",
                rows,
            )
            c.execute(
                "UPDATE runs SET state=?,files=?,skipped=? WHERE id=?",
                ("完成" if files else "无支持的源文件", files, skipped, i),
            )
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        if stage.startswith("下载失败"):
            shutil.rmtree(dest, ignore_errors=True)
        with db() as c:
            c.execute("UPDATE runs SET state=? WHERE id=?", (stage, i))


def worker(i):
    import tomllib

    import cryptogrep

    ext = {}
    for name in available_languages():
        cfg = Path(cryptogrep.__file__).parent / "languages" / name / "language.toml"
        for suffixes in tomllib.loads(cfg.read_text())["grammars"].values():
            for suffix in suffixes:
                ext["." + suffix] = name
    root = ROOT / str(i)
    paths = []
    skipped = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git" and not (Path(base) / d).is_symlink()]
        for f in files:
            p = Path(base) / f
            if p.suffix not in ext:
                continue
            if p.is_symlink() or p.stat().st_size > 4000000:
                skipped += 1
            else:
                paths.append(p)
    rows = []
    if paths:
        scanner = create_scanner(sorted({ext[p.suffix] for p in paths}))
        result = scanner.scan(sorted(paths))
        skipped += len(result.unreadable)
        for h in result.findings:
            loc = h.location
            rows.append(
                [
                    i,
                    str(loc.file.path.relative_to(root)),
                    loc.start_line,
                    loc.start_column,
                    h.symbol,
                    h.library,
                    h.columns.algorithm or "未知",
                    h.columns.operation or "—",
                ]
            )
        paths = list(set(paths) - set(result.unreadable))
    print(json.dumps([len(paths), skipped, rows]))


def revise(x):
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
        c.execute(
            "INSERT INTO edits(hit,alg,status,note) VALUES(?,?,?,?)",
            (h["id"], alg, status, note),
        )


def query(route):
    with db() as c:
        if route == "/api/settings":
            return {
                "hosts": connections.hosts(),
                "gh": bool(shutil.which("gh")),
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
                    """SELECT r.*,count(h.id) total,count(distinct CASE WHEN h.status!='误报' AND h.effective!='未知' THEN h.effective END) kinds FROM runs r LEFT JOIN current_hits h ON r.id=h.run GROUP BY r.id ORDER BY r.id DESC"""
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
                dict(h)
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
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != HOST:
            return self.reply({}, 403)
        files = {
            "/": ("index.html", "text/html"),
            "/app.js": ("app.js", "text/javascript"),
            "/platform.js": ("platform.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
        }
        if self.path in files:
            file, mime = files[self.path]
            return self.reply((BASE / file).read_bytes(), 200, mime)
        try:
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
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n < 500000:
                raise ValueError("请求长度错误")
            x = json.loads(self.rfile.read(n))
            if self.path == "/api/edit":
                revise(x)
                return self.reply({})
            with db() as c:
                if self.path in ("/api/scan", "/api/batch", "/api/schedule"):
                    output = jobs.submit(c, x, check, self.path == "/api/schedule")
                elif self.path == "/api/connect":
                    output = connections.connect(c, x)
                elif self.path == "/api/repos":
                    output = connections.repos(c, x, check)
                elif self.path == "/api/forget":
                    c.execute("BEGIN IMMEDIATE")
                    output = connections.forget(c, x["id"])
                else:
                    return self.reply({}, 404)
            jobs.WAKE.set()
            self.reply(output)
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            self.reply({"error": "格式错误"}, 400)
        except ValueError as e:
            self.reply(
                {"error": str(e) if not str(e).isascii() else "输入格式错误"}, 400
            )
        except Exception:  # noqa: BLE001 - keep private server details out of local API responses
            self.reply({"error": "请求未完成，请检查连接与本地存储"}, 500)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "worker":
        worker(int(sys.argv[2]))
    else:
        lock = (ROOT / ".server.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        init()
        threading.Thread(target=jobs.run, args=(db, check, scan), daemon=True).start()
        print(f"CipherAtlas http://{HOST}", flush=True)
        httpd.serve_forever()
