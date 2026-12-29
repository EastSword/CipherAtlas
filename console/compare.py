"""Compare original scanner hits independently of manual review."""

from collections import Counter, defaultdict


def grouped(c, run):
    groups = defaultdict(list)
    for r in c.execute(
        "SELECT id,path,line,col,lib,symbol,alg,op FROM hits WHERE run=? ORDER BY path,line,col,id",
        (run,),
    ):
        key = tuple(r[k] for k in ("path", "lib", "symbol", "alg", "op"))
        groups[key].append(dict(r))
    return groups


def compare(c, a, b):
    versions = [
        c.execute("SELECT * FROM runs WHERE id=?", (i,)).fetchone() for i in (a, b)
    ]
    if (
        a == b
        or not all(r and r["state"] == "完成" for r in versions)
        or versions[0]["url"] != versions[1]["url"]
    ):
        raise ValueError("请选择同一项目的两次成功扫描")
    left, right = grouped(c, a), grouped(c, b)
    removed = []
    added = []
    same = 0
    ambiguous = 0
    for key in sorted(left.keys() | right.keys()):
        old, new = left[key], right[key]
        # Pair identical locations first, then cancel remaining occurrences by count.
        positions = {(r["line"], r["col"]) for r in new}
        shared = positions & {(r["line"], r["col"]) for r in old}
        for seq in (old, new):
            seq.sort(key=lambda r: (r["line"], r["col"]) not in shared)
        n = min(len(old), len(new))
        same += n
        if n and len(old) != len(new):
            ambiguous += 1
        removed.extend(old[n:])
        added.extend(new[n:])
    counts = [
        Counter(r["alg"] for group in side.values() for r in group)
        for side in (left, right)
    ]
    totals = [
        {"alg": k, "before": counts[0][k], "after": counts[1][k]}
        for k in sorted(counts[0].keys() | counts[1].keys())
    ]
    warnings = []
    if versions[0]["engine"] != versions[1]["engine"]:
        warnings.append("扫描规则版本不同，结果可能受工具变化影响。")
    if any(r["skipped"] for r in versions):
        warnings.append("有文件未完成扫描，请核对缺失项。")
    if ambiguous:
        warnings.append("同文件有重复调用，变化位置仅供复核。")
    if versions[0]["sha"] == versions[1]["sha"]:
        warnings.append("两次提交相同。")
    return {
        "added": added,
        "removed": removed,
        "same": same,
        "totals": totals,
        "warnings": warnings,
    }
