"""採集の条件の保存（motto_studio/collect.py の save_daily）"""
import unittest

from tests.test_db_auth import fresh_dir  # MOTTO_AUTH_DIR を一時フォルダにしてから読み込む

from motto_studio import collect as COL  # noqa: E402


class CollectOpts(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_save_keeps_conditions_and_does_not_start(self):
        COL.save_daily(0, "u1", {"n": "8", "origin": "all", "kana": "any", "min_chars": "5000", "max_chars": "40000"})
        st = COL.daily_settings()
        self.assertEqual(st["opts"], {"n": "8", "origin": "all", "kana": "any", "min_chars": "5000", "max_chars": "40000"})
        self.assertEqual(st["per_day"], 0)
        self.assertFalse(COL.status().get("running"))                     # 保存だけ：採集は始まらない

    def test_daily_dialog_keeps_n(self):
        COL.save_daily(0, "u1", {"n": "8", "origin": "all"})
        COL.save_daily(3, "u1", {"origin": "jp", "kana": "new", "min_chars": "3000", "max_chars": "60000"})   # 毎日の欄には「入れる本数」が無い
        st = COL.daily_settings()
        self.assertEqual((st["per_day"], st["opts"]["n"], st["opts"]["origin"]), (3, "8", "jp"))

    def test_long_range_counts_only_matching_works(self):
        """3 万〜10 万字は候補の 1 割ほど：条件の外の作品は AI に見せた数に数えず、字数をおぼえて次は取らない"""
        from unittest import mock
        pool = [{"id": str(i), "title": f"t{i}", "author": "a", "url": f"u{i}", "card": ""} for i in range(200)]
        size = lambda url: 50000 if int(url[1:]) % 10 == 0 else 10000          # noqa: E731  10 本に 1 本だけ長い
        got = []
        ok = {"fit": 7, "pass": True, "genres": [], "note": "", "reason": "", "intro_ja": "", "intro_zh": "", "checks": [], "recommend": True, "verdict_ja": "", "verdict_zh": "", "reason_zh": ""}
        with mock.patch.object(COL, "load_index", return_value=[]), mock.patch.object(COL, "candidates", return_value=pool), \
                mock.patch.object(COL, "fetch_text", side_effect=lambda url: (got.append(url), "x" * size(url))[1]), mock.patch.object(COL, "triage", return_value=ok):
            r = COL.collect("u1", n=3, min_chars=30000, max_chars=100000, seed=1, report=lambda m: None)
            self.assertEqual(len(r["added"]), 3)
            first = len(got)
            got.clear()
            COL.collect("u1", n=3, min_chars=30000, max_chars=100000, seed=1, report=lambda m: None)
            self.assertLessEqual(len(got), 200 - first)                   # 前に字数を見た作品は取り直さない


if __name__ == "__main__":
    unittest.main()
