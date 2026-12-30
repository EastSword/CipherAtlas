"""Exercise real HTTP and HTTPS Git clone on loopback. No real provider or real credential."""

import base64
import json
import os
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

import connections
import jobs
import pytest
import server as app


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_private_download(tmp_path, monkeypatch, scheme):
    openssl = "/opt/homebrew/opt/openssl@3/bin/openssl"
    if not Path(openssl).exists():
        openssl = shutil.which("openssl")
    if scheme == "https" and not openssl:
        pytest.skip("HTTPS fixture needs OpenSSL")

    def run(*args):
        return subprocess.run(args, cwd=tmp_path, capture_output=True, check=True)

    cert = str(tmp_path / "cert.pem")
    key = str(tmp_path / "server.key")
    if scheme == "https":
        run(
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            key,
            "-out",
            cert,
        )
    run("git", "init", "-q", "checkout")
    (tmp_path / "checkout" / "inventory.py").write_text(
        "import hashlib\nhashlib.sha256(b'sample')\n"
    )
    run("git", "-C", "checkout", "add", "inventory.py")
    run(
        "git",
        "-C",
        "checkout",
        "-c",
        "user.name=Demo",
        "-c",
        "user.email=demo@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-m",
        "fixture",
    )
    run("git", "clone", "--bare", "checkout", "group/sample.git")
    credential = "fixture-only"
    expected = "Basic " + base64.b64encode(("oauth2:" + credential).encode()).decode()

    class Host(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path.startswith("/api/"):
                if self.headers.get("PRIVATE-TOKEN") != credential:
                    self.send_error(403)
                    return
                value = (
                    {"username": "demo"}
                    if u.path.endswith("/user")
                    else [
                        {"path_with_namespace": "group/sample", "visibility": "private"}
                    ]
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())
                return
            if self.headers.get("Authorization") != expected:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="test"')
                self.end_headers()
                return
            size = int(self.headers.get("Content-Length", 0))
            data = self.rfile.read(size)
            env = {
                **os.environ,
                "GIT_PROJECT_ROOT": str(tmp_path),
                "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": u.path,
                "QUERY_STRING": u.query,
                "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(size),
            }
            out = subprocess.run(
                ["git", "http-backend"],
                env=env,
                input=data,
                capture_output=True,
                check=True,
            ).stdout
            header, body = out.split(b"\r\n\r\n", 1)
            self.send_response(200)
            for line in header.decode().splitlines():
                name, value = line.split(":", 1)
                self.send_header(name, value.strip())
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Host) as server:
        if scheme == "https":
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = "127.0.0.1:" + str(server.server_port)
        vault = Mock()
        vault.get_password.return_value = credential
        monkeypatch.setattr(connections, "store", lambda: vault)
        if scheme == "https":
            monkeypatch.setenv("CG_GITLAB_HOST", host)
            monkeypatch.setenv("GIT_SSL_CAINFO", cert)
            monkeypatch.setenv("SSL_CERT_FILE", cert)
            monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        else:
            host = "http://localhost:" + str(server.server_port)
            monkeypatch.delenv("CG_GITLAB_HOST", raising=False)
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("CG_DATA", str(tmp_path))
        monkeypatch.setattr(app, "ROOT", tmp_path)
        try:
            app.init()
            if scheme == "http":
                with app.db() as c:
                    connections.register(c, {"address": host, "allow_http": True})
                app.init()
            with app.db() as c:
                account = connections.connect(
                    c,
                    {"host": host, "token": credential, "allow_http": scheme == "http"},
                )
                repos = connections.repos(c, account, app.check)["items"]
            with app.db() as c:
                assert repos[0]["url"] == connections.origin(host) + "/group/sample"
                jobs.submit(
                    c,
                    {"account": account["id"], "items": repos, "minutes": 15},
                    app.check,
                )
            with app.db() as c:
                r = jobs.tick(c, 100)
            jobs.execute(r, app.db, app.check, app.scan)
            assert app.query("/api/runs")[0]["state"] == "完成"
            assert app.query("/api/run/1")[0]["alg"] == "SHA-256"
            assert credential not in (tmp_path / "1/.git/config").read_text()
            assert credential.encode() not in (tmp_path / "catalog.sqlite").read_bytes()
            if scheme == "http":
                with app.db() as c:
                    scheduled = jobs.tick(
                        c, c.execute("SELECT due FROM schedules").fetchone()[0]
                    )
                assert scheduled["origin"] == "定时"
                jobs.execute(scheduled, app.db, app.check, app.scan)
                assert app.query("/api/run/2")[0]["alg"] == "SHA-256"
        finally:
            server.shutdown()
            thread.join()
