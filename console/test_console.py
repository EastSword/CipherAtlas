import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server as app


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        root = patch.object(app, "ROOT", Path(self.work.name))
        root.start()
        self.addCleanup(root.stop)
        app.init()

    def test_hosts(self):
        self.assertEqual(
            app.check("https://gitlab.com/a/b/c.git", "release/1"),
            "https://gitlab.com/a/b/c",
        )
        for u in [
            "file:///tmp/test",
            "https://localhost/a/b",
            "https://token@github.com/a/b",
            "https://github.com/a/b?token=1",
            "https://github.com/a/../b",
            "https://gitlab.com/a/../b",
            "http://github.com/a/b",
        ]:
            with self.assertRaises(ValueError):
                app.check(u, "")

    def test_auth(self):
        real = subprocess.check_output
        for host, login in [("github.com", "x-access-token"), ("gitlab.com", "oauth2")]:
            with patch.object(app.subprocess, "run") as run:
                run.return_value.stdout = ""
                app.clone(
                    f"https://{host}/example/demo",
                    "v1",
                    "nonsecret-test-string",
                    app.ROOT / "clone",
                )
                cmd = run.call_args.args[0]
                self.assertNotIn("nonsecret-test-string", " ".join(cmd))
                env = run.call_args.kwargs["env"]
                self.assertEqual(cmd[-2], f"https://{host}/example/demo.git")
            for kind, expected in [
                ("Username", login),
                ("Password", "nonsecret-test-string"),
            ]:
                self.assertEqual(
                    real([env["GIT_ASKPASS"], kind], env=env, text=True).strip(),
                    expected,
                )

    def test_edit_and_revert(self):
        with app.db() as c:
            c.execute("INSERT INTO runs(id,url,state) VALUES(1,'u','完成')")
            c.execute("INSERT INTO hits(id,run,alg) VALUES(1,1,'未知')")
        data = {"id": 1, "rev": 0, "alg": "SM3", "status": "已修订", "note": "测试说明"}
        app.revise(data)
        with self.assertRaises(ValueError):
            app.revise(data)
        row = app.query("/api/run/1")[0]
        self.assertEqual((row["alg"], row["effective"]), ("未知", "SM3"))
        self.assertEqual(app.query("/api/runs")[0]["kinds"], 1)
        app.revise(dict(data, rev=row["rev"], alg="未知", status="待复核"))
        self.assertEqual(len(app.query("/api/history/1")), 2)
        self.assertEqual(app.query("/api/runs")[0]["kinds"], 0)


if __name__ == "__main__":
    unittest.main()
