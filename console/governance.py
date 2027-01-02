"""Organization-scoped observations, public material metadata and migration work."""

import json
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from access import audit
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa

ACTIONS = {"observe", "bind", "material", "retire", "task", "advance"}
FLOW = {
    "待处理": ["进行中"],
    "进行中": ["待验证"],
    "待验证": ["进行中", "已完成"],
    "已完成": ["进行中"],
}
EVENT = {
    "trace",
    "span",
    "parent",
    "env",
    "service",
    "time",
    "route",
    "commit",
    "artifact",
    "manifest",
    "operation",
    "algorithm",
    "tls",
    "suite",
    "group",
    "key",
    "version",
    "cert",
    "pem",
}
NAME = r"[\w.-][\w./:@+-]{0,127}"
HEX = r"[a-f0-9]"


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS bindings(org INTEGER,env TEXT,service TEXT,url TEXT,owner TEXT,
        PRIMARY KEY(org,env,service));
    CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY AUTOINCREMENT,org INTEGER,
        env TEXT,trace TEXT,span TEXT,parent TEXT,service TEXT,observed TEXT,doc TEXT,
        UNIQUE(org,env,trace,span));
    CREATE INDEX IF NOT EXISTS observation_time ON observations(org,observed);
    CREATE TABLE IF NOT EXISTS materials(id INTEGER PRIMARY KEY AUTOINCREMENT,org INTEGER,env TEXT,
        kind TEXT,name TEXT,version TEXT,algorithm TEXT,owner TEXT DEFAULT '',due TEXT DEFAULT '',
        info TEXT DEFAULT '{}',retired TEXT DEFAULT '',replacement INTEGER,rev INTEGER DEFAULT 0,
        UNIQUE(org,env,kind,name,version));
    CREATE TABLE IF NOT EXISTS usage_links(event INTEGER,asset INTEGER,PRIMARY KEY(event,asset));
    CREATE INDEX IF NOT EXISTS by_material ON usage_links(asset);
    CREATE TABLE IF NOT EXISTS migrations(id INTEGER PRIMARY KEY AUTOINCREMENT,org INTEGER,
        kind TEXT,target INTEGER,title TEXT,owner TEXT,due TEXT,state TEXT DEFAULT '待处理',rev INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS transitions(task INTEGER,rev INTEGER,actor TEXT,changed TEXT,
        state TEXT,note TEXT,proof TEXT,PRIMARY KEY(task,rev));
    """)


def now():
    return datetime.now(UTC)


def clean(v, limit=128, pattern=None, optional=False):
    if optional and v in (None, ""):
        return ""
    if (
        not isinstance(v, str)
        or not v.strip()
        or len(v) > limit
        or not v.isprintable()
        or (pattern and not re.fullmatch(pattern, v))
        or re.search(
            r"(?i)PRIVATE KEY|glpat-|github_pat_|gh[pousr]_|bearer |password=|token=|secret=",
            v,
        )
    ):
        raise ValueError("请核对字段格式和长度，仅填写脱敏标识，禁止输入密钥或令牌")
    return v.strip()


def alias(v, limit=128):
    value = clean(v, limit, NAME)
    if re.fullmatch(r"(?i)(?:0x)?[a-f0-9]{32,}|[a-z0-9+/]{43,}", value):
        raise ValueError("请使用可读的密钥别名或版本，不能填写密钥值")
    return value


def deadline(v):
    try:
        return date.fromisoformat(v).isoformat()
    except (ValueError, TypeError):
        raise ValueError("请填写有效日期") from None


def stamp(v):
    try:
        t = datetime.fromisoformat(v)
        if not t.tzinfo or t > now() + timedelta(minutes=5):
            raise ValueError
        return t.astimezone(UTC).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        raise ValueError("观测时间需要包含时区，且不能晚于当前时间五分钟以上") from None


def identifier(x, n):
    value = clean(x, n).lower()
    if not re.fullmatch(HEX + "{" + str(n) + "}", value) or not int(value, 16):
        raise ValueError("请核对追踪标识、片段标识或证书指纹")
    return value


def certificate(pem):
    if (
        not isinstance(pem, str)
        or not re.fullmatch(
            r"\s*-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n ]+-----END CERTIFICATE-----\s*",
            pem,
        )
        or len(pem) > 65536
    ):
        raise ValueError("请选择单张 PEM 公钥证书，不接受证书链或任何私钥")
    try:
        cert = x509.load_pem_x509_certificate(pem.strip().encode())
        key = cert.public_key()
        alg = next(
            (
                name
                for cls, name in (
                    (rsa.RSAPublicKey, "RSA"),
                    (ec.EllipticCurvePublicKey, "EC"),
                    (ed25519.Ed25519PublicKey, "Ed25519"),
                    (ed448.Ed448PublicKey, "Ed448"),
                )
                if isinstance(key, cls)
            ),
            cert.public_key_algorithm_oid.dotted_string,
        )
        spki = hashes.Hash(hashes.SHA256())
        spki.update(
            key.public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        info = {
            "subject": cert.subject.rfc4514_string(),
            "issuer": cert.issuer.rfc4514_string(),
            "serial": format(cert.serial_number, "x"),
            "start": cert.not_valid_before_utc.isoformat(),
            "expires": cert.not_valid_after_utc.isoformat(),
            "publicKey": spki.finalize().hex(),
            "signature": cert.signature_algorithm_oid.dotted_string,
            "bits": getattr(key, "key_size", None),
        }
        return cert.fingerprint(hashes.SHA256()).hex(), alg, info
    except Exception as exc:
        raise ValueError("证书格式或公钥算法暂不支持") from exc


def asset(c, org, env, kind, name, version="", algorithm="", info=None):
    key = (org, env, kind, name, version)
    c.execute(
        "INSERT OR IGNORE INTO materials(org,env,kind,name,version,algorithm) VALUES(?,?,?,?,?,?)",
        (*key, algorithm),
    )
    row = c.execute(
        "SELECT * FROM materials WHERE org=? AND env=? AND kind=? AND name=? AND version=?",
        key,
    ).fetchone()
    if info and row["info"] == "{}":
        c.execute(
            "UPDATE materials SET info=?,due=?,algorithm=?,rev=rev+1 WHERE id=?",
            (json.dumps(info), info["expires"][:10], algorithm, row["id"]),
        )
    return row["id"]


def ingest(c, org, records):
    if not isinstance(records, list) or not 1 <= len(records) <= 500:
        raise ValueError("每次导入 1 至 500 条观测记录")
    touched = set()
    count = 0
    for pos, item in enumerate(records, 1):
        if not isinstance(item, dict) or item.keys() - EVENT:
            raise ValueError(f"第 {pos} 条含未允许的字段，请先脱敏")
        env = clean(item.get("env"), 48, NAME)
        service = clean(item.get("service"), 128, NAME)
        trace = identifier(item.get("trace"), 32)
        span = identifier(item.get("span"), 16)
        parent = identifier(item["parent"], 16) if item.get("parent") else ""
        if parent == span:
            raise ValueError("片段不能引用自身")
        observed = stamp(item.get("time"))
        doc = {
            k: clean(item[k], 128, NAME)
            for k in (
                "algorithm",
                "operation",
                "tls",
                "suite",
                "group",
                "key",
                "version",
            )
            if item.get(k)
        }
        if ("key" in doc) != ("version" in doc):
            raise ValueError("密钥别名与版本必须同时填写")
        if "key" in doc:
            alias(doc["key"])
            alias(doc["version"], 64)
        if item.get("commit"):
            doc["commit"] = clean(item["commit"], 64, r"[0-9a-f]{40}|[0-9a-f]{64}")
        for key in ("artifact", "manifest"):
            if item.get(key):
                doc[key] = clean(item[key], 71).removeprefix("sha256:")
                if not re.fullmatch(r"[0-9a-f]{64}", doc[key]):
                    raise ValueError("请填写文件或镜像的完整 SHA-256")
        if item.get("route"):
            doc["route"] = clean(
                item["route"],
                200,
                r"(?:GET|PUT|PATCH|POST|DELETE|HEAD|OPTIONS|HTTP) /[\w./:{}*+-]*",
            )
        if item.get("cert"):
            doc["cert"] = identifier(item["cert"], 64)
        if item.get("pem"):
            fp, alg, info = certificate(item["pem"])
            if doc.get("cert", fp) != fp:
                raise ValueError("证书指纹不匹配")
            doc["cert"] = fp
            asset(c, org, env, "证书", fp, algorithm=alg, info=info)
        canonical = json.dumps(doc, sort_keys=True)
        values = (org, env, trace, span, parent, service, observed, canonical)
        cur = c.execute(
            "INSERT OR IGNORE INTO observations(org,env,trace,span,parent,service,observed,doc) VALUES(?,?,?,?,?,?,?,?)",
            values,
        )
        if not cur.rowcount:
            old = c.execute(
                "SELECT parent,service,observed,doc FROM observations WHERE org=? AND env=? AND trace=? AND span=?",
                values[:4],
            ).fetchone()
            if tuple(old) != values[4:]:
                raise ValueError(f"第 {pos} 条片段与已有数据冲突，整批已取消")
            continue
        touched.add((env, trace))
        ids = []
        if doc.get("key"):
            ids.append(asset(c, org, env, "密钥", doc["key"], doc["version"]))
        if doc.get("cert"):
            ids.append(asset(c, org, env, "证书", doc["cert"]))
        c.executemany(
            "INSERT INTO usage_links VALUES(?,?)", [(cur.lastrowid, i) for i in ids]
        )
        count += 1
    # Validate whole affected traces, including descendants imported before their parents.
    for env, trace in touched:
        parents = dict(
            c.execute(
                "SELECT span,parent FROM observations WHERE org=? AND env=? AND trace=?",
                (org, env, trace),
            )
        )
        depths = {}
        for span in parents:
            path = {}
            cursor = span
            while cursor in parents and cursor not in depths:
                if cursor in path or len(path) >= 256:
                    raise ValueError("追踪包含环或层级超过上限")
                path[cursor] = None
                cursor = parents[cursor]
            depth = depths.get(cursor, 0)
            if depth + len(path) > 256:
                raise ValueError("追踪层级超过上限")
            for node in reversed(path):
                depth += 1
                depths[node] = depth
    return {"inserted": count, "duplicates": len(records) - count}


def owned(c, org, kind, target):
    table = {"asset": "materials", "event": "observations", "task": "migrations"}[kind]
    row = c.execute(
        f"SELECT * FROM {table} WHERE org=? AND id=?", (org, int(target))
    ).fetchone()
    if not row:
        raise ValueError("目标不存在或不属于当前组织")
    return row


def material(c, org, x):
    if set(x) - {
        "org",
        "env",
        "kind",
        "name",
        "version",
        "owner",
        "algorithm",
        "due",
        "pem",
        "id",
        "rev",
    }:
        raise ValueError("只能登记公开证书或密钥元数据")
    owner = clean(x.get("owner"), 64)
    if x.get("id"):
        row = owned(c, org, "asset", x["id"])
        if row["rev"] != int(x["rev"]) or row["retired"]:
            raise ValueError("资产状态已变化，请刷新")
        uid = row["id"]
        kind = row["kind"]
        if x.get("pem"):
            fp, alg, info = certificate(x["pem"])
            if kind != "证书" or row["name"] != fp:
                raise ValueError("证书指纹不匹配")
            asset(c, org, row["env"], kind, fp, algorithm=alg, info=info)
            row = owned(c, org, "asset", uid)
    else:
        env = clean(x.get("env"), 48, NAME)
        kind = x.get("kind")
        if kind == "证书":
            fp, alg, info = certificate(x.get("pem"))
            uid = asset(c, org, env, kind, fp, algorithm=alg, info=info)
        elif kind == "密钥":
            uid = asset(
                c,
                org,
                env,
                kind,
                alias(x.get("name")),
                alias(x.get("version"), 64),
            )
        else:
            raise ValueError("资产类型不支持")
        row = owned(c, org, "asset", uid)
        if row["owner"] or row["retired"]:
            raise ValueError("该资产已登记，请直接编辑现有记录")
    due = row["due"] if kind == "证书" else deadline(x.get("due"))
    algorithm = (
        row["algorithm"] if kind == "证书" else clean(x.get("algorithm"), 128, NAME)
    )
    c.execute(
        "UPDATE materials SET owner=?,due=?,algorithm=?,rev=rev+1 WHERE id=?",
        (owner, due, algorithm, uid),
    )
    return uid


def retire(c, org, x):
    old = owned(c, org, "asset", x["id"])
    if old["retired"] or old["rev"] != int(x["rev"]):
        raise ValueError("资产状态已变化，请刷新")
    replacement = int(x["replacement"]) if x.get("replacement") else None
    if replacement:
        new = owned(c, org, "asset", replacement)
        if (
            new["id"] == old["id"]
            or new["kind"] != old["kind"]
            or new["env"] != old["env"]
            or new["retired"]
            or not new["due"]
            or new["due"] < now().date().isoformat()
            or (
                new["kind"] == "证书"
                and not (
                    datetime.fromisoformat(json.loads(new["info"])["start"])
                    <= now()
                    < datetime.fromisoformat(json.loads(new["info"])["expires"])
                )
            )
            or (new["kind"] == "密钥" and old["name"] != new["name"])
        ):
            raise ValueError("请选用相同环境下的有效替代版本")
    c.execute(
        "UPDATE materials SET retired=?,replacement=?,rev=rev+1 WHERE id=?",
        (now().isoformat(timespec="microseconds"), replacement, old["id"]),
    )
    return old["id"]


def task(c, org, x, actor):
    kind = clean(x["kind"])
    target = int(x["target"])
    if kind == "hit":
        if not c.execute(
            """SELECT 1 FROM current_hits h JOIN runs r ON r.id=h.run JOIN projects p ON r.url=p.url
            WHERE p.org=? AND h.id=? AND h.status!='误报'""",
            (org, target),
        ).fetchone():
            raise ValueError("命中不存在或不属于本组织")
    elif kind in {"asset", "event"}:
        owned(c, org, kind, target)
    else:
        raise ValueError("无效的迁移对象")
    if c.execute(
        "SELECT 1 FROM migrations WHERE org=? AND kind=? AND target=? AND state!='已完成'",
        (org, kind, target),
    ).fetchone():
        raise ValueError("该对象已有待办任务，请打开迁移任务查看")
    uid = c.execute(
        "INSERT INTO migrations(org,kind,target,title,owner,due) VALUES(?,?,?,?,?,?)",
        (
            org,
            kind,
            target,
            clean(x["title"], 160),
            clean(x["owner"], 64),
            deadline(x["due"]),
        ),
    ).lastrowid
    c.execute(
        "INSERT INTO transitions VALUES(?,?,?,?,?,?,?)",
        (uid, 0, actor, now().isoformat(), "待处理", clean(x["note"], 400), ""),
    )
    return uid


def advance(c, org, x, actor):
    row = owned(c, org, "task", x["id"])
    state = x["state"]
    if int(x["rev"]) != row["rev"] or state not in FLOW[row["state"]]:
        raise ValueError("任务状态已变化或不允许跳过验证")
    if (
        row["state"] == "已完成"
        and c.execute(
            "SELECT 1 FROM migrations WHERE org=? AND kind=? AND target=? AND state!='已完成'",
            (org, row["kind"], row["target"]),
        ).fetchone()
    ):
        raise ValueError("该对象已有待办任务")
    proof = clean(x.get("proof"), 200, optional=state != "已完成")
    if state == "已完成" and len(proof) < 4:
        raise ValueError("请记录验证报告编号或变更单")
    note = clean(x["note"], 400)
    c.execute("UPDATE migrations SET state=?,rev=rev+1 WHERE id=?", (state, row["id"]))
    c.execute(
        "INSERT INTO transitions VALUES(?,?,?,?,?,?,?)",
        (row["id"], row["rev"] + 1, actor, now().isoformat(), state, note, proof),
    )
    return row["id"]


def change(c, action, x, actor):
    org = int(x["org"])
    if not c.execute("SELECT 1 FROM orgs WHERE id=?", (org,)).fetchone():
        raise ValueError("组织不存在")
    if action == "observe":
        result = ingest(c, org, x["records"])
        audit(c, actor, "导入运行观测", f"组织 #{org} · 新增 {result['inserted']} 条")
        return result
    if action == "bind":
        env = clean(x["env"], 48, NAME)
        service = clean(x["service"], 128, NAME)
        url = x["url"]
        if (
            url
            and not c.execute(
                "SELECT 1 FROM projects WHERE org=? AND url=?", (org, url)
            ).fetchone()
        ):
            raise ValueError("请选择组织内项目")
        c.execute(
            "INSERT OR REPLACE INTO bindings VALUES(?,?,?,?,?)",
            (org, env, service, url, clean(x.get("owner"), 64, optional=True)),
        )
        audit(c, actor, "关联运行服务", f"组织 #{org} · {service}")
        return {}
    if action == "material":
        uid = material(c, org, x)
        label = "登记资产"
    elif action == "retire":
        uid = retire(c, org, x)
        label = "标记退役"
    elif action == "task":
        uid = task(c, org, x, actor)
        label = "创建迁移任务"
    else:
        uid = advance(c, org, x, actor)
        label = "迁移任务 · " + x["state"]
    audit(c, actor, label, f"组织 #{org} · #{uid}")
    return {"id": uid}


def summary(c, org):
    if not c.execute("SELECT 1 FROM orgs WHERE id=?", (org,)).fetchone():
        raise ValueError("组织不存在")

    def collect(sql):
        return [dict(r) for r in c.execute(sql, (org,))]

    services = collect("""WITH all_services AS (
      SELECT env,service FROM bindings WHERE org=?1 UNION SELECT env,service FROM observations WHERE org=?1)
      SELECT a.env,a.service,b.url,b.owner,count(o.id) total,max(o.observed) last
      FROM all_services a LEFT JOIN bindings b ON a.env=b.env AND a.service=b.service AND b.org=?1
      LEFT JOIN observations o ON o.org=?1 AND a.env=o.env AND a.service=o.service
      GROUP BY a.env,a.service ORDER BY last DESC""")
    assets = collect("""SELECT a.*,count(u.event) total,max(o.observed) last FROM materials a
      LEFT JOIN usage_links u ON a.id=u.asset LEFT JOIN observations o ON o.id=u.event
      WHERE a.org=? GROUP BY a.id ORDER BY a.retired,a.due,a.id""")
    links = defaultdict(list)
    for link in collect("""SELECT u.asset,o.service,count(*) total,max(o.observed) last
        FROM usage_links u JOIN observations o ON u.event=o.id WHERE o.org=? GROUP BY u.asset,o.service"""):
        links[link["asset"]].append(link)
    today = now()
    for a in assets:
        a["info"] = json.loads(a["info"])
        a["services"] = links[a["id"]]
        a["days"] = (
            (date.fromisoformat(a["due"]) - today.date()).days if a["due"] else None
        )
        if a["retired"]:
            state = "退役后仍使用" if (a["last"] or "") > a["retired"] else "已退役"
        elif (
            a["kind"] == "证书"
            and a["info"]
            and datetime.fromisoformat(a["info"]["start"]) > today
        ):
            state = "尚未生效"
        elif a["days"] is None:
            state = "待补全"
        elif (
            a["kind"] == "证书"
            and datetime.fromisoformat(a["info"]["expires"]) <= today
        ):
            state = "已过期"
        elif a["days"] < 0:
            state = "轮换逾期"
        elif a["days"] <= 30:
            state = "即将到期" if a["kind"] == "证书" else "待轮换"
        else:
            state = "使用中" if a["total"] else "已登记"
        a["status"] = state
    tasks = collect("""SELECT m.*,h.path,h.line,h.effective,h.run,o.trace,o.env FROM migrations m LEFT JOIN observations o ON m.kind='event' AND m.target=o.id AND m.org=o.org
        LEFT JOIN current_hits h ON m.kind='hit' AND h.id=m.target
        WHERE m.org=? ORDER BY m.state='已完成',m.due,m.id DESC""")
    history = defaultdict(list)
    for (
        step
    ) in collect("""SELECT t.* FROM transitions t JOIN migrations m ON t.task=m.id
        WHERE m.org=? ORDER BY t.rev DESC"""):
        history[step["task"]].append(step)
    for t in tasks:
        t["history"] = history[t["id"]]
        t["next"] = FLOW[t["state"]]
        t["late"] = t["state"] != "已完成" and t["due"] < today.date().isoformat()
    traces = collect("""SELECT env,trace,count(*) total,max(observed) last,
        count(distinct service) services,group_concat(distinct service) names,
        group_concat(distinct json_extract(doc,'$.algorithm')) algorithms,
        group_concat(distinct json_extract(doc,'$.suite')) suites,
        group_concat(distinct json_extract(doc,'$.route')) routes FROM observations WHERE org=? GROUP BY env,trace ORDER BY last DESC,trace""")
    uses = defaultdict(list)
    for u in collect(
        """SELECT DISTINCT o.env,o.trace,o.service,u.asset FROM observations o JOIN usage_links u ON u.event=o.id WHERE o.org=?"""
    ):
        uses[u["env"], u["trace"]].append([u["asset"], u["service"]])
    for t in traces:
        t["uses"] = uses[t["env"], t["trace"]]
        t["names"] = sorted(t["names"].split(","))
    return {"assets": assets, "tasks": tasks, "services": services, "traces": traces}


def trace(c, org, trace_id, env):
    records = []
    matches = {}
    for row in c.execute(
        """SELECT o.*,b.url FROM observations o LEFT JOIN bindings b
        ON o.org=b.org AND o.env=b.env AND o.service=b.service WHERE o.org=? AND o.trace=? AND o.env=? ORDER BY o.observed,o.id""",
        (org, trace_id, env),
    ):
        item = dict(row)
        item.update(json.loads(item.pop("doc")))
        item["links"] = []
        item["assets"] = [
            r[0]
            for r in c.execute(
                "SELECT asset FROM usage_links WHERE event=?", (row["id"],)
            )
        ]
        if item.get("commit") and item.get("route") and item["url"]:
            key = (item["url"], item["commit"])
            if key not in matches:
                links = defaultdict(list)
                for h in c.execute(
                    """SELECT h.id,h.run,h.effective,h.path,h.line,h.detail FROM current_hits h
                     WHERE h.run=(SELECT max(id) FROM runs WHERE url=? AND sha=? AND state='完成')
                     AND h.status!='误报'""",
                    key,
                ):
                    for candidate in json.loads(h["detail"] or "{}").get("routes", []):
                        link = {
                            k: h[k] for k in ["id", "run", "effective", "path", "line"]
                        }
                        group = links[candidate["route"]]
                        if link not in group:
                            group.append(link)
                matches[key] = links
            item["links"] = matches[key][item["route"]]
        records.append(item)
    if not records:
        raise ValueError("没有该调用链")
    return records


def source_tasks(c, url, destination=None):
    sub = "SELECT id FROM hits WHERE run IN (SELECT id FROM runs WHERE url=?)"
    clause = f"kind='hit' AND target IN ({sub})"
    if destination is not None:
        c.execute("UPDATE migrations SET org=? WHERE " + clause, (destination, url))
    else:
        c.execute(
            "DELETE FROM transitions WHERE task IN (SELECT id FROM migrations WHERE "
            + clause
            + ")",
            (url,),
        )
        c.execute("DELETE FROM migrations WHERE " + clause, (url,))
    c.execute("DELETE FROM bindings WHERE url=?", (url,))
