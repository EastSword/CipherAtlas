"""Static provenance and native report integration, using only local fixtures."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import lineage
import pytest
import reports
import server as app


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("CG_DATA", str(tmp_path))
    monkeypatch.setattr(app, "ROOT", tmp_path)
    app.init()
    root = tmp_path / "1"
    root.mkdir()
    with app.db() as c:
        c.execute(
            "INSERT INTO runs(id,state,url) VALUES (1,'扫描中','https://gitlab.example.org/demo/test')"
        )
        c.execute(
            "INSERT INTO projects VALUES ('https://gitlab.example.org/demo/test',0)"
        )
    return root


def scan():
    with (
        patch.object(app, "clone"),
        patch.object(subprocess, "check_output", return_value="1234567"),
    ):
        app.scan(1, "https://gitlab.example.org/demo/test", "", "")
    assert app.query("/api/runs")[0]["state"] == "完成"
    return app.query("/api/run/1")


def test_go_static_route_and_role(repo):
    (repo / "sign.go").write_text("""
package demo
import ("crypto"; keys "crypto/rsa"; "crypto/sha256";"crypto/rand")
func sign(k *keys.PrivateKey, msg []byte) {
    hash := sha256.Sum256(msg)
    keys.SignPSS(rand.Reader,k,crypto.SHA256,hash[:],nil)
}
""")
    (repo / "entry.go").write_text("""package demo
import "net/http"
func pay(){sign(key,data)}
func bind(){http.HandleFunc("POST /pay",pay);http.HandleFunc(path,pay)}
""")
    rows = scan()
    key = next(h for h in rows if h["symbol"] == "PrivateKey")
    assert key["usage"] == "类型引用" and key["status"] == "自动确认"
    hit = next(h for h in rows if h["symbol"] == "SignPSS")
    assert hit["confidence"] == "高" and hit["usage"] == "调用"
    assert hit["sources"][0]["role"] == "参数3"
    assert hit["routes"][0]["route"] == "POST /pay" and len(hit["routes"]) == 1
    assert [f["name"] for f in hit["routes"][0]["chain"]] == ["pay", "sign"]
    assert hit["function"]["name"] == "sign"
    assert any(p["policy"] == "quantum-vulnerable" for p in hit["policies"])
    org = app.query("/api/org/0")["rows"]
    assert [{k: h[k] for k in rows[0]} for h in org] == rows
    assert not app.query("/api/history/" + str(hit["id"]))
    app.revise(
        {
            "id": hit["id"],
            "rev": 0,
            "status": "待复核",
            "alg": hit["alg"],
            "note": "需业务核对",
        }
    )
    with app.db() as c:
        c.execute("UPDATE hits SET detail=NULL")
        c.execute("DELETE FROM reports")
    app.worker(1, extended=True, history=True)
    after = next(h for h in app.query("/api/run/1") if h["id"] == hit["id"])
    assert after["status"] == "待复核" and after["confidence"] == "高"
    with app.db() as c:
        assert reports.read(c, 1, "cbom")["specVersion"] == "1.7"


def test_python_decorator_and_dynamic(repo):
    (repo / "a.py").write_text("""import hashlib
@app.post("/order")
def pay():
    return digest()
def digest():
    return hashlib.sha256(data)
def unknown():
    return hashlib.new(name)
""")
    rows = scan()
    a = next(h for h in rows if h["symbol"] == "sha256")
    assert a["status"] == "自动确认"
    assert a["routes"][0]["route"] == "POST /order"
    b = next(h for h in rows if h["symbol"] == "new")
    assert b["status"] == "待复核" and b["confidence"] == "低"
    assert not b["routes"]


@pytest.mark.parametrize(
    "body",
    [
        "def f(hashlib):\n    return hashlib.sha256(x)",
        "hashlib.sha256 = callback\ny = hashlib.sha256(x)",
        "hashlib = callback\ny = hashlib.sha256(x)",
    ],
)
def test_shadowed_names_stay_pending(repo, body):
    src = "import hashlib\n" + body + "\n"
    (repo / "a.py").write_text(src)
    last = src.splitlines()[-1]
    h = {
        "path": "a.py",
        "module": "hashlib",
        "lib": "hashlib",
        "symbol": "sha256",
        "alg": "SHA-256",
        "engine_alg": "SHA-256",
        "line": 3,
        "col": last.index("hashlib.") + 1,
    }
    lineage.analyze(repo, [h])
    assert h["info"]["confidence"] != "高"


def test_schema_and_policy_export(repo, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(app.BASE).parent / "cryptogrep" / "tests"))
    import cyclonedx
    import sarif

    (repo / "sample.py").write_text(
        'import hashlib\nhashlib.md5(b"source-only-example")\n'
    )
    h = scan()[0]
    assert any(
        p["policy"] == "legacy" and p["status"] == "violation" for p in h["policies"]
    )
    with app.db() as c:
        bom = reports.read(c, 1, "cbom")
        log = reports.read(c, 1, "sarif")
    assert not cyclonedx.errors(bom)
    assert not sarif.errors(log)
    assert not sarif.github_errors(log)
    for report in [log, bom]:
        serialized = json.dumps(report)
        assert (
            repo.as_uri() not in serialized and "source-only-example" not in serialized
        )


def test_unverified_history_keeps_original_results(repo):
    (repo / "sample.py").write_text("import hashlib\nhashlib.sha256(data)\n")
    h = scan()[0]
    with app.db() as c:
        c.execute("UPDATE hits SET detail=NULL")
        c.execute("DELETE FROM reports")
    (repo / "sample.py").unlink()
    app.worker(1, extended=True, history=True)
    assert app.query("/api/run/1")[0]["status"] == "待复核"
    assert app.query("/api/run/1")[0]["alg"] == h["alg"]
    with app.db() as c, pytest.raises(ValueError):
        reports.read(c, 1, "cbom")


def test_go_method_parameter_across_packages(repo):
    (repo / "go.mod").write_text("module example.org/shop\n")
    (repo / "api").mkdir()
    (repo / "api" / "order.go").write_text("""package api
import "crypto/sha256"
type Handler struct{}
func (h *Handler) Submit() { h.sign() }
func (h *Handler) sign() { sha256.Sum256(data) }
""")
    (repo / "router.go").write_text("""package app
import a "example.org/shop/api"
func bind(r *Router, h *a.Handler){ r.POST("/orders",h.Submit) }
""")
    h = scan()[0]
    route = h["routes"][0]
    assert route["route"] == "POST /orders"
    assert [n["name"] for n in route["chain"]] == ["Handler.Submit", "Handler.sign"]


def test_go_does_not_invent_cross_package_routes(repo):
    (repo / "go.mod").write_text("module example.org/shop\n")
    (repo / "api").mkdir()
    (repo / "api" / "sign.go").write_text("""package api
import "crypto/sha256"
func Pay(){sha256.Sum256(data)}
""")
    (repo / "router.go").write_text("""package app
import "unrelated.org/api"
func bind(){http.HandleFunc("/pay",api.Pay)}
""")
    assert not scan()[0]["routes"]
