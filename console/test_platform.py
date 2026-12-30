"""Test provider boundaries, scheduled dispatch, and source-only comparison."""

import json
from unittest.mock import Mock

import compare
import connections
import httpx
import jobs
import pytest
import server as app


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr(jobs, "TRANSIENT", {})
    app.init()


@pytest.mark.parametrize(
    "host,header,expected,path",
    [
        ("github.com", "Authorization", "Bearer example-credential", "/user/repos"),
        ("gitlab.com", "PRIVATE-TOKEN", "example-credential", "/api/v4/projects"),
        (
            "http://lab.example.invalid:8929",
            "PRIVATE-TOKEN",
            "example-credential",
            "/api/v4/projects",
        ),
        (
            "http://203.0.113.12",
            "PRIVATE-TOKEN",
            "example-credential",
            "/api/v4/projects",
        ),
        ("code.example.org", "PRIVATE-TOKEN", "example-credential", "/api/v4/projects"),
    ],
)
def test_pat_flow(host, header, expected, path, monkeypatch):
    monkeypatch.setenv("CG_GITLAB_HOST", "code.example.org")
    real_client = httpx.Client
    origin = connections.origin(host)

    def handle(req):
        assert str(req.url).startswith(
            ("https://api.github.com" if host == "github.com" else origin) + "/"
        )
        assert req.headers[header] == expected
        if req.url.path.endswith("/user"):
            return httpx.Response(200, json={"login": "example", "username": "example"})
        assert req.url.path == path and req.url.params["page"] == "2"
        return httpx.Response(
            200,
            json=[
                {
                    "full_name": "group/test",
                    "path_with_namespace": "group/sub/test",
                    "private": True,
                }
            ],
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **k: real_client(transport=httpx.MockTransport(handle), **k),
    )
    vault = Mock()
    monkeypatch.setattr(connections, "store", lambda: vault)
    with app.db() as c:
        if host.startswith("http://"):
            assert connections.register(
                c, {"address": host + "/", "allow_http": True}
            ) == {"host": host}
        payload = {"host": host, "token": "example-credential", "allow_http": True}
        a = connections.connect(c, payload)
        assert connections.connect(c, payload)["id"] == a["id"]
        vault.set_password.assert_called_with("CipherAtlas", a["id"], payload["token"])
        vault.get_password.return_value = payload["token"]
        repo = connections.repos(c, {"id": a["id"], "page": 2}, app.check)["items"][0]
        assert repo["url"].startswith(origin + "/group/")
        with pytest.raises(ValueError):
            connections.account(c, a["id"], "https://elsewhere.example/test/project")
        jobs.schedule(c, repo["url"], "", a["id"], 15, 100)
        assert "example-credential" not in "".join(c.iterdump())
        connections.forget(c, a["id"])
        vault.delete_password.assert_called_once()
        assert not c.execute("SELECT * FROM schedules").fetchall()


@pytest.mark.parametrize("status", [302, 401, 403, 429])
def test_rejected_connection(status, monkeypatch):
    real_client = httpx.Client

    def reject(request):
        assert request.url.host == "gitlab.com"
        return httpx.Response(
            status, headers={"Location": "https://elsewhere.example/"}
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **k: real_client(transport=httpx.MockTransport(reject), **k),
    )
    with app.db() as c, pytest.raises(ValueError) as error:
        connections.connect(c, {"host": "gitlab.com", "token": "test"})
    if status in (401, 403):
        assert f"https://gitlab.com 返回 {status}" in str(error.value)
    assert not app.query("/api/settings")["accounts"]


def test_batch_atomic_scope_and_duplicate():
    a = {"url": "https://github.com/demo/example"}
    b = {"url": "https://gitlab.com/team/sub/project"}
    with pytest.raises(ValueError), app.db() as c:
        jobs.submit(c, {"items": [a, b], "token": "demo"}, app.check)
    assert not app.query("/api/runs")
    with app.db() as c:
        result = jobs.submit(c, {"items": [a, b, a]}, app.check)
        assert len(result["ids"]) == 2
    with app.db() as c:
        assert len(jobs.submit(c, {"items": [a, b]}, app.check)["existing"]) == 2


def test_schedule_persists_and_skips_overlap():
    url = "https://gitlab.com/work/team/p"
    with app.db() as c:
        jobs.schedule(c, url, "main", "", 15, 100)
    app.init()
    with app.db() as c:
        assert jobs.tick(c, 999) is None
    with app.db() as c:
        job = jobs.tick(c, 1000)
        assert job["origin"] == "定时"
    with app.db() as c:
        assert jobs.tick(c, 1900) is None
    with app.db() as c:
        c.execute("UPDATE runs SET state='完成'")
    with app.db() as c:
        assert jobs.tick(c, 9999)["id"] != job["id"]
        assert c.execute("SELECT due FROM schedules").fetchone()[0] == 10899
        jobs.schedule(c, url, "main", "", 0, 9999)
    with app.db() as c:
        assert jobs.tick(c, 20000) is None


def test_one_time_token_never_persists():
    task = {"url": "https://gitlab.com/group/repo", "token": "demo-only-value"}
    with pytest.raises(ValueError), app.db() as c:
        jobs.submit(c, dict(task, minutes=60), app.check)
    with app.db() as c:
        jobs.submit(c, task, app.check)
        assert task["token"] not in "".join(c.iterdump())
    app.init()
    assert "临时令牌" in app.query("/api/runs")[0]["state"]


def test_diff_keeps_duplicates_and_ignores_edits():
    with app.db() as c:
        c.executemany(
            "INSERT INTO runs(id,url,state,sha) VALUES(?,?,?,?)",
            [
                (1, "u", "完成", "a"),
                (2, "u", "完成", "b"),
                (3, "v", "完成", "a"),
                (4, "u", "排队中", ""),
            ],
        )
        for run, line, alg in [
            (1, 1, "SM3"),
            (1, 2, "SM3"),
            (2, 90, "SM3"),
            (2, 91, "SHA-256"),
        ]:
            c.execute(
                "INSERT INTO hits(run,path,line,col,symbol,lib,alg,op) VALUES(?,'a.py',?,1,'new','hashlib',?,'hash')",
                (run, line, alg),
            )
        c.execute(
            "INSERT INTO edits(hit,alg,status,note) VALUES(1,'test','误报','note')"
        )
        result = compare.compare(c, 1, 2)
        assert result["same"] == 1 and result["removed"][0]["alg"] == "SM3"
        assert len(result["removed"]) == 1 and result["added"][0]["alg"] == "SHA-256"
        assert "误报" not in json.dumps(result, ensure_ascii=False)
        for other in [1, 3, 4, 42]:
            with pytest.raises(ValueError):
                compare.compare(c, 1, other)


def test_http_requires_matching_origin(monkeypatch):
    http = "http://10.0.1.21:8080"
    https = "https://10.0.1.21:8080"
    with app.db() as c:
        for address in [http, https]:
            connections.register(c, {"address": address, "allow_http": True})
        c.execute("INSERT INTO accounts VALUES('private','10.0.1.21:8080','dev','pat')")
    assert app.check(http + "/a/b/project.git", "") == http + "/a/b/project"
    for u in (
        http.replace("8080", "8000"),
        http.replace("10.", "user@10."),
        "http://github.com",
        "http://gitlab.com",
    ):
        with pytest.raises(ValueError):
            app.check(u + "/a/b", "")
    with app.db() as c, pytest.raises(ValueError):
        jobs.submit(c, {"url": http + "/a/b", "account": "private"}, app.check)
    with app.db() as c, pytest.raises(ValueError):
        jobs.submit(c, {"url": http + "/a/b", "token": "fixture"}, app.check)
    with app.db() as c, pytest.raises(ValueError):
        jobs.submit(
            c,
            {
                "items": [{"url": site + "/a/b"} for site in (http, https)],
                "token": "fixture",
                "allow_http": True,
            },
            app.check,
        )
    assert not app.query("/api/runs")
    monkeypatch.setenv("CG_GITLAB_HOST", "http://10.0.0.9:80")
    assert (
        app.check("http://10.0.0.9:80/group/project", "")
        == "http://10.0.0.9/group/project"
    )


@pytest.mark.parametrize(
    "origin",
    [
        "http://169.254.169.254",
        "http://host:0",
        "http://gitlab.com:8080",
        "http://name:pass@10.0.0.8",
        "http://10.0.0.8/path",
        "http://10.0.0.8?x=y",
        "http://10.0.0.8#test",
    ],
)
def test_http_reject_invalid_sites(origin):
    with app.db() as c, pytest.raises(ValueError):
        connections.register(c, {"address": origin, "allow_http": True})
