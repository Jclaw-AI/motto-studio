"""組み込みの動画バックエンド（OpenAI Videos API の形）と、バックエンドの登録表。手元の偽のサーバーに送って確かめる"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import backends as BK
from motto_studio import generation as F
from motto_studio import openai_video as OV


class FakeVideos(BaseHTTPRequestHandler):
    jobs = {}
    seen = []

    def log_message(self, *a):
        pass

    def _json(self, code, d):
        body = json.dumps(d).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        FakeVideos.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if b"forbidden words" in body:
            return self._json(400, {"error": {"message": "Request blocked by safety system"}})
        vid = f"video_{len(FakeVideos.jobs) + 1}"
        FakeVideos.jobs[vid] = 0
        self._json(200, {"id": vid, "status": "queued"})

    def do_GET(self):
        parts = self.path.strip("/").split("/")                      # v1/videos/<id>[/content]
        if parts[-1] == "models":
            return self._json(200, {"data": []})
        if parts[-1] == "content":
            data = b"MP4DATA"
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        vid = parts[-1]
        FakeVideos.jobs[vid] += 1
        st = "completed" if FakeVideos.jobs[vid] >= 2 else "in_progress"
        self._json(200, {"id": vid, "status": st, "progress": 50 if st != "completed" else 100})


class OpenAIVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), FakeVideos)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        fresh_dir()
        FakeVideos.jobs.clear()
        FakeVideos.seen.clear()
        self.env = mock.patch.dict(os.environ, {"MOTTO_VIDEO_BASE_URL": self.base, "MOTTO_VIDEO_API_KEY": "sk-video-test"})
        self.env.start()
        self.addCleanup(self.env.stop)
        d = Path(tempfile.mkdtemp())
        self.ref1, self.ref2 = d / "board.png", d / "face.png"
        self.ref1.write_bytes(b"\x89PNG1")
        self.ref2.write_bytes(b"\x89PNG2")

    def test_target_comes_from_env(self):
        self.assertEqual(OV.target(), (self.base, "sk-video-test"))
        self.assertTrue(OV.configured())
        self.assertTrue(OV.test()["ok"])

    def test_submit_poll_download(self):
        rid = OV.submit("openai:seedance-2.0-fast", {"prompt": "A girl walks.", "duration": 5, "aspect_ratio": "9:16",
                                                    "resolution": "720p", "reference_images": [str(self.ref1), str(self.ref2)]})
        self.assertTrue(rid.startswith(OV.RID_PREFIX))
        sent = FakeVideos.seen[0]
        self.assertEqual(sent["path"], "/v1/videos")
        self.assertEqual(sent["auth"], "Bearer sk-video-test")
        self.assertIn(b'name="model"\r\n\r\nseedance-2.0-fast', sent["body"])
        self.assertIn(b'name="size"\r\n\r\n720x1280', sent["body"])
        self.assertIn(b'name="seconds"\r\n\r\n5', sent["body"])
        self.assertEqual(sent["body"].count(b'name="input_reference"'), 1)   # 既定は絵コンテの 1 枚だけ
        self.assertIsNone(OV.poll("openai:seedance-2.0-fast", rid))          # まだ作っている
        res = OV.poll("openai:seedance-2.0-fast", rid)
        url = res["video"]["url"]
        self.assertTrue(url.startswith(OV.URL_SCHEME))
        dest = Path(tempfile.mkdtemp()) / "out.mp4"
        OV.download(url, dest)
        self.assertEqual(dest.read_bytes(), b"MP4DATA")

    def test_extra_refs_setting_sends_all(self):
        with mock.patch.object(OV, "_cfg", lambda k: True if k == "video.extra_refs" else None):
            OV.submit("openai:kling-3.0", {"prompt": "x", "reference_images": [str(self.ref1), str(self.ref2)]})
        self.assertEqual(FakeVideos.seen[0]["body"].count(b'name="input_reference"'), 2)

    def test_safety_refusal_is_blocked(self):
        with self.assertRaises(F.GenBlocked):
            OV.submit("openai:wan2.7", {"prompt": "forbidden words"})

    def test_registry_dispatches_by_prefix(self):
        BK.reset()
        self.assertIs(BK.for_endpoint("openai:kling-3.0"), OV)
        self.assertIs(BK.for_request("oaiv-video_9"), OV)
        self.assertIs(BK.for_url(OV.URL_SCHEME + "video_9"), OV)
        self.assertIsNone(BK.for_endpoint("nobody:model"))


class Plugin(unittest.TestCase):
    def test_env_plugin_is_loaded(self):
        d = Path(tempfile.mkdtemp())
        (d / "mine.py").write_text("PREFIX = 'mine:'\nRID_PREFIX = 'mine-'\n"
                                   "def submit(endpoint, args):\n    return 'mine-1'\n"
                                   "def poll(endpoint, rid):\n    return {'video': {'url': 'https://example.test/v.mp4'}}\n")
        (d / "broken.py").write_text("PREFIX = 'broken:'\n")               # submit・poll が無いものは使わない
        with mock.patch.dict(os.environ, {"MOTTO_BACKENDS": f"{d / 'mine.py'},{d / 'broken.py'}"}):
            BK.reset()
            try:
                self.assertEqual(BK.prefixes(), ("openai:", "mine:"))
                self.assertEqual(BK.for_endpoint("mine:x").submit("mine:x", {}), "mine-1")
            finally:
                BK.reset()


if __name__ == "__main__":
    unittest.main()
