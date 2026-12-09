"""OpenAI の Images API で素材の画像を作る（v2）：偽の OpenAI に送って、参照なし＝generations・参照あり＝edits、画像が保存されることを確かめる"""
import base64
import json
import pathlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.test_db_auth import fresh_dir

from motto_studio import config as C  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import images as IM  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import openai_image as OI  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class FakeOpenAI:
    def __init__(self):
        self.requests, self.status = [], 200
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                api.requests.append({"path": self.path, "ctype": self.headers.get("Content-Type", ""), "auth": self.headers.get("Authorization", ""), "raw": raw})
                body = {"created": 0, "data": [{"b64_json": base64.b64encode(PNG).decode()}]} if api.status == 200 else {"error": {"message": "Your request was rejected by the safety system (moderation).", "type": "invalid_request_error", "code": "moderation_blocked"}}
                data = json.dumps(body).encode()
                self.send_response(api.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class OpenAIImages(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self.api = FakeOpenAI()
        self.acc = L.save_account("openai", "img", key="sk-test-images-0001", base_url=self.api.base)
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self._mode = F.MODE
        F.MODE = "real"

    def tearDown(self):
        F.MODE = self._mode
        self.api.close()

    def test_routes_to_openai_compatible_images(self):
        pj = {"settings": {"studio": "short"}, "assets": {}}
        self.assertEqual(OI.engine_model(), "openai:gpt-image-2")    # アカウントがあれば既定で使う
        C.put("image.openai_model", "gpt-image-2.5-flare")
        C.put("image.openai_usd", 0.04)
        self.assertEqual((OI.engine_model(), IM.image_model_key(pj), IM.image_engine_key(pj)), ("openai:gpt-image-2.5-flare",) * 3)
        st = IM.gen_state(pj)
        self.assertEqual((st["ok"], st["engine_ja"]), (True, "gpt-image-2.5-flare"))
        files, usd = OI.generate_image(OI.engine_model(), "a calm office at night", [], self.tmp, aspect="9:16")
        r = self.api.requests[-1]
        body = json.loads(r["raw"])
        self.assertEqual((r["path"], body["model"], body["size"], r["auth"], usd), ("/v1/images/generations", "gpt-image-2.5-flare", "1024x1536", "Bearer sk-test-images-0001", 0.04))
        self.assertEqual(files[0].read_bytes(), PNG)
        ref = self.tmp / "ref.png"
        ref.write_bytes(PNG)
        files, _ = OI.generate_image(OI.engine_model(), "same person, new pose", [ref], self.tmp, aspect="16:9")   # 参照あり＝edits（multipart）
        r = self.api.requests[-1]
        self.assertEqual(r["path"], "/v1/images/edits")
        self.assertTrue(r["ctype"].startswith("multipart/form-data"))
        self.assertIn(b"1536x1024", r["raw"])
        self.assertTrue(files[0].exists())

    def test_moderation_is_reported_as_blocked(self):
        C.put("image.engine", "openai")
        self.api.status = 400
        with self.assertRaises(F.GenBlocked):
            OI.generate_image("openai:gpt-image-2", "x", [], self.tmp)

    def test_needs_an_account(self):
        C.put("image.engine", "openai")
        L.delete_account(self.acc["id"]) if hasattr(L, "delete_account") else L.save_account("openai", "img", enabled=False, aid=self.acc["id"])
        self.assertFalse(OI.image_ok())
        with self.assertRaises(F.GenFailed):
            OI.generate_image("openai:gpt-image-2", "x", [], self.tmp)


if __name__ == "__main__":
    unittest.main()
