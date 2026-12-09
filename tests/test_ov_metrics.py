"""総覧の指標（motto_studio/ov_metrics.py）"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from motto_studio import ov_metrics as OM
from motto_studio import project as P


class Metrics(unittest.TestCase):
    def setUp(self):
        self.old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        (P.PROJECTS_DIR / "s1").mkdir()
        (P.PROJECTS_DIR / "s1" / "project.json").write_text(json.dumps({"title_ja": "骸骨館"}), encoding="utf-8")
        self.now = time.time()

    def tearDown(self):
        P.PROJECTS_DIR = self.old

    def test_reason_key(self):
        self.assertEqual(OM.reason_key("残高が足りません（HTTP 402）"), "残高が足りません")
        self.assertEqual(OM.reason_key("shot016-4b5e — typed server error"), "typed server error")
        self.assertEqual(OM.reason_key(""), "不明")

    def test_compute(self):
        today = time.strftime("%Y-%m-%d", time.localtime(self.now))
        rows = [(today + "T10:05:00", "openai"), (today + "T10:30:00", "openai"), ("2000-01-01T00:00:00", "openai")]
        failed = [{"at": today + "T11:00:00", "slug": "s1", "machine": "openai", "error": "動画の依頼：内容の審査で断られました（x）"},
                  {"at": today + "T12:00:00", "slug": "s1", "machine": "openai", "error": "shot016-4b5e — typed server error"},
                  {"at": "2000-01-01T00:00:00", "slug": "s1", "error": "古い失敗"}]
        r = OM.compute(now=self.now, video_rows=rows, failed_rows=failed)
        self.assertEqual(len(r["days"]), 7)
        self.assertEqual((r["days"][-1]["ok"], r["days"][-1]["ng"]), (2, 2))
        self.assertEqual(r["heat"][-1]["n"][10], 2)
        self.assertEqual(r["today"], {"ok": 2, "ng": 2})
        self.assertEqual(r["by_where"], {"openai": 2})
        ks = {x["text"]: x for x in r["reasons"]}
        self.assertNotIn("古い失敗", ks)                                            # 7 日より前は数えない
        self.assertEqual(ks["typed server error"]["slugs"], [{"slug": "s1", "title": "骸骨館", "n": 1}])


if __name__ == "__main__":
    unittest.main()
