"""設定表（motto_studio/config.py）と、それを読む assist の試験"""
import os
import unittest

from tests.test_db_auth import fresh_dir  # MOTTO_AUTH_DIR を一時フォルダにしてから読み込む

from motto_studio import assist as A  # noqa: E402
from motto_studio import config as C  # noqa: E402


class Config(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        os.environ.pop("MOTTO_ASSIST_MODEL", None)

    def tearDown(self):
        os.environ.pop("MOTTO_ASSIST_MODEL", None)

    def test_priority_db_over_env_over_default(self):
        self.assertEqual(C.get("ai.assist.model"), "claude-sonnet-5-5")
        self.assertEqual(C.source("ai.assist.model"), "default")
        os.environ["MOTTO_ASSIST_MODEL"] = "env-model"
        self.assertEqual((C.get("ai.assist.model"), C.source("ai.assist.model")), ("env-model", "env"))
        C.put("ai.assist.model", "db-model", by="admin1")
        self.assertEqual((C.get("ai.assist.model"), C.source("ai.assist.model")), ("db-model", "db"))
        C.put("ai.assist.model", None)
        self.assertEqual(C.get("ai.assist.model"), "env-model")

    def test_choices_and_unknown_keys(self):
        with self.assertRaises(ValueError):
            C.put("ai.assist.effort", "turbo")
        with self.assertRaises(KeyError):
            C.get("no.such.key")
        C.put("ai.assist.effort", "high")
        self.assertEqual(C.get("ai.assist.effort"), "high")

    def test_assist_reads_live_values(self):
        C.put("ai.prompt.model", "claude-haiku-5-5")
        self.assertEqual(A.PROMPT_MODEL, "claude-haiku-5-5")      # 主線の名前で読んでも今の値
        C.put("ai.assist.model", "m1")
        self.assertEqual(A.MODEL_CHOICES[0]["key"], "m1")
        rows = {r["key"]: r for r in C.listing("ai")}
        self.assertEqual(rows["ai.prompt.model"]["source"], "db")
        self.assertIn("en", rows["ai.prompt.model"]["label"])


if __name__ == "__main__":
    unittest.main()
