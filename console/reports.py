"""Run upstream checks on the original findings, before human corrections."""

import json
import uuid
import zlib
from datetime import UTC, datetime
from pathlib import Path

from cryptogrep.policy import Checker, Status, load_policies
from cryptogrep.registry import default_registry

from cryptogrep import __version__, cbom, sarif


def checks():
    paths = sorted(
        (Path(__file__).resolve().parents[1] / "cryptogrep" / "policies").glob("*.json")
    )
    registry = default_registry()
    return Checker(load_policies(paths, registry), registry)


def facts(h, checker, root):
    # Keep only the location and role of source evidence, never argument values.
    sources = [
        {
            "path": str(loc.path.relative_to(root)),
            "line": loc.start_line,
            "col": loc.start_column,
            "role": "接收对象"
            if e.position is None
            else ("类型参数" if e.type_argument else "参数") + str(e.position),
        }
        for e in h.evidence
        if (loc := e.location) and loc.path.is_relative_to(root)
    ]
    return {
        "usage": "类型引用"
        if h.type_reference
        else "调用"
        if h.syntax == "call"
        else "引用",
        "sources": sources,
        "module": h.module,
        "engine_alg": h.columns.algorithm or "未知",
        "keySize": h.columns.key_size,
        "assetType": h.columns.type,
        "policies": [r.to_dict() for r in checker.results(h) if r.status != Status.OK],
    }


def native(root, findings):
    """Keep repository-relative locations. Strip source text and workstation paths."""
    bom = cbom.document(
        findings,
        default_registry(),
        tool_version=__version__,
        serial=uuid.uuid4(),
        timestamp=datetime.now(UTC),
    )
    prefix = root.as_uri() + "/"
    for component in bom["components"]:
        for entry in component.get("evidence", {}).get("occurrences", []):
            entry.pop("additionalContext", None)
            entry["location"] = entry["location"].removeprefix(prefix)
    log = sarif.document(
        findings, None, set(), tool_version=__version__, working_directory=root
    )
    run = log["runs"][0]
    run.pop("invocations", None)
    # Portable virtual root. Never include the operator's checkout directory.
    run["originalUriBaseIds"] = {"SRCROOT": {"uri": "file:///workspace/"}}
    for result in run.get("results", []):
        for location in result["locations"] + result.get("relatedLocations", []):
            ref = location["physicalLocation"]["artifactLocation"]
            ref["uri"] = ref["uri"].removeprefix(prefix)
            ref["uriBaseId"] = "SRCROOT"
    return {"cbom": bom, "sarif": log}


def save(c, run, documents):
    c.executemany(
        "INSERT OR REPLACE INTO reports VALUES (?,?,?)",
        [(run, k, zlib.compress(json.dumps(v).encode())) for k, v in documents.items()],
    )


def read(c, run, kind):
    row = c.execute(
        "SELECT body FROM reports WHERE run=? AND kind=?", (run, kind)
    ).fetchone()
    if not row:
        raise ValueError(
            "该版本没有可核对的引擎报告。请在本地分析完成后重试，或重新扫描。"
        )
    return json.loads(zlib.decompress(row[0]))
