"""Read the installed engine catalogs and apply local, versioned output policies."""

import json
import re
import tomllib
from functools import lru_cache
from pathlib import Path

from access import audit
from cryptogrep.languages import available_languages

import cryptogrep

BASE = Path(cryptogrep.__file__).parent


@lru_cache
def catalogs():
    languages = {}
    for name in available_languages():
        info = tomllib.loads((BASE / "languages" / name / "language.toml").read_text())
        libs = {}
        for sub in info.get("catalogs", [name]):
            for f in sorted((BASE / "catalogs" / sub).glob("*.classification.json")):
                data = json.loads(f.read_text())
                libs[data["library"]] = data
        languages[name] = {"grammars": info["grammars"], "libs": libs}
    return languages


def overview(c):
    return {
        "languages": {
            k: {"grammars": v["grammars"], "libs": sorted(v["libs"])}
            for k, v in catalogs().items()
        },
        **snapshot(c),
    }


def snapshot(c, version=None):
    row = c.execute(
        "SELECT * FROM policies ORDER BY id DESC LIMIT 1"
        if version is None
        else "SELECT * FROM policies WHERE id=?",
        () if version is None else (version,),
    ).fetchone()
    return {"version": row["id"], "changes": json.loads(row["changes"])}


def entries(lang, lib):
    data = catalogs()[lang]["libs"][lib]
    for module, m in data["modules"].items():
        for kind in ("symbols", "prefixes", "default"):
            rules = m.get(kind, {})
            if kind == "default" and rules:
                rules = {"*": rules}
            for k, v in rules.items():
                yield (module, kind, k, v)


def lookup(x):
    lang, lib = x["lang"], x["lib"]
    q = x.get("q", "").strip().casefold()
    found = []
    tables = catalogs()[lang]["libs"][lib].get("tables", {})
    examples = {}
    for name, table in tables.items():
        examples[name] = [
            (arg, facts["algorithm"])
            for arg, facts in table.get("strings", {}).items()
            if isinstance(facts, dict) and isinstance(facts.get("algorithm"), str)
        ]
    for m, kind, k, v in entries(lang, lib):
        mapped = {}
        if isinstance(v, dict):
            for pos, desc in v.get("arguments", {}).items():
                if (
                    isinstance(desc, dict)
                    and desc.get("table") in examples
                    and examples[desc["table"]]
                ):
                    mapped[pos] = examples[desc["table"]]
        if (
            q
            and q
            not in (
                m + " " + k + " " + json.dumps([v, mapped], ensure_ascii=False)
            ).casefold()
        ):
            continue
        if len(found) == 80:
            return {"items": found, "more": True}
        found.append(
            {"module": m, "kind": kind, "symbol": k, "details": v, "mapped": mapped}
        )
    return {"items": found, "more": False}


def configure(c, x, actor):
    old = snapshot(c)
    if x["version"] != old["version"]:
        raise ValueError("规则已更新，请重新打开规则页")
    lang, lib = x["lang"], x.get("lib", "")
    module, symbol = x.get("module", ""), x.get("symbol", "")
    key = [lang, lib, module, symbol]
    if (
        lang not in catalogs()
        or (lib and lib not in catalogs()[lang]["libs"])
        or (
            (module or symbol)
            and not any(
                m == module and k == symbol and kind == "symbols"
                for m, kind, k, _ in entries(lang, lib)
            )
        )
    ):
        raise ValueError("规则不在当前引擎目录中")
    action = x["mode"]
    alg = x.get("alg", "").strip() if action == "replace" else ""
    if action not in ("reset", "exclude", "replace") or (
        action == "replace"
        and (not symbol or not re.fullmatch(r"[\w +./():_-]{1,80}", alg))
    ):
        raise ValueError("请选择具体方法，算法名需为 1 至 80 个字符")
    changes = [r for r in old["changes"] if r["key"] != key]
    if action != "reset":
        changes.append({"key": key, "alg": alg})
    if len(changes) > 2000:
        raise ValueError("本地规则已达上限")
    rev = c.execute(
        "INSERT INTO policies(changes) VALUES(?)", (json.dumps(changes),)
    ).lastrowid
    audit(
        c,
        actor,
        "修改扫描规则",
        f"v{rev} · {' / '.join(filter(None, key))} · "
        + (alg or ("恢复" if action == "reset" else "排除")),
    )
    return overview(c)


def apply(policy, lang, h):
    for key in [
        (lang, "", "", ""),
        (lang, h.library, "", ""),
        (lang, h.library, h.module, h.symbol),
    ]:
        if key in policy:
            return policy[key] or None
    return h.columns.algorithm or "未知"
