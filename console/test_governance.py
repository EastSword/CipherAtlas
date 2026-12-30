"""Local integration tests for runtime evidence. Never contact a real service."""

import json
import secrets
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import server as app
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_workspace import URL, initialize

pytest_plugins = ["test_workspace"]

ROOT = {
    "env": "test",
    "service": "gateway",
    "trace": "ab" * 16,
    "span": "11" * 8,
    "time": "2025-01-01T00:00:00Z",
}
CHILD = dict(
    ROOT,
    service="payments",
    span="22" * 8,
    parent=ROOT["span"],
    route="POST /orders",
    commit="a" * 40,
    algorithm="RSA",
    key="orders",
    version="v1",
)
TASK = {
    "title": "变更验证",
    "owner": "应用组",
    "due": "2030-01-01",
    "note": "核对签名回归报告",
}


def post(client, action, status=200, **values):
    reply = client.post(action, json={"org": 0, **values})
    assert reply.status_code == status, reply.text
    return reply.json()


def board(client, org=0):
    result = client.get(f"govern/{org}")
    assert result.is_success, result.text
    return result.json()


@pytest.fixture
def events(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import atlas_events

    return atlas_events


def test_ingest_atomic_scope_and_reviewer(local):
    assert local.get("govern/0").status_code == 401
    user = initialize(local)
    oid = post(local, "org", name="团队")["id"]
    assert post(local, "observe", records=[CHILD, ROOT, CHILD]) == {
        "inserted": 2,
        "duplicates": 1,
    }
    post(local, "observe", records=[dict(ROOT, env="preprod")])
    post(local, "observe", records=[ROOT], org=oid)
    assert len(board(local)["traces"]) == 2
    assert not board(local, oid)["assets"]
    for invalid in [
        dict(ROOT, service="different"),
        dict(ROOT, key_material="test"),
        dict(ROOT, route="GET /?token=secret"),
        dict(CHILD, key="aa" * 32),
        dict(ROOT, trace="0" * 32),
    ]:
        post(
            local,
            "observe",
            400,
            records=[dict(CHILD, trace="ab" * 15 + "cd", version="v2"), invalid],
        )
    assert len(board(local)["assets"]) == 1
    cycle = dict(ROOT, trace="cc" * 16, parent=CHILD["span"])
    post(local, "observe", records=[cycle])
    post(local, "observe", 400, records=[dict(CHILD, trace=cycle["trace"])])
    person = {"name": "reader", "password": secrets.token_urlsafe(25)}
    post(
        local,
        "reviewer",
        name=person["name"],
        new=person["password"],
        password=user["password"],
    )
    post(local, "logout")
    post(local, "login", **person)
    assert len(board(local)["traces"]) == 3
    assert len(post(local, "trace", trace=ROOT["trace"], env="test")) == 2
    for op in app.governance.ACTIONS:
        post(local, op, 403)


def test_source_binding_requires_exact_revision_and_project(local):
    user = initialize(local)
    oid = post(local, "org", name="团队")["id"]
    with app.db() as c:
        c.execute(
            "INSERT INTO runs(id,url,sha,state) VALUES(1,?,?,'完成')",
            (URL, CHILD["commit"]),
        )
        c.execute("INSERT INTO projects VALUES(?,0)", (URL,))
        c.execute(
            "INSERT INTO hits(id,run,alg,path,line,detail) VALUES(1,1,'RSA','orders.go',9,?)",
            (json.dumps({"routes": [{"route": CHILD["route"]}]}),),
        )
    post(
        local,
        "observe",
        records=[
            CHILD,
            dict(CHILD, span="33" * 8, commit="b" * 40),
            dict(CHILD, span="44" * 8, route="POST /other"),
        ],
    )

    def links():
        return [
            len(r["links"])
            for r in post(local, "trace", trace=ROOT["trace"], env="test")
        ]

    assert links() == [0, 0, 0]
    link = {"url": URL, "env": "test", "service": "payments"}
    post(local, "bind", 400, org=oid, **link)
    post(local, "bind", **link)
    assert links() == [1, 0, 0]
    post(local, "task", kind="hit", target=1, **TASK)
    post(local, "move", url=URL, to=oid, **{"from": 0})
    assert links() == [0, 0, 0]
    assert (
        not board(local)["tasks"]
        and board(local, oid)["tasks"][0]["path"] == "orders.go"
    )
    post(
        local,
        "delete",
        url=URL,
        confirm="repo",
        password=user["password"],
        **{"from": oid},
    )
    assert not board(local, oid)["tasks"]
    assert len(board(local)["assets"]) == 1


def test_retired_key_activity_and_migration(local):
    initialize(local)
    oid = post(local, "org", name="团队")["id"]
    post(local, "observe", records=[CHILD])
    old = board(local)["assets"][0]
    assert old["status"] == "待补全"
    key = {
        "kind": "密钥",
        "name": "orders",
        "env": "test",
        "owner": "应用组",
        "version": "v2",
        "algorithm": "RSA",
    }
    expired = post(local, "material", due="2001-01-01", **key)["id"]
    post(local, "retire", 400, id=old["id"], rev=0, replacement=expired)
    new = post(local, "material", due="2099-01-01", **dict(key, version="v3"))["id"]
    post(local, "retire", id=old["id"], rev=0, replacement=new)
    late = dict(CHILD, trace="de" * 16, time=datetime.now(UTC).isoformat())
    post(local, "observe", records=[late])
    assert {a["status"] for a in board(local)["assets"]} == {
        "已登记",
        "轮换逾期",
        "退役后仍使用",
    }
    task = dict(kind="asset", target=old["id"], **TASK)
    post(local, "task", 400, org=oid, **task)
    tid = post(local, "task", **task)["id"]
    post(local, "task", 400, **task)
    step = {"id": tid, "note": "验收经过"}
    post(local, "advance", 400, rev=0, state="已完成", **step)
    post(local, "advance", rev=0, state="进行中", **step)
    post(local, "advance", 400, rev=0, state="待验证", **step)
    post(local, "advance", rev=1, state="待验证", **step)
    post(local, "advance", 400, rev=2, state="已完成", **step)
    post(local, "advance", rev=2, state="已完成", proof="REPORT-01", **step)
    assert len(board(local)["tasks"][0]["history"]) == 4
    post(local, "advance", rev=3, state="进行中", **step)
    assert board(local)["tasks"][0]["state"] == "进行中"


def test_tls_metadata_from_sslobject(local, events, tmp_path):
    initialize(local)
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=10))
        .public_key(private.public_key())
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .sign(private, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    secret = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    bundle = tmp_path / "ephemeral.pem"
    bundle.write_text(pem + secret)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(bundle)
    bundle.unlink()
    client = ssl.create_default_context(cadata=pem)
    ci, co, si, so = [ssl.MemoryBIO() for _ in range(4)]
    a = client.wrap_bio(ci, co, server_hostname="localhost")
    b = server.wrap_bio(si, so, server_side=True)
    for _ in range(10):
        for peer, source, dest in [(a, co, si), (b, so, ci)]:
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            if source.pending:
                dest.write(source.read())
        if a.version() and b.version():
            break
    record = events.tls_event(a, "frontend", "test")
    assert (
        "pem" not in record
        and record["suite"] == b.cipher()[0]
        and record["tls"] == b.version()
    )
    assert record["cert"] == cert.fingerprint(hashes.SHA256()).hex()
    post(local, "observe", records=[record])
    row = board(local)["assets"][0]
    edit = {"id": row["id"], "owner": "service", "rev": row["rev"]}
    post(local, "material", 400, **edit, pem=secret)
    post(local, "material", **edit, pem=pem)
    post(local, "material", 400, **edit, pem=pem)
    enriched = events.tls_event(a, "frontend", "test", include_public_cert=True)
    post(local, "observe", 400, records=[dict(enriched, cert="a" * 64)])
    post(local, "observe", records=[enriched])
    asset = board(local)["assets"][0]
    assert (
        asset["status"] == "即将到期"
        and asset["total"] == 2
        and asset["info"]["bits"] == 256
    )
    with app.db() as c:
        assert "-----BEGIN" not in "".join(c.iterdump())


def test_otlp_allowlist(events):
    def attrs(**pairs):
        return [{"key": k, "value": {"stringValue": v}} for k, v in pairs.items()]

    span = {
        "traceId": ROOT["trace"],
        "spanId": ROOT["span"],
        "startTimeUnixNano": "1700000000000000000",
        "attributes": attrs(
            **{
                "http.request.method": "POST",
                "http.route": "/orders",
                "http.request.header.authorization": "omit",
                "cipheratlas.algorithm": "RSA",
                "url.full": "omit",
            }
        ),
    }
    resource = {
        "resource": {
            "attributes": attrs(
                **{"service.name": "gateway", "service.version": "1.2.0"}
            )
        },
        "scopeSpans": [{"spans": [span]}],
    }
    (event,) = events.convert({"resourceSpans": [resource]}, "test")
    assert event == dict(
        ROOT, time="2023-11-14T22:13:20+00:00", route="POST /orders", algorithm="RSA"
    )


def test_out_of_order_depth_limit_rolls_back(local):
    initialize(local)
    pending = [
        dict(ROOT, span=f"{i:016x}", parent=f"{i - 1:016x}") for i in range(257, 1, -1)
    ]
    assert post(local, "observe", records=pending)["inserted"] == 256
    post(local, "observe", 400, records=[dict(ROOT, span="0000000000000001")])
    assert board(local)["traces"][0]["total"] == 256


def test_offline_batches_preserve_utf8_and_order(events):
    sample = [ROOT] * 501 + [dict(CHILD, service="支付服务" * 30) for _ in range(800)]
    batches = list(events.batches(sample))
    assert all(
        len(item) <= 480000 and 0 < len(json.loads(item)) <= 500 for item in batches
    )
    assert [item for batch in batches for item in json.loads(batch)] == sample
