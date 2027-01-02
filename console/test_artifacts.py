"""Evidence must not turn a matching name into a runtime or retirement claim."""

import hashlib
import json
import runpy
import secrets
from pathlib import Path

import artifacts
import pytest
import server as app
from test_workspace import URL, initialize

pytest_plugins = ["test_workspace"]
SHA = "a" * 40
FILE = "f" * 64
MANIFEST = "b" * 64


def sample(coverage="complete", empty=False, image=False):
    files = [
        {
            "type": "application",
            "name": "lab",
            "bom-ref": "file",
            "hashes": [{"alg": "SHA-256", "content": FILE}],
            "properties": [{"name": "bin-cbom:path", "value": "/app"}],
        }
    ]
    if not empty:
        files.append(
            {
                "type": "cryptographic-asset",
                "name": "SHA-256",
                "bom-ref": "algo",
                "cryptoProperties": {"assetType": "algorithm"},
                "evidence": {
                    "occurrences": [
                        {
                            "location": "/app",
                            "symbol": "SHA256",
                            "additionalContext": "method=imported-symbol; confidence=high; evidence=external-dependency; section=.dynsym",
                        },
                        {"location": "unknown", "additionalContext": "unrecognized"},
                    ]
                },
            }
        )
    return json.dumps(
        {
            "bomFormat": "CycloneDX",
            "specVersion": "1.7",
            "version": 1,
            "metadata": {
                **(
                    {"component": {"type": "container", "name": "fixture"}}
                    if image
                    else {}
                ),
                "tools": {
                    "components": [
                        {"type": "application", "name": "lab", "version": "1"}
                    ]
                },
                "properties": [{"name": "bin-cbom:scan-coverage", "value": coverage}],
            },
            "components": files,
        }
    )


@pytest.fixture
def catalog(local):
    owner = initialize(local)
    with app.db() as c:
        for i, u in enumerate([URL, URL + "2", URL], 1):
            c.execute("INSERT OR IGNORE INTO projects VALUES(?,0)", (u,))
            c.execute(
                "INSERT INTO runs(id,url,sha,state) VALUES(?,?,?,'完成')", (i, u, SHA)
            )
    return owner


def call(client, action, **body):
    return client.post("artifact-" + action, json={"org": 0, "run": 1, **body})


def record(local, raw=None, **meta):
    text = raw or sample()
    build = {
        "artifact": FILE,
        "commit": SHA,
        "scope": "file",
        "platform": "linux/arm64",
        "settings": "base",
        "report": hashlib.sha256(text.encode()).hexdigest(),
        **meta,
    }
    return call(local, "import", raw=text, build=build)


def test_import_integrity_and_delete(local, catalog):
    assert call(local, "import", raw="{}").status_code == 400
    for patch in (
        {"commit": "c" * 40},
        {"report": "d" * 64},
        {"artifact": "e" * 64},
        {"scope": "bad"},
        {"features": "debug"},
    ):
        assert record(local, **patch).status_code == 400
    assert record(local).json() == {"id": 1, "duplicate": False}
    assert record(local).json()["duplicate"]
    assert len(call(local, "list").json()) == 1
    assert call(local, "export", id=1).json()["raw"] == sample()
    assert call(local, "detail", id=1, run=2).status_code == 400
    assert call(local, "detail", id=1, org=5).status_code == 400
    assert call(local, "drop", id=1, run=3).status_code == 400
    d = call(local, "detail", id=1).json()
    assert d["assets"][0]["points"][0]["sha"] == FILE
    assert d["assets"][0]["points"][1]["kind"] == "unknown"
    assert not d["assets"][0]["points"][1]["sha"]
    assert not d["runtime"]["events"]
    assert call(local, "drop", id=1).is_success
    assert not call(local, "list").json()
    assert record(local).is_success
    assert local.post(
        "delete",
        json={
            "url": URL,
            "from": 0,
            "confirm": "repo",
            "password": catalog["password"],
        },
    ).is_success
    with app.db() as c:
        assert not c.execute("SELECT * FROM builds").fetchall()


def test_runtime_requires_identity(local, catalog):
    assert record(
        local, sample(image=True), scope="image", manifest=MANIFEST
    ).is_success
    assert local.post(
        "bind", json={"org": 0, "env": "lab", "service": "digest", "url": URL}
    ).is_success
    event = {
        "commit": SHA,
        "artifact": FILE,
        "manifest": MANIFEST,
        "operation": "digest",
        "algorithm": "SHA-256",
        "env": "lab",
        "service": "digest",
        "trace": "11" * 16,
        "time": "2027-01-01T00:00:00Z",
    }
    events = [
        dict(event, span=f"{i:016x}", **v)
        for i, v in enumerate(
            [
                {},
                {"artifact": ""},
                {"manifest": "c" * 64},
                {"commit": ""},
                {"algorithm": ""},
                {"service": "other"},
            ],
            1,
        )
    ]
    res = local.post("observe", json={"org": 0, "records": events})
    assert res.is_success, res.text
    rt = call(local, "detail", id=1).json()["runtime"]
    assert rt["counts"] == {"matched": 1, "missing": 3, "other": 1}
    assert rt["events"][0]["algorithm"] == "SHA-256"
    assert record(
        local, sample("partial", image=True), scope="image", manifest=MANIFEST
    ).is_success
    assert not call(local, "detail", id=2).json()["runtime"]["events"]


def test_diff_gates_and_features(local, catalog):
    a = record(local, sample(empty=True), features=["linked"]).json()["id"]
    b = record(local, sample(empty=True), features=["use-digest", "linked"]).json()[
        "id"
    ]
    diff = call(local, "detail", id=b, baseline=a).json()["diff"]
    assert diff["changed"] == ["features"] and diff["shared"] == 0
    c = record(local).json()["id"]
    assert (
        call(local, "detail", id=c, baseline=a).json()["diff"]["added"][0]["name"]
        == "SHA-256"
    )
    for uid in [
        record(local, sample("partial")).json()["id"],
        record(local, settings="changed").json()["id"],
        call(local, "import", raw=sample()).json()["id"],
    ]:
        check = call(local, "detail", id=uid, baseline=a).json()["diff"]
        assert check["guards"] and "lost" not in check
    assert call(local, "import", run=2, raw=sample()).is_success
    assert (
        call(
            local, "detail", id=a, baseline=call(local, "list", run=2).json()[0]["id"]
        ).status_code
        == 400
    )


def test_reviewer(local, catalog):
    assert record(local).is_success
    password = secrets.token_urlsafe(28)
    assert local.post(
        "reviewer",
        json={"name": "reader", "new": password, "password": catalog["password"]},
    ).is_success
    local.post("logout", json={})
    assert call(local, "list").status_code == 401
    assert local.post("login", json={"name": "reader", "password": password}).is_success
    assert call(local, "detail", id=1).is_success
    for action in ("import", "export", "drop"):
        assert call(local, action, id=1, raw=sample()).status_code == 403


def test_cargo_filter(tmp_path):
    parse = runpy.run_path(str(Path(__file__).parents[1] / "scripts/atlas_build.py"))[
        "cargo_features"
    ]
    path = tmp_path / "build.jsonl"
    values = [
        {
            "reason": "compiler-artifact",
            "features": ["linked"],
            "executable": str(tmp_path / "lab"),
        },
        {"reason": "build-finished", "success": True},
    ]
    path.write_text("\n".join(map(json.dumps, values)))
    assert parse(path, tmp_path / "lab") == ["linked"]
    with pytest.raises(ValueError):
        parse(path, tmp_path / "other")


def test_schema_offline():
    with pytest.raises(ValueError):
        artifacts.parse(sample().replace('"1.7"', '"1.6"'))
    with pytest.raises(ValueError):
        artifacts.parse(sample().replace('"version": 1', '"version": -1'))
    with pytest.raises(ValueError):
        artifacts.parse('{"key":1,"key":2}')


def test_signal_change_and_no_unsigned_join(local, catalog):
    a = record(local).json()["id"]
    b = record(local, sample().replace("external-dependency", "defined-symbol")).json()[
        "id"
    ]
    diff = call(local, "detail", id=b, baseline=a).json()["diff"]
    assert not diff["lost"] and not diff["added"]
    assert {(s["kind"], s["before"], s["after"]) for s in diff["evidence"]} == {
        ("external-dependency", 1, 0),
        ("defined-symbol", 0, 1),
    }
    draft = record(local, report="").json()["id"]
    assert not call(local, "detail", id=draft).json()["meta"]["ready"]
    assert call(local, "detail", id=draft, baseline=a).json()["diff"]["guards"]


def test_actual_otel_fields():
    convert = runpy.run_path(
        str(Path(__file__).parents[1] / "scripts/atlas_events.py")
    )["convert"]
    data = {
        "service.name": "digest",
        "cipheratlas.artifact_sha256": FILE,
        "cipheratlas.manifest_sha256": MANIFEST,
        "cipheratlas.commit": SHA,
    }
    span = {
        "traceId": "ab" * 16,
        "spanId": "12" * 8,
        "startTimeUnixNano": "1800000000000000000",
    }
    event = next(
        convert(
            {
                "resourceSpans": [
                    {
                        "resource": {
                            "attributes": [
                                {"key": k, "value": {"stringValue": v}}
                                for k, v in data.items()
                            ]
                        },
                        "scopeSpans": [{"spans": [span]}],
                    }
                ]
            },
            "test",
        )
    )
    assert (event["commit"], event["artifact"], event["manifest"]) == (
        SHA,
        FILE,
        MANIFEST,
    )
