"""Persistent FIFO for manual and scheduled jobs. Only references to accounts persist."""

import logging
import sqlite3
import threading
import time
from urllib.parse import urlsplit

import connections
import inventory
from access import audit

log = logging.getLogger(__name__)
PERIODS = {15, 60, 360, 1440, 10080}
TRANSIENT = {}
WAKE = threading.Event()
ENGINE = "cg-1.3.0+atlas.3"


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS gitlab_sites(host TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,host TEXT,login TEXT,kind TEXT, UNIQUE(host,login,kind));
    CREATE TABLE IF NOT EXISTS schedules(url TEXT, ref TEXT, account TEXT, minutes INTEGER, due INTEGER, PRIMARY KEY(url,ref));
    """)
    columns = {r[1] for r in c.execute("PRAGMA table_info(runs)")}
    for name, default in [("account", ""), ("origin", "手动"), ("engine", "历史版本")]:
        if name not in columns:
            c.execute(f"ALTER TABLE runs ADD COLUMN {name} TEXT DEFAULT '{default}'")
    c.execute(
        "UPDATE runs SET state='临时令牌已失效，请重新导入' WHERE state='排队中' AND account='once'"
    )


def enqueue(c, url, ref, uid, origin):
    existing = c.execute(
        "SELECT id FROM runs WHERE url=? AND ref=? AND state IN ('排队中','下载中','扫描中')",
        (url, ref),
    ).fetchone()
    if existing:
        return existing[0], False
    inventory.assign(c, url, None)
    version = c.execute("SELECT max(id) FROM policies").fetchone()[0]
    i = c.execute(
        """INSERT INTO runs(id,url,ref,state,account,origin,engine,policy)
        SELECT max(last,coalesce((SELECT max(id) FROM runs),0))+1,?,?,'排队中',?,?,?,? FROM highwater WHERE name='runs'""",
        (url, ref, uid, origin, ENGINE + f"/v{version}", version),
    ).lastrowid
    if origin == "定时":
        audit(c, "调度器", "定时入队", f"#{i} · {url}")
    return i, True


def schedule(c, url, ref, uid, minutes, now):
    if minutes not in PERIODS | {0}:
        raise ValueError("请选择有效周期")
    if uid == "once" and minutes:
        raise ValueError("周期扫描需要已保存的连接或公开仓库")
    if not minutes:
        c.execute("DELETE FROM schedules WHERE url=? AND ref=?", (url, ref))
    else:
        c.execute(
            "INSERT OR REPLACE INTO schedules VALUES(?,?,?,?,?)",
            (url, ref, uid, minutes, now + 60 * minutes),
        )


def submit(c, x, check, plan_only=False, actor="本机"):
    items = x.get("items", [x])
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise ValueError("每批请提供 1 到 500 个仓库")
    uid = x.get("account", "")
    once = x.get("token", "").strip()
    if once and uid:
        raise ValueError("请只选择一种凭据")
    if once:
        uid = "once"
    elif uid == "once":
        raise ValueError("临时令牌需重新输入")
    if plan_only and once:
        raise ValueError("定时任务不能使用临时凭据")
    now = int(time.time())
    c.execute("BEGIN IMMEDIATE")
    urls = {}
    for item in items:
        ref = item.get("ref", "").strip()
        url = check(item["url"].strip(), ref, c)
        if uid and not once:
            connections.account(c, uid, url)
        urls[(url, ref)] = None
    if (
        once
        and any(u.startswith("http://") for u, _ in urls)
        and x.get("allow_http") is not True
    ):
        raise ValueError("HTTP 临时令牌需要确认明文传输风险")
    if once and len({(urlsplit(u).scheme, urlsplit(u).netloc) for u, _ in urls}) != 1:
        raise ValueError("临时令牌不可跨站点使用")
    new = []
    duplicate = []
    for url, ref in urls:
        if not plan_only:
            inventory.assign(c, url, x.get("org"))
    for url, ref in urls:
        audit(
            c,
            actor,
            "设置扫描周期" if plan_only else "提交扫描",
            f"{url} · {ref or '默认分支'} · {int(x.get('minutes', 0))} 分钟",
        )
        if plan_only or x.get("minutes"):
            schedule(c, url, ref, uid, int(x["minutes"]), now)
        if not plan_only:
            i, fresh = enqueue(c, url, ref, uid, "手动")
            if fresh and once:
                TRANSIENT[i] = once
            (new if fresh else duplicate).append(i)
    return {"ids": new, "existing": duplicate, "id": (new + duplicate + [None])[0]}


def tick(c, now):
    c.execute("BEGIN IMMEDIATE")
    for row in c.execute("SELECT * FROM schedules WHERE due<=?", (now,)).fetchall():
        enqueue(c, row["url"], row["ref"], row["account"], "定时")
        c.execute(
            "UPDATE schedules SET due=? WHERE url=? AND ref=?",
            (now + 60 * row["minutes"], row["url"], row["ref"]),
        )
    r = c.execute(
        "SELECT * FROM runs WHERE state='排队中' ORDER BY id LIMIT 1"
    ).fetchone()
    if r:
        c.execute("UPDATE runs SET state='下载中' WHERE id=?", (r["id"],))
    return r


def execute(r, db, check, scan):
    try:
        url = check(r["url"], r["ref"])
        uid = r["account"]
        if uid == "once":
            token = TRANSIENT.pop(r["id"], None)
            if not token:
                raise ValueError("临时令牌失效")
        elif uid:
            with db() as c:
                a = connections.account(c, uid, url)
                token = connections.verify(a, c)
        else:
            token = ""
        scan(r["id"], url, r["ref"], token)
    except (ValueError, OSError, sqlite3.Error, RuntimeError, KeyError):
        with db() as c:
            c.execute(
                "UPDATE runs SET state='连接失效或任务失败，请检查授权' WHERE id=?",
                (r["id"],),
            )


def run(db, check, scan):
    while True:
        try:
            with db() as c:
                r = tick(c, int(time.time()))
            if r:
                execute(r, db, check, scan)
                continue
        except Exception as err:  # noqa: BLE001 - keep the scheduler alive, never log secret-bearing messages
            log.error("Queue interrupted (%s)", type(err).__name__)
        WAKE.wait(10)
        WAKE.clear()
