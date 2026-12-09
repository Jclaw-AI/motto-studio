"""発行先（publishers.py）と進み具合の Webhook（webhook.py）：話の選び方・組み込みの local／webhook・外の発行先・署名"""
import hashlib
import hmac
import http.server
import json
import os
import pathlib
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import project as P  # noqa: E402
from motto_studio import publishers as PUB  # noqa: E402
from motto_studio import webhook as WH  # noqa: E402


class _Sink:
    """受け手の代わり：POST の本文とヘッダーを残す"""

    def __init__(self, code=200):
        sink = self
        self.got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sink.got.append((dict(self.headers), body))
                self.send_response(code)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/hook"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Publishers(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        pj = P.new_project("pub", "夜勤の写真", "c")
        pj["synopsis_ja"] = "あらすじ"
        pj["owner"] = "a"
        pj["episodes"] = [{"id": "ep1", "n": 1, "title_ja": "一"}, {"id": "ep2", "n": 2, "title_ja": "二"}, {"id": "ep3", "n": 3, "title_ja": "三"}]
        pj["short_rounds"] = [{"n": 1, "ep": "ep1", "file": "exports/r1.mp4"}, {"n": 2, "ep": "ep2", "file": "exports/r2.mp4"},
                              {"n": 3, "ep": "ep1", "file": "exports/r3.mp4"}, {"n": 4, "ep": "ep3", "file": "exports/gone.mp4"}]
        P.save(pj)
        ex = P.PROJECTS_DIR / "pub" / "exports"
        ex.mkdir(parents=True, exist_ok=True)
        for f in ("r1.mp4", "r2.mp4", "r3.mp4"):
            (ex / f).write_bytes(f.encode())
        PUB.JOBS.clear()
        PUB.reset()

    def tearDown(self):
        P.PROJECTS_DIR = self._old
        PUB.reset()

    def test_publishable_latest_round_and_saved_record(self):
        pj = P.load("pub")
        self.assertEqual(PUB.publishable(pj), [(1, 3), (2, 2)])                 # 話ごとに残っているいちばん新しい回。動画の無い話は入れない
        P.update_fresh("pub", lambda p2: p2.__setitem__("publish", {"eps": {"1": {"n": 3}, "2": {"n": 1}}}))
        self.assertEqual(PUB.publishable(P.load("pub")), [(2, 2)])             # 新しい回ができた話はもう一度出す

    def test_local_exports_and_records(self):
        self.assertEqual(PUB.DEFAULT, "local")
        st = PUB.start("pub", None, {"name": "a"}, wait=True)
        self.assertEqual(PUB.status("pub")["status"], "done", PUB.status("pub"))
        self.assertEqual((st["target"], st["total"]), ("local", 2))
        out = P.PROJECTS_DIR / "pub" / "publish"
        self.assertEqual((out / "ep001.mp4").read_bytes(), b"r3.mp4")
        self.assertEqual((out / "ep002.mp4").read_bytes(), b"r2.mp4")
        idx = json.loads((out / "index.json").read_text(encoding="utf-8"))
        self.assertEqual((idx["title"], [e["n"] for e in idx["episodes"]]), ("夜勤の写真", [1, 2]))
        rec = P.load("pub")["publish"]
        self.assertEqual((rec["target"], rec["eps"]["1"]["n"], rec["eps"]["2"]["n"]), ("local", 3, 2))
        with self.assertRaises(PUB.PublishError):
            PUB.start("pub", "local")                                           # 新しく出す話が無い

    def test_only_selected_episodes(self):
        PUB.start("pub", "local", only={2}, wait=True)
        self.assertEqual(sorted(P.load("pub")["publish"]["eps"]), ["2"])
        self.assertEqual(PUB.publishable(P.load("pub")), [(1, 3)])

    def test_unknown_target(self):
        with self.assertRaises(PUB.PublishError):
            PUB.start("pub", "nope")
        self.assertIsNone(PUB.get("nope"))

    def test_webhook_target_signs_and_records(self):
        sink = _Sink()
        try:
            env = {"MOTTO_PUBLISH_WEBHOOK": sink.url, "MOTTO_PUBLISH_WEBHOOK_SECRET": "s3"}
            with mock.patch.dict(os.environ, env):
                self.assertTrue(PUB.configured("webhook", P.load("pub")))
                PUB.start("pub", "webhook", wait=True)
            self.assertEqual(PUB.status("pub")["status"], "done", PUB.status("pub"))
            headers, body = sink.got[0]
            want = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
            self.assertEqual(headers.get("X-Motto-Signature"), want)
            d = json.loads(body)
            self.assertEqual((d["event"], d["title"], d["synopsis"], [e["n"] for e in d["episodes"]]), ("publish", "夜勤の写真", "あらすじ", [1, 2]))
            self.assertTrue(d["episodes"][0]["file"].endswith("exports/r3.mp4"))
            self.assertEqual(P.load("pub")["publish"]["target"], "webhook")
        finally:
            sink.close()

    def test_webhook_target_needs_url_and_reports_failure(self):
        with mock.patch.dict(os.environ, {"MOTTO_PUBLISH_WEBHOOK": ""}):
            self.assertFalse(PUB.configured("webhook", P.load("pub")))
            with self.assertRaises(PUB.PublishError):
                PUB.start("pub", "webhook")
        sink = _Sink(code=500)
        try:
            with mock.patch.dict(os.environ, {"MOTTO_PUBLISH_WEBHOOK": sink.url}):
                PUB.start("pub", "webhook", wait=True)
            st = PUB.status("pub")
            self.assertEqual(st["status"], "failed")
            self.assertIn("Webhook", st["error"])
            self.assertNotIn("publish", P.load("pub"))                          # 出せなかった話は記録しない
        finally:
            sink.close()

    def test_plugin_from_env_with_async_status(self):
        d = pathlib.Path(tempfile.mkdtemp())
        f = d / "my_pub.py"
        f.write_text(textwrap.dedent('''
            ID = "mine"
            label_ja = "自前"
            GOT = []
            def configured(project):
                return True
            def publish(project, episodes, report):
                GOT.append([e["n"] for e in episodes])
                return {"status": "running"}
            def status(slug):
                return {"status": "done"}
        '''), encoding="utf-8")
        with mock.patch.dict(os.environ, {"MOTTO_PUBLISHERS": str(f) + ",no_such_module_xyz"}):
            PUB.reset()
            self.assertEqual(PUB.ids(), ["local", "webhook", "mine"])          # 読めない名前は飛ばす
            self.assertEqual([x["id"] for x in PUB.listing()], ["local", "webhook", "mine"])
            with mock.patch.object(PUB, "ASYNC_POLL_SEC", 0.01):
                PUB.start("pub", "mine", wait=True)
        self.assertEqual(PUB.status("pub")["status"], "done", PUB.status("pub"))
        self.assertEqual(PUB.get("mine").GOT, [[1, 2]])
        self.assertEqual(P.load("pub")["publish"]["eps"]["1"]["target"], "mine")

    def test_register_replaces_same_id(self):
        class Fake:
            ID = "local"
            label_ja = "差し替え"
            configured = staticmethod(lambda pj: True)
            publish = staticmethod(lambda pj, eps, report: {})
        PUB.register(Fake)
        self.assertEqual(PUB.label("local"), "差し替え")
        self.assertEqual(PUB.ids().count("local"), 1)

    def test_summary(self):
        sm = PUB.summary(P.load("pub"))
        self.assertEqual((sm["published_episodes"], sm["unpublished_ready"]), ([], 2))


class ProgressWebhook(unittest.TestCase):
    def test_no_url_means_no_send(self):
        with mock.patch("motto_studio.infra.get", lambda name: ""), mock.patch("urllib.request.urlopen") as op:
            self.assertFalse(WH.push("started", {"slug": "x"}))
        op.assert_not_called()

    def test_signed_post_and_failure_is_swallowed(self):
        sink = _Sink()
        try:
            vals = {"MOTTO_PROGRESS_WEBHOOK": sink.url, "MOTTO_PROGRESS_WEBHOOK_SECRET": "k"}
            with mock.patch("motto_studio.infra.get", lambda name: vals.get(name, "")):
                self.assertTrue(WH.push("published", {"slug": "x", "title": "夜勤"}))
            headers, body = sink.got[0]
            self.assertEqual(headers.get("X-Motto-Signature"), "sha256=" + hmac.new(b"k", body, hashlib.sha256).hexdigest())
            d = json.loads(body)
            self.assertEqual((d["event"], d["slug"], d["title"]), ("published", "x", "夜勤"))
        finally:
            sink.close()
        with mock.patch("motto_studio.infra.get", lambda name: "http://127.0.0.1:9/none"):
            self.assertFalse(WH.push("stuck", {}))                              # 送れなくても例外を投げない
        self.assertIsNone(WH.sign("", b"x"))


if __name__ == "__main__":
    unittest.main()
