"""供給元とモデルの登録簿：動画の送り先とキー（DB → 環境変数 → 既定の順）・選べる動画モデル・プラグインの供給元"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import backends as BK  # noqa: E402
from motto_studio import db as DB  # noqa: E402
from motto_studio import infra as INF  # noqa: E402
from motto_studio import openai_video as OV  # noqa: E402


class Values(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._env = {k: os.environ.pop(k, None) for k in ("MOTTO_VIDEO_BASE_URL", "MOTTO_VIDEO_API_KEY", "MOTTO_BACKENDS")}

    def tearDown(self):
        for k, v in self._env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        BK.reset()
        INF.apply_runtime()

    def test_precedence_db_over_env(self):
        os.environ["MOTTO_VIDEO_BASE_URL"] = "https://env.example/v1"
        self.assertEqual((INF.get("MOTTO_VIDEO_BASE_URL"), INF.source("MOTTO_VIDEO_BASE_URL")), ("https://env.example/v1", "env"))
        INF.put("MOTTO_VIDEO_BASE_URL", "https://db.example/v1")
        self.assertEqual((INF.get("MOTTO_VIDEO_BASE_URL"), INF.source("MOTTO_VIDEO_BASE_URL")), ("https://db.example/v1", "db"))
        INF.put("MOTTO_VIDEO_BASE_URL", "")                            # 空で保存すると環境変数を打ち消す
        self.assertEqual(INF.get("MOTTO_VIDEO_BASE_URL"), "")
        INF.put("MOTTO_VIDEO_BASE_URL", None)
        self.assertEqual(INF.get("MOTTO_VIDEO_BASE_URL"), "https://env.example/v1")
        with self.assertRaises(ValueError):
            INF.put("MOTTO_VIDEO_BASE_URL", "ftp://x")
        with self.assertRaises(KeyError):
            INF.put("NOPE", "x")

    def test_secrets_are_sealed_and_backends_read_them(self):
        INF.put("MOTTO_VIDEO_BASE_URL", "https://videos.example/v1")
        INF.put("MOTTO_VIDEO_API_KEY", "video-secret-9876")
        raw = DB.q1("SELECT value FROM settings WHERE scope='infra' AND key='MOTTO_VIDEO_API_KEY'")["value"]
        self.assertNotIn("video-secret", raw)
        self.assertTrue(json.loads(raw)["sealed"])
        self.assertEqual(OV.target(), ("https://videos.example/v1", "video-secret-9876"))   # 組み込みのバックエンドが読む
        row = next(v for v in INF.listing()["values"] if v["key"] == "MOTTO_VIDEO_API_KEY")
        self.assertEqual((row["value"], row["source"]), ("…9876", "db"))
        self.assertNotIn("video-secret", json.dumps(INF.listing()))

    def test_video_models(self):
        from motto_studio import models as M
        self.assertEqual(INF.enabled_video_models(), ("seedance20fast", "kling30", "wan27"))
        with self.assertRaises(ValueError):
            INF.set_video_models(["nope"])
        with self.assertRaises(ValueError):
            INF.set_video_models([])
        INF.set_video_models(["kling30", "seedance20fast"])
        INF.apply_runtime()
        self.assertEqual(M.ENABLED_VIDEO_MODELS, ("kling30", "seedance20fast"))
        self.assertEqual(M.enabled_video_model_key("veo31"), "kling30")   # 選べないモデルは先頭（既定）に寄せる

    def test_plugin_backend_is_a_provider(self):
        d = Path(tempfile.mkdtemp())
        (d / "mine.py").write_text("PREFIX = 'mine:'\nRID_PREFIX = 'mine-'\ndef submit(e, a):\n    return 'mine-1'\ndef poll(e, r):\n    return None\n")
        with mock.patch.dict(os.environ, {"MOTTO_BACKENDS": str(d / "mine.py")}):
            BK.reset()
            self.assertIn("plugin:mine:", INF.all_providers())


if __name__ == "__main__":
    unittest.main()
