"""Read-only evidence joins. An external inventory never changes a source review."""

import hashlib
import json
import re
import zlib
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from access import audit
from governance import clean
from jsonschema import Draft7Validator
from referencing import Registry, Resource

ACTIONS = {
    "artifact-import",
    "artifact-list",
    "artifact-detail",
    "artifact-drop",
    "artifact-export",
}
READ = {"artifact-list", "artifact-detail"}
MAX_BYTES = 5 * 1024 * 1024
HEX = r"[0-9a-f]{64}"
KINDS = {
    "defined-symbol",
    "external-dependency",
    "data-symbol",
    "implementation-signature",
    "encoded-identifier",
    "ascii-identifier",
    "protocol-marker",
    "certificate-parameters",
    "embedded-key-material",
}


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS builds(
       id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER NOT NULL,
       fingerprint TEXT NOT NULL, meta TEXT NOT NULL, report BLOB NOT NULL,
       created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(run,fingerprint));
    CREATE TRIGGER IF NOT EXISTS builds_cleanup AFTER DELETE ON runs
    BEGIN DELETE FROM builds WHERE run=OLD.id; END;
    """)


@cache
def validator():
    root = Path(__file__).with_name("schema")
    schemas = {p.name: json.loads(p.read_bytes()) for p in root.glob("*.json")}
    local = Registry().with_resources(
        (doc["$id"], Resource.from_contents(doc)) for doc in schemas.values()
    )
    return Draft7Validator(schemas["bom-1.7.schema.json"], registry=local)


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("报告中存在重复字段")
    return obj


def canonical(doc):
    return json.dumps(
        doc, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def parse(raw):
    if not isinstance(raw, str) or len(raw.encode()) > MAX_BYTES:
        raise ValueError("请选择 5 MiB 以内的 JSON 文件")
    try:
        doc = json.loads(raw, object_pairs_hook=unique)
        normalized = canonical(doc)
        if re.search(
            r"(?i)PRIVATE KEY-----|glpat-|github_pat_|gh[pousr]_|bearer |password=|token=|secret=",
            normalized,
        ):
            raise ValueError("请先移除敏感内容")
        if (
            not isinstance(doc, dict)
            or doc.get("specVersion") != "1.7"
            or doc.get("bomFormat") != "CycloneDX"
        ):
            raise ValueError("仅接受 CycloneDX 1.7 JSON")
        if len(doc.get("components", [])) > 10000:
            raise ValueError("组件数超过 10000，请分制品导入")
        err = next(validator().iter_errors(doc), None)
        if err:
            raise ValueError("未通过 CycloneDX 1.7 校验，请检查 " + err.json_path[:120])
    except (json.JSONDecodeError, RecursionError, UnicodeError, TypeError):
        raise ValueError("报告结构或编码无效") from None
    return doc


def prop(obj, key):
    values = [
        p.get("value", "")
        for p in obj.get("properties", [])
        if p["name"] == "bin-cbom:" + key
    ]
    if len(values) > 1:
        raise ValueError("重复的制品属性")
    return values[0] if values else ""


def inventory(doc):
    files = []
    assets = []
    refs = set()
    locations = defaultdict(list)
    for c in doc.get("components", []):
        ref = c.get("bom-ref", "")
        if ref and ref in refs:
            raise ValueError("组件引用不唯一")
        if ref:
            refs.add(ref)
        if c.get("components"):
            raise ValueError("暂不支持嵌套组件，请先按制品拆分报告")
        if c["type"] == "cryptographic-asset":
            assets.append(c)
            continue
        digests = {
            h["content"].lower() for h in c.get("hashes", []) if h["alg"] == "SHA-256"
        }
        if len(digests) > 1:
            raise ValueError("文件摘要冲突")
        path = prop(c, "path")
        item = {
            "path": path,
            "name": c["name"],
            "sha": next(iter(digests), ""),
            "arch": prop(c, "arch"),
            "ref": ref,
        }
        if path:
            locations[path].append(item)
        files.append(item)
    items = []
    for c in assets:
        points = []
        for o in c.get("evidence", {}).get("occurrences", []):
            context = o.get("additionalContext", "")
            match = re.match(
                r"^method=[\w-]+; confidence=(low|medium|high); evidence=([\w-]+)(?:;|$)",
                context,
            )
            kind = match[2] if match and match[2] in KINDS else "unknown"
            path = o["location"]
            owners = locations.get(path, [])
            points.append(
                {
                    "path": path,
                    "kind": kind,
                    "confidence": match[1] if match else "unknown",
                    "sha": owners[0]["sha"] if len(owners) == 1 else "",
                    "symbol": o.get("symbol", ""),
                    "context": context,
                }
            )
        items.append(
            {
                "name": c["name"],
                "type": c.get("cryptoProperties", {}).get("assetType", "unknown"),
                "ref": c.get("bom-ref", ""),
                "points": points,
            }
        )
    return files, items


def metadata(doc, build, run, raw):
    allowed = {
        "label",
        "commit",
        "artifact",
        "manifest",
        "platform",
        "scope",
        "profile",
        "features",
        "lock",
        "settings",
        "report",
        "strip",
    }
    if not isinstance(build, dict) or build.keys() - allowed:
        raise ValueError("构建声明有未知字段")
    info = {k: clean(build.get(k), 128, optional=True) for k in allowed - {"features"}}
    features = build.get("features")
    if features is not None:
        if not isinstance(features, list) or len(features) > 256:
            raise ValueError("features 应为字符串数组")
        info["features"] = sorted({clean(v, 96, r"[\w+./:-]+") for v in features})
    for k in ("artifact", "manifest", "lock", "report"):
        info[k] = info[k].removeprefix("sha256:")
        if info[k] and not re.fullmatch(HEX, info[k]):
            raise ValueError(k + " 需要完整的小写 SHA-256")
    if info["commit"] and (
        not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", info["commit"])
        or info["commit"] != run["sha"]
    ):
        raise ValueError("提交与当前源码版本不符，请先切换版本")
    if info["scope"] not in ("", "file", "image", "history", "archive"):
        raise ValueError("扫描范围无效")
    if info["strip"] not in ("", "yes", "no"):
        raise ValueError("strip 仅接受 yes 或 no")
    report = hashlib.sha256(raw.encode()).hexdigest()
    if info["report"] and info["report"] != report:
        raise ValueError("构建声明与报告摘要不符")
    supplied = bool(info["report"])
    info["report"] = report
    files, assets = inventory(doc)
    if info["artifact"] and not any(f["sha"] == info["artifact"] for f in files):
        raise ValueError("报告中没有匹配的文件摘要，已拒绝绑定")
    meta = doc.get("metadata", {})
    container = meta.get("component", {}).get("type") == "container"
    if container and info["scope"] == "file":
        raise ValueError("容器报告不能标为单文件")
    if info["scope"] == "file" and len(files) != 1:
        raise ValueError("单文件报告需要恰好一个制品")
    coverage = prop(meta, "scan-coverage")
    if coverage not in ("complete", "partial", "unsupported"):
        coverage = "unknown"
    warnings = [
        p.get("value", "")
        for p in meta.get("properties", [])
        if p["name"] == "bin-cbom:scan-warning"
    ]
    if warnings and coverage == "complete":
        coverage = "partial"
    tools = meta.get("tools", {})
    tools = tools.get("components", []) if isinstance(tools, dict) else tools
    engine = ", ".join(t.get("name", "") + "@" + t.get("version", "") for t in tools)
    ready = bool(
        supplied
        and info["commit"]
        and info["artifact"]
        and (
            info["scope"] == "file"
            and not info["manifest"]
            or info["scope"] == "image"
            and info["manifest"]
            and container
        )
    )
    info.update(
        coverage=coverage,
        warnings=warnings,
        engine=engine,
        ready=ready,
        assets=len(assets),
        occurrences=sum(len(a["points"]) for a in assets),
        files=len(files),
    )
    return info


def observed(c, run, m):
    counts = Counter()
    matched = []
    # Only events for a service bound to this project in its current organization.
    for row in c.execute(
        """SELECT o.* FROM observations o JOIN bindings b
        ON o.org=b.org AND o.service=b.service AND o.env=b.env
        WHERE b.org=? AND b.url=? ORDER BY o.observed DESC,o.id DESC""",
        (run["org"], run["url"]),
    ):
        d = json.loads(row["doc"])
        if d.get("commit") and d["commit"] != run["sha"]:
            continue
        keys = (
            ["commit", "artifact", "manifest"]
            if m["scope"] == "image"
            else ["commit", "artifact"]
        )
        if (
            not m["ready"]
            or m["coverage"] != "complete"
            or not all(d.get(k) for k in keys)
        ):
            counts["missing"] += 1
        elif any(d[k] != m[k] for k in keys) or d.get("manifest", "") != m["manifest"]:
            counts["other"] += 1
        elif not (d.get("algorithm") and d.get("operation")):
            counts["missing"] += 1
        else:
            counts["matched"] += 1
            if len(matched) < 100:
                matched.append(
                    {k: row[k] for k in ("env", "service", "trace", "span", "observed")}
                    | {k: d.get(k, "") for k in ("algorithm", "operation", "route")}
                )
    return {"counts": counts, "events": matched}


def compare(left, right):
    a, one = left
    b, two = right
    guards = []
    if not (a["ready"] and b["ready"]):
        guards.append("文件或构建归属不完整")
    if a["coverage"] != "complete" or b["coverage"] != "complete":
        guards.append("扫描覆盖不完整")
    for k, label in [
        ("platform", "平台"),
        ("engine", "引擎版本"),
        ("settings", "规则配置"),
        ("scope", "扫描范围"),
    ]:
        if (
            not a[k]
            or a[k] != b[k]
            or k == "engine"
            and any(not t.partition("@")[2] for t in a[k].split(", "))
        ):
            guards.append(label + "缺失或不同")
    changed = [
        k
        for k in (
            "commit",
            "artifact",
            "manifest",
            "features",
            "profile",
            "strip",
            "lock",
        )
        if a.get(k) != b.get(k)
    ]
    result = {"guards": guards, "changed": changed}
    if guards:
        return result

    def facts(items):
        return Counter((v["type"], v["name"]) for v in items)

    x, y = facts(one), facts(two)

    def delta(diff):
        return [
            {"type": k[0], "name": k[1], "count": n} for k, n in sorted(diff.items())
        ]

    def kinds(items):
        return Counter(
            (v["type"], v["name"], p["kind"])
            for v in items
            for p in v["points"]
            if (v["type"], v["name"]) in common
        )

    common = x.keys() & y.keys()
    before, after = kinds(one), kinds(two)
    result["evidence"] = [
        {
            "type": k[0],
            "name": k[1],
            "kind": k[2],
            "before": before[k],
            "after": after[k],
        }
        for k in sorted(before.keys() | after.keys())
        if before[k] != after[k]
    ]
    result.update(added=delta(y - x), lost=delta(x - y), shared=sum((x & y).values()))
    return result


def handle(c, action, x, actor):
    run = c.execute(
        """SELECT r.*,p.org FROM runs r JOIN projects p ON p.url=r.url
       WHERE r.id=? AND p.org=? AND r.state='完成'""",
        (int(x["run"]), int(x["org"])),
    ).fetchone()
    if not run:
        raise ValueError("请选择当前组织内已完成的源码版本")

    def row(uid, same=True):
        data = c.execute(
            """SELECT b.* FROM builds b JOIN runs r ON b.run=r.id
            WHERE b.id=? AND r.url=? AND (?=0 OR b.run=?)""",
            (int(uid), run["url"], int(same), run["id"]),
        ).fetchone()
        if not data:
            raise ValueError("该版本下找不到报告")
        return data

    if action == "artifact-list":
        return [
            {
                "id": r["id"],
                "run": r["run"],
                "created": r["created"],
                "meta": json.loads(r["meta"]),
            }
            for r in c.execute(
                """SELECT b.id,b.run,b.created,b.meta FROM builds b JOIN runs r
            ON b.run=r.id WHERE r.url=? ORDER BY b.id DESC""",
                (run["url"],),
            )
        ]
    if action == "artifact-import":
        raw = x["raw"]
        doc = parse(raw)
        meta = metadata(doc, x.get("build", {}), run, raw)
        serialized = canonical(meta)
        key = hashlib.sha256(serialized.encode()).hexdigest()
        created = c.execute(
            "INSERT OR IGNORE INTO builds(run,fingerprint,meta,report) VALUES(?,?,?,?)",
            (run["id"], key, serialized, zlib.compress(raw.encode())),
        ).rowcount
        uid = c.execute(
            "SELECT id FROM builds WHERE run=? AND fingerprint=?", (run["id"], key)
        ).fetchone()[0]
        audit(
            c,
            actor,
            "导入制品清单" if created else "复用制品清单",
            f"扫描 #{run['id']} · 报告 #{uid}",
        )
        return {"id": uid, "duplicate": not created}
    data = row(x["id"])
    uid = data["id"]
    if action == "artifact-drop":
        c.execute("DELETE FROM builds WHERE id=?", (uid,))
        audit(c, actor, "撤销制品导入", f"扫描 #{run['id']} · 报告 #{uid}")
        return {}
    raw = zlib.decompress(data["report"]).decode()
    if action == "artifact-export":
        audit(c, actor, "导出制品报告", f"报告 #{uid}")
        return {"raw": raw}
    m = json.loads(data["meta"])
    files, assets = inventory(json.loads(raw))
    out = {"meta": m, "files": files, "assets": assets, "runtime": observed(c, run, m)}
    if x.get("baseline"):
        base = row(x["baseline"], False)
        if uid == base["id"]:
            raise ValueError("请选另一份报告")
        out["diff"] = compare(
            (
                json.loads(base["meta"]),
                inventory(json.loads(zlib.decompress(base["report"])))[1],
            ),
            (m, assets),
        )
    return out
