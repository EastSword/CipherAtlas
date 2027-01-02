#!/usr/bin/env python3
"""Prepare a local build declaration. No commands, remote fetches or uploads."""

import argparse
import hashlib
import json
import re
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def cargo_features(log, artifact):
    matches = []
    done = False
    with log.open(encoding="utf-8") as stream:
        for line in stream:
            event = json.loads(line)
            if done:
                raise ValueError("需要单次 Cargo 构建的 JSONL")
            if event.get("reason") == "build-finished":
                done = event.get("success") is True
                if not done:
                    raise ValueError("Cargo 构建未成功")
            if (
                event.get("reason") == "compiler-artifact"
                and event.get("executable")
                and Path(event["executable"]).resolve() == artifact.resolve()
            ):
                matches.append(sorted(event["features"]))
    if not done or len(matches) != 1:
        raise ValueError("没有唯一匹配的可执行文件记录，请在原构建目录生成声明")
    return matches[0]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("report", "artifact"):
        p.add_argument("--" + key, type=Path, required=True)
    for key in ("commit", "platform", "label", "settings"):
        p.add_argument("--" + key, required=True)
    p.add_argument(
        "--scope", choices=["file", "image", "history", "archive"], default="file"
    )
    p.add_argument("--manifest", type=Path, help="Exact platform manifest JSON bytes")
    p.add_argument("--cargo-log", type=Path)
    p.add_argument("--lock", type=Path)
    p.add_argument("--profile", default="")
    p.add_argument("--strip", choices=["yes", "no"], default="")
    a = p.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", a.commit):
        p.error("请指定完整 Git 提交")
    if (a.scope in ("image", "history")) != bool(a.manifest):
        p.error("仅镜像与全层视图需要平台 manifest")
    report = a.report.read_bytes()
    doc = json.loads(report)
    artifact = digest(a.artifact)
    if not any(
        h["alg"] == "SHA-256" and h["content"].lower() == artifact
        for c in doc["components"]
        if c["type"] != "cryptographic-asset"
        for h in c.get("hashes", [])
    ):
        p.error("报告没有该文件摘要")
    out = {
        k: getattr(a, k)
        for k in (
            "label",
            "commit",
            "scope",
            "platform",
            "profile",
            "settings",
            "strip",
        )
    }
    out.update(artifact=artifact, report=hashlib.sha256(report).hexdigest())
    if a.manifest:
        raw = a.manifest.read_bytes()
        m = json.loads(raw)
        if (
            m.get("schemaVersion") != 2
            or "config" not in m
            or not isinstance(m.get("layers"), list)
        ):
            p.error("请提供平台 manifest，不能使用 index 或 config")
        out["manifest"] = hashlib.sha256(raw).hexdigest()
    if a.cargo_log:
        out["features"] = cargo_features(a.cargo_log, a.artifact)
    if a.lock:
        out["lock"] = digest(a.lock)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
