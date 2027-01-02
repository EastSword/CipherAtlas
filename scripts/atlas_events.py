"""Offline OTLP JSON conversion and passive, opt-in TLS observations. No network I/O."""

import argparse
import hashlib
import json
import secrets
import ssl
import sys
from datetime import UTC, datetime
from pathlib import Path

FIELDS = {
    "http.route": "route",
    "service.version": "commit",
    "tls.cipher": "suite",
    "tls.curve": "group",
    "cipheratlas.operation": "operation",
    "cipheratlas.algorithm": "algorithm",
    "cipheratlas.key_alias": "key",
    "cipheratlas.key_version": "version",
    "cipheratlas.commit": "commit",
    "cipheratlas.artifact_sha256": "artifact",
    "cipheratlas.manifest_sha256": "manifest",
    "cipheratlas.tls_group": "group",
    "cipheratlas.cert_sha256": "cert",
}


def tls_event(
    connection,
    service,
    env,
    *,
    trace=None,
    span=None,
    parent=None,
    route=None,
    commit=None,
    include_public_cert=False,
):
    """Call after a TLS handshake on an existing application socket or SSLObject."""
    suite = connection.cipher()
    protocol = connection.version()
    if not suite or not protocol:
        raise ValueError("TLS 握手未完成")
    event = {
        "service": service,
        "env": env,
        "trace": trace or secrets.token_hex(16),
        "span": span or secrets.token_hex(8),
        "time": datetime.now(UTC).isoformat(),
        "operation": "tls",
        "tls": protocol,
        "suite": suite[0],
    }
    for name, value in (("parent", parent), ("route", route), ("commit", commit)):
        if value:
            event[name] = value
    der = connection.getpeercert(binary_form=True)
    if der:
        event["cert"] = hashlib.sha256(der).hexdigest()
        if include_public_cert:
            event["pem"] = ssl.DER_cert_to_PEM_cert(der)
    return event


def strings(value):
    return {
        a["key"]: a["value"]["stringValue"]
        for a in value.get("attributes", [])
        if "stringValue" in a.get("value", {})
    }


def convert(doc, default_env=None):
    for resource in doc["resourceSpans"]:
        base = strings(resource["resource"])
        for scope in resource["scopeSpans"]:
            for s in scope["spans"]:
                attrs = {**base, **strings(s)}
                env = (
                    attrs.get("deployment.environment.name")
                    or attrs.get("deployment.environment")
                    or default_env
                )
                if not env:
                    raise ValueError("缺少部署环境，请指定 --env")
                seconds, nanos = divmod(int(s["startTimeUnixNano"]), 10**9)
                item = {
                    "trace": s["traceId"],
                    "span": s["spanId"],
                    "service": base["service.name"],
                    "env": env,
                    "time": datetime.fromtimestamp(seconds, UTC)
                    .replace(microsecond=nanos // 1000)
                    .isoformat(),
                }
                if s.get("parentSpanId") and s["parentSpanId"] != "0" * 16:
                    item["parent"] = s["parentSpanId"]
                for k, v in FIELDS.items():
                    if attrs.get(k):
                        item[v] = attrs[k]
                if "route" in item:
                    method = (
                        attrs.get("http.request.method")
                        or attrs.get("http.method")
                        or "HTTP"
                    )
                    item["route"] = method.upper() + " " + item["route"]
                if "commit" in item and (
                    len(item["commit"]) not in {40, 64}
                    or not all(c in "abcdef0123456789" for c in item["commit"])
                ):
                    item.pop("commit")
                if attrs.get("tls.protocol.version"):
                    item["tls"] = (
                        attrs.get("tls.protocol.name", "TLS").upper()
                        + attrs["tls.protocol.version"]
                    )
                yield item


def batches(events):
    """Use decimal bytes so each compact UTF-8 array fits the browser form."""
    chunk = []
    size = 2
    for event in events:
        item = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
        if len(item) + 2 > 480000:
            raise ValueError("单条事件过大")
        if len(chunk) >= 500 or size + len(item) + 1 > 480000:
            yield b"[" + b",".join(chunk) + b"]"
            chunk = []
            size = 2
        chunk.append(item)
        size += len(item) + 1
    if chunk:
        yield b"[" + b",".join(chunk) + b"]"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Convert OTLP trace JSON on stdin to metadata-only events."
    )
    parser.add_argument("--env")
    parser.add_argument(
        "--out-dir",
        type=Path,
        help="Write import batches into a new private directory.",
    )
    args = parser.parse_args()
    try:
        events = list(convert(json.load(sys.stdin), args.env))
        if args.out_dir:
            args.out_dir.mkdir(mode=0o700)
            for index, chunk in enumerate(batches(events), 1):
                with (args.out_dir / f"atlas-events-{index:04d}.json").open(
                    "xb"
                ) as output:
                    output.write(chunk)
        else:
            print(json.dumps(events, ensure_ascii=False))
    except FileExistsError:
        parser.error("输出目录已存在，请使用新目录以免覆盖以前的记录")
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError, OSError):
        parser.error(
            "请提供有效的 OTLP Trace JSON，包含服务、环境、十六进制 ID 和开始时间"
        )
