"""An organization owns a repository across all branches, tags and versions."""

import shutil
import threading

import governance
from access import audit

CLEAN = threading.Lock()


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS orgs(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE COLLATE NOCASE);
    INSERT OR IGNORE INTO orgs(id,name) VALUES(0,'未分组');
    CREATE TABLE IF NOT EXISTS projects(url TEXT PRIMARY KEY,org INT NOT NULL DEFAULT 0);
    INSERT OR IGNORE INTO projects(url) SELECT DISTINCT url FROM runs;
    CREATE TABLE IF NOT EXISTS policies(id INTEGER PRIMARY KEY, changes TEXT);
    INSERT OR IGNORE INTO policies VALUES(1,'[]');
    CREATE TABLE IF NOT EXISTS reports(run INTEGER,kind TEXT,body BLOB,PRIMARY KEY(run,kind));
    CREATE TABLE IF NOT EXISTS trash(run INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS highwater(name TEXT PRIMARY KEY, last INTEGER);
    INSERT OR IGNORE INTO highwater VALUES('runs',0),('hits',0);
    CREATE INDEX IF NOT EXISTS runs_project ON runs(url,state,id);
    """)
    for table, col, default in [
        ("runs", "policy", "INTEGER DEFAULT 1"),
        ("hits", "detail", "TEXT"),
        ("hits", "module", "TEXT DEFAULT ''"),
        ("hits", "engine_alg", "TEXT DEFAULT ''"),
    ]:
        if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {default}")


def org(c, i):
    row = c.execute("SELECT * FROM orgs WHERE id=?", (int(i),)).fetchone()
    if not row:
        raise ValueError("组织不存在")
    return row


def assign(c, url, group):
    if group is None:
        c.execute("INSERT OR IGNORE INTO projects(url) VALUES(?)", (url,))
        return
    gid = org(c, group)["id"]
    c.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (url, gid))
    if c.execute("SELECT org FROM projects WHERE url=?", (url,)).fetchone()[0] != gid:
        raise ValueError("项目已归属其他组织，请先在项目管理中转移或切换到原组织")


def summary(c, gid):
    group = org(c, gid)
    versions = [
        dict(r)
        for r in c.execute(
            """SELECT p.url,max(r.id) latest,max(CASE WHEN r.state='完成' THEN r.id END) run
    FROM projects p JOIN runs r ON p.url=r.url WHERE p.org=? GROUP BY p.url ORDER BY p.url""",
            (gid,),
        )
    ]
    rows = [
        dict(h)
        for h in c.execute(
            """WITH newest AS
        (SELECT max(r.id) AS id FROM projects p JOIN runs r ON p.url=r.url WHERE p.org=? AND r.state='完成' GROUP BY p.url)
        SELECT h.*,r.url,r.sha,r.policy FROM newest n JOIN runs r ON r.id=n.id JOIN current_hits h ON h.run=n.id ORDER BY r.url,h.path,h.line,h.col""",
            (gid,),
        )
    ]
    return {"group": dict(group), "versions": versions, "rows": rows}


def change(c, x, actor, action):
    if action == "org":
        name = x["name"].strip()
        if (
            not 1 <= len(name) <= 48
            or not name.isprintable()
            or c.execute("SELECT 1 FROM orgs WHERE name=?", (name,)).fetchone()
        ):
            raise ValueError("请使用不重复的组织名，限 1 至 48 个可见字符")
        if "id" in x:
            gid = org(c, x["id"])["id"]
            if not gid:
                raise ValueError("未分组不能重命名")
            c.execute("UPDATE orgs SET name=? WHERE id=?", (name, gid))
            audit(c, actor, "重命名组织", f"{gid} · {name}")
        else:
            gid = c.execute("INSERT INTO orgs(name) VALUES(?)", (name,)).lastrowid
            audit(c, actor, "创建组织", f"{gid} · {name}")
        return {"id": gid}
    url = x["url"]
    if not c.execute(
        "SELECT 1 FROM projects WHERE url=? AND org=?", (url, int(x["from"]))
    ).fetchone():
        raise ValueError("项目归属已变更，请刷新")
    if action == "move":
        dest = org(c, x["to"])
        if dest["id"] != int(x["from"]):
            governance.source_tasks(c, url, dest["id"])
        c.execute("UPDATE projects SET org=? WHERE url=?", (dest["id"], url))
        audit(
            c,
            actor,
            "转移项目" if dest["id"] else "移出组织",
            f"{url} · {int(x['from'])} → {dest['name']}",
        )
        return {"id": dest["id"]}
    if x["confirm"] != url.rsplit("/", 1)[-1]:
        raise ValueError("请输入正确的仓库名称")
    if c.execute(
        "SELECT 1 FROM runs WHERE url=? AND state IN ('排队中','下载中','扫描中')",
        (url,),
    ).fetchone():
        raise ValueError("请等项目扫描结束后再删除")
    for table in ("runs", "hits"):
        c.execute(
            f"UPDATE highwater SET last=max(last,coalesce((SELECT max(id) FROM {table}),0)) WHERE name=?",
            (table,),
        )
    governance.source_tasks(c, url)
    c.execute("INSERT INTO trash SELECT id FROM runs WHERE url=?", (url,))
    c.execute(
        "DELETE FROM edits WHERE hit IN (SELECT id FROM hits WHERE run IN (SELECT id FROM runs WHERE url=?))",
        (url,),
    )
    c.execute(
        "DELETE FROM reports WHERE run IN (SELECT id FROM runs WHERE url=?)", (url,)
    )
    c.execute("DELETE FROM hits WHERE run IN (SELECT id FROM runs WHERE url=?)", (url,))
    c.execute("DELETE FROM schedules WHERE url=?", (url,))
    c.execute("DELETE FROM runs WHERE url=?", (url,))
    c.execute("DELETE FROM projects WHERE url=?", (url,))
    audit(c, actor, "删除本地项目", url)
    return {}


def cleanup(db, root):
    with CLEAN, db() as c:
        for r in c.execute("SELECT run FROM trash").fetchall():
            path = root / str(int(r[0]))
            try:
                if path.is_symlink():
                    path.unlink()
                elif path.exists():
                    shutil.rmtree(path)
            except OSError:
                continue
            c.execute("DELETE FROM trash WHERE run=?", tuple(r))
        return c.execute("SELECT count(*) FROM trash").fetchone()[0]
