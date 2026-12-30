"""Test API access and destructive workflows in a new disposable catalog."""

import json
import secrets
import threading

import httpx
import inventory
import jobs
import policy
import pytest
import server as app

URL = "https://github.com/example/repo"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setenv("CG_DATA", str(tmp_path))
    app.init()
    with app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler) as server:
        host = "127.0.0.1:" + str(server.server_port)
        monkeypatch.setattr(app, "HOST", host)
        base = "http://" + host
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=base + "/api/", headers={"Origin": base}, trust_env=False
            ) as client:
                yield client
        finally:
            server.shutdown()
            thread.join()


def initialize(client):
    user = {"name": "tester", "password": secrets.token_urlsafe(26)}
    assert not (app.ROOT / "setup-code.txt").exists()
    result = client.post("setup", json=user)
    assert result.status_code == 200
    assert (
        "HttpOnly" in result.headers["set-cookie"]
        and "SameSite=Strict" in result.headers["set-cookie"]
    )
    assert not (app.ROOT / "setup-code.txt").exists()
    return user


def test_session_and_permissions(local):
    for url in [
        "settings",
        "orgs",
        "rules",
        "runs",
        "run/1",
        "source/1",
        "diff/1/2",
        "audit/0",
    ]:
        assert local.get(url).status_code == 401
    assert local.post("guide", json={"op": "start"}).status_code == 401
    assert local.post("batch", json={"url": URL}).status_code == 401
    payload = {"name": "tester", "password": "12345678901234567890"}
    assert local.post("setup", json=payload).status_code == 400
    assert (
        local.post(
            "setup", json=payload, headers={"Origin": "https://example.org"}
        ).status_code
        == 403
    )
    owner = initialize(local)
    assert local.post("setup", json=payload).status_code == 403
    assert (
        local.post(
            "logout", headers={"Origin": "https://example.org"}, json={}
        ).status_code
        == 403
    )
    person = {"name": "reader", "password": secrets.token_urlsafe(25)}
    assert local.post(
        "reviewer",
        json={
            "name": person["name"],
            "new": person["password"],
            "password": owner["password"],
        },
    ).is_success
    assert local.post("logout", json={}).is_success
    assert local.get("orgs").status_code == 401
    assert local.post("login", json=person).is_success
    assert local.get("orgs").is_success
    assert local.get("settings").status_code == 403
    assert local.get("audit/0").status_code == 403
    assert "guide" not in local.get("session").json()
    for route in (
        "guide",
        "org",
        "move",
        "rule",
        "delete",
        "batch",
        "connect",
        "site",
        "unsite",
    ):
        assert local.post(route, json={}).status_code == 403
    new = secrets.token_urlsafe(24)
    assert local.post("password", json={**person, "new": new}).is_success
    assert local.get("runs").status_code == 401
    assert local.post("login", json=person).status_code == 403
    assert local.post("login", json={**person, "password": new}).is_success
    with app.db() as c:
        c.execute("UPDATE sessions SET expires=0")
        dump = "".join(c.iterdump())
        assert "argon2id" in dump
        for secret in [owner["password"], person["password"], new]:
            assert secret not in dump
    assert local.get("runs").status_code == 401


def test_login_throttle(local):
    user = initialize(local)
    for _ in range(5):
        assert (
            local.post("login", json={**user, "password": "wrong"}).status_code == 403
        )
    assert local.get("runs").status_code == 401
    assert local.post("login", json=user).status_code == 403
    with app.db() as c:
        assert (
            c.execute("SELECT count(*) FROM audit WHERE result='锁定'").fetchone()[0]
            == 1
        )


def test_org_summary_remove_and_delete(local):
    owner = initialize(local)
    gid = local.post("org", json={"name": "测试项目"}).json()["id"]
    batch = local.post(
        "batch",
        json={
            "items": [{"url": URL, "ref": ref} for ref in ["v1", "v2", "main"]],
            "minutes": 15,
            "org": gid,
        },
    )
    assert batch.is_success
    x = {"url": URL, "from": gid, "password": owner["password"], "confirm": "repo"}
    assert local.post("delete", json=x).status_code == 400
    with app.db() as c:
        c.execute(
            "UPDATE runs SET state=CASE WHEN id=3 THEN '下载失败' ELSE '完成' END"
        )
        c.execute(
            "INSERT INTO hits(run,alg,path,line) VALUES(1,'SHA-1','x.py',1),(2,'未知','y.py',2)"
        )
    (app.ROOT / "2").mkdir()
    (app.ROOT / "2" / "demo.txt").write_text("isolated")
    assert local.post(
        "edit",
        json={"id": 2, "rev": 0, "alg": "SM3", "status": "已修订", "note": "核对"},
    ).is_success
    data = local.get(f"org/{gid}").json()
    assert data["versions"] == [{"url": URL, "run": 2, "latest": 3}]
    assert [r["effective"] for r in data["rows"]] == ["SM3"]
    assert local.post("move", json={"url": URL, "from": gid, "to": 0}).is_success
    assert local.get(f"org/{gid}").json()["rows"] == []
    assert len(local.get("org/0").json()["rows"]) == 1
    assert local.post("delete", json=x).status_code == 400
    x["from"] = 0
    assert local.post("delete", json={**x, "password": "wrong"}).status_code == 403
    assert local.post("delete", json={**x, "confirm": "other"}).status_code == 400
    assert local.post("delete", json=x).json() == {"pending": 0}
    assert not (app.ROOT / "2").exists()
    with app.db() as c:
        for table in ["edits", "hits", "runs", "projects", "schedules", "trash"]:
            assert c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert (
            c.execute(
                "SELECT count(*) FROM audit WHERE action='删除本地项目'"
            ).fetchone()[0]
            == 1
        )
        assert jobs.submit(c, {"url": URL}, app.check)["id"] > 3


def test_scan_rule_versions(local, capsys):
    initialize(local)
    x = {
        "lang": "python",
        "lib": "hashlib",
        "module": "hashlib",
        "symbol": "new",
        "mode": "replace",
        "alg": "TEST-MODE",
        "version": 1,
    }
    assert (
        local.post("lookup", json={**x, "q": "new"}).json()["items"][0]["details"][
            "algorithm"
        ]["argument"]
        == 1
    )
    assert local.post("rule", json=x).is_success
    assert local.post("rule", json=x).status_code == 400
    assert local.post("batch", json={"url": URL}).is_success
    assert local.post("rule", json={**x, "mode": "exclude", "version": 2}).is_success
    assert local.post("batch", json={"url": URL, "ref": "v2"}).is_success
    for run in [1, 2]:
        root = app.ROOT / str(run)
        root.mkdir()
        (root / "probe.py").write_text('import hashlib\nhashlib.new("sha256",b"abc")\n')
        app.worker(run)
        _, _, rows = json.loads(capsys.readouterr().out)
        if run == 1:
            assert rows[0][6] == "TEST-MODE"
            assert rows[0][-1] == "SHA-256"
        else:
            assert not rows
    assert (
        local.post("rule", json={**x, "mode": "reset", "version": 3}).json()["changes"]
        == []
    )


def test_migration_defaults(local):
    with app.db() as c:
        c.execute("INSERT INTO runs(url,state) VALUES(?,'完成')", (URL,))
    app.init()
    app.init()
    with app.db() as c:
        assert inventory.summary(c, 0)["versions"][0]["url"] == URL
        for lang, v in policy.catalogs().items():
            for lib in v["libs"]:
                assert list(policy.entries(lang, lib))


def test_first_account_survives_restart_and_is_local(local, tmp_path, monkeypatch):
    assert local.get("session").json()["setup"]
    user = initialize(local)
    assert local.post("org", json={"name": "Local example"}).is_success
    assert local.post("logout", json={}).is_success
    app.init()
    assert not local.get("session").json()["setup"]
    assert local.post("setup", json={**user, "name": "another"}).status_code == 403
    assert local.post("login", json=user).is_success
    assert len(local.get("orgs").json()) == 2
    other = tmp_path / "second"
    other.mkdir()
    monkeypatch.setattr(app, "ROOT", other)
    app.init()
    assert local.get("session").json() == {"setup": True, "name": None, "role": None}
    assert local.post("login", json=user).status_code == 403
    with app.db() as c:
        assert c.execute("SELECT count(*) FROM orgs").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM users").fetchone()[0] == 0


def test_only_one_first_admin(local):
    from concurrent.futures import ThreadPoolExecutor

    def claim(i):
        return local.post(
            "setup", json={"name": f"admin{i}", "password": secrets.token_urlsafe(26)}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, [1, 2])) == [200, 403]
    with app.db() as c:
        assert (
            c.execute("SELECT count(*) FROM users WHERE role='admin'").fetchone()[0]
            == 1
        )


def test_private_gitlab_site(local):
    initialize(local)
    address = "http://192.168.12.7:8080"
    payload = {"address": address}
    assert local.post("site", json=payload).status_code == 400
    assert local.post("site", json={**payload, "allow_http": True}).json() == {
        "host": address
    }
    assert address in local.get("settings").json()["hosts"]
    app.init()
    assert address in local.get("settings").json()["sites"]
    assert (
        local.post(
            "connect", json={"host": address, "target": address, "token": "fixture"}
        ).status_code
        == 400
    )
    assert local.post("unsite", json={"host": address}).is_success
    assert address not in local.get("settings").json()["hosts"]
    assert local.post("batch", json={"url": address + "/team/pkg"}).status_code == 400
    events = local.get("audit/0").json()
    assert sum(r["target"] == address and r["result"] == "成功" for r in events) == 2


def test_connect_requires_displayed_site(local, monkeypatch):
    initialize(local)

    def unexpected_request(*args):
        pytest.fail("A mismatched target must never reach the provider")

    monkeypatch.setattr(app.connections, "request", unexpected_request)
    payload = {"host": "gitlab.com", "token": "test-only-placeholder"}
    for data in (payload, {**payload, "target": "http://lab.example.invalid"}):
        response = local.post("connect", json=data)
        assert (
            response.status_code == 400
            and "未向托管平台发送令牌" in response.json()["error"]
        )
    events = local.get("audit/0").json()
    assert (
        sum(
            r["target"] == "https://gitlab.com" and r["result"] == "失败"
            for r in events
        )
        == 2
    )
    assert payload["token"] not in json.dumps(events)


def test_guide_resumes_and_requires_completed_organization_run(local):
    owner = initialize(local)

    def guide(op, status=200, **data):
        response = local.post("guide", json={"op": op, "run": 1, **data})
        assert response.status_code == status, response.text
        return response.json()

    assert local.get("session").json()["guide"]["state"] == "active"
    guide("view", 400)
    with app.db() as c:
        c.execute("INSERT INTO runs(id,url,state) VALUES(1,?,'完成')", (URL,))
        c.execute("INSERT INTO projects VALUES(?,0)", (URL,))
    guide("view", 400)
    group = local.post("org", json={"name": "开发组"}).json()["id"]
    with app.db() as c:
        c.execute("UPDATE projects SET org=?", (group,))
        c.execute("UPDATE runs SET state='无支持的源文件'")
    guide("view", 400)
    with app.db() as c:
        c.execute("UPDATE runs SET state='完成'")
    guide("finish", 400)
    assert guide("view")["viewed"] == 1
    guide("finish", 400)
    guide("chapter", 400, chapter=8)
    guide("chapter", chapter=1)
    assert guide("pause")["state"] == "paused"
    assert local.post("logout", json={}).is_success
    assert local.post("login", json=owner).is_success
    assert guide("start") == {"viewed": 1, "chapter": 1, "state": "active"}
    for chapter in range(2, 9):
        guide("chapter", chapter=chapter)
    assert guide("finish")["state"] == "done"
    guide("chapter", 400, chapter=1)
    app.init()
    assert local.get("session").json()["guide"]["state"] == "done"
    assert guide("start") == {"viewed": None, "chapter": 0, "state": "active"}


def test_guide_existing_admin_is_opt_in(local):
    initialize(local)
    with app.db() as c:
        c.execute("DROP TABLE onboarding")
    app.init()
    assert local.get("session").json()["guide"]["state"] == "off"
    assert local.post("guide", json={"op": "start"}).json()["state"] == "active"
