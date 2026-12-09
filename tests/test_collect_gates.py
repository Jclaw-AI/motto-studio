"""採集（青空文庫）・改編の快評・組み直した形の硬い点検・章で切る部"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("MOTTO_ASSIST_MODE", "mock")


def _pj(target=60):
    return {"slug": "t", "settings": {"target_seconds": target, "studio": "short"},
            "assets": {"characters": [{"id": "c1", "name_ja": "芳江"}, {"id": "c2", "name_ja": "健司"}],
                       "locations": [{"id": "l1", "name_ja": "台所"}], "props": []},
            "episodes": [{"id": "e1", "n": 1}], "cuts": []}


GOOD = "\n".join(["## 台所｜INT NIGHT｜疑いが芽生える", "登場：芳江・健司",
                  "芳江「あなた、この鍵はどこの？」", "芳江がテーブルに鍵を置く。健司の手が止まる。",
                  "健司「拾ったんだ。駅で」", "芳江「嘘。駅のロッカーの鍵でしょう」"])


class Gates(unittest.TestCase):
    def setUp(self):
        from motto_studio import judge as JG
        self.p = mock.patch.object(JG, "_is_mock", return_value=False)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def check(self, text, target=0):
        from motto_studio import gates as GT
        pj = _pj(target)
        return GT.check(pj, pj["episodes"][0], text)

    def test_good_scene_passes_without_length(self):
        r = self.check(GOOD)
        self.assertTrue(r["pass"], r["items"])

    def test_length_too_short(self):
        r = self.check(GOOD, target=120)
        self.assertFalse(r["pass"])
        self.assertTrue(any("長さ" in x for x in r["items"]))

    def test_divided_episode_too_short_is_checked(self):
        """割った話も短すぎは見る（割った話は長さを見ておらず 54 秒の話が通った）"""
        from motto_studio import gates as GT
        pj = _pj(120)
        ep = dict(pj["episodes"][0], divide={"of": "e0", "k": 2, "parts": 2})
        r = GT.check(pj, ep, GOOD)
        self.assertTrue(any("長さ" in x for x in r["items"]))

    def test_divide_only_when_parts_can_be_long_enough(self):
        """割るのは、どの話も 1 話の長さの DIVIDE_MIN 倍以上になるときだけ（120 秒なら 192 秒を超えたとき）"""
        from motto_studio import project as P
        pj = {"settings": {"target_seconds": 120, "original": True}, "cuts": []}
        ep = {"id": "e1", "scenes": [{"lines": []}], "original_range": {"start": 0, "end": 1, "chars": 1}}   # 割るのは原作の範囲を切り出した話だけ（〜 脚本を書いた話は長さの関門で確かめる）
        with mock.patch.object(P, "is_original", return_value=True), mock.patch.object(P, "scenes_seconds", return_value=170.0):
            self.assertIsNone(P.divide_need(pj, ep))                      # 170 秒：割ると 85 秒ずつで短すぎる → 1 話のまま
        with mock.patch.object(P, "is_original", return_value=True), mock.patch.object(P, "scenes_seconds", return_value=230.0):
            self.assertEqual(P.divide_need(pj, ep), (230.0, 120.0))

    def test_long_line_no_action_late_hook_and_format(self):
        long_line = "芳江「" + "あ" * 120 + "」"
        r = self.check("\n".join(["## 台所｜INT NIGHT｜狙い", "登場：芳江", long_line]))
        self.assertTrue(any("1 行" in x for x in r["items"]))
        self.assertTrue(any("ト書き" in x for x in r["items"]))
        silent = "\n".join(["## 台所｜INT NIGHT｜狙い", "登場：芳江"] + ["芳江が廊下を歩いて台所へ移動する。"] * 12 + ["芳江「誰？」"])
        self.assertTrue(any("つかみ" in x for x in self.check(silent)["items"]))
        bad = self.check("## 書斎｜INT DAY｜狙い\n登場：芳江\n芳江が座る。\n芳江「はい」")
        self.assertTrue(any(x.startswith("［硬い点検］書式") for x in bad["items"]))
        self.assertTrue(all(x.startswith("［硬い点検］") for x in r["items"]))


class Chapters(unittest.TestCase):
    def test_heading_detection(self):
        from motto_studio import project as P
        for t in ("第一章　旅立ち", "一", "（三）", "序", "終章", "第12話 再会"):
            self.assertTrue(P.is_chapter_heading(t), t)
        for t in ("これは本文です。", "二人は歩いた", "一つの鍵が、駅のロッカーから見つかったのはその夜のことだった"):
            self.assertFalse(P.is_chapter_heading(t), t)

    def test_parts_cut_at_chapter(self):
        from motto_studio import project as P
        with tempfile.TemporaryDirectory() as d, mock.patch.object(P, "PROJECTS_DIR", __import__("pathlib").Path(d)), \
                mock.patch.object(P, "ORIGINAL_PART_CHARS", 1000):
            f = P.PROJECTS_DIR / "s" / P.ORIGINAL_FILE
            f.parent.mkdir(parents=True)
            body = ["あ" * 99] * 7                                        # 700 字ほど（目安の 6 割を過ぎる）
            f.write_text("\n".join(["一"] + body + ["二"] + body + ["三"] + body), encoding="utf-8")
            parts = P.original_parts("s")
            lines = f.read_text(encoding="utf-8").splitlines()
            starts = [lines[p["offset"] - 1] for p in parts]
            self.assertEqual(starts, ["一", "二", "三"])


ROWS = [  # 青空文庫の作品一覧の行（必要な列だけ）
    {"作品ID": "1", "作品名": "鍵", "副題": "", "分類番号": "NDC 913", "文字遣い種別": "新字新仮名", "作品著作権フラグ": "なし", "人物著作権フラグ": "なし",
     "没年月日": "1948-06-13", "役割フラグ": "著者", "姓": "太宰", "名": "治", "テキストファイルURL": "https://x/1.zip", "図書カードURL": "https://x/c1"},
    {"作品ID": "2", "作品名": "新しい", "副題": "", "分類番号": "NDC 913", "文字遣い種別": "新字新仮名", "作品著作権フラグ": "なし", "人物著作権フラグ": "なし",
     "没年月日": "1970-01-01", "役割フラグ": "著者", "姓": "某", "名": "", "テキストファイルURL": "https://x/2.zip", "図書カードURL": ""},
    {"作品ID": "3", "作品名": "訳", "副題": "", "分類番号": "NDC 933", "文字遣い種別": "新字新仮名", "作品著作権フラグ": "なし", "人物著作権フラグ": "なし",
     "没年月日": "1900-01-01", "役割フラグ": "著者", "姓": "外", "名": "国", "テキストファイルURL": "https://x/3.zip", "図書カードURL": ""},
    {"作品ID": "3", "作品名": "訳", "副題": "", "分類番号": "NDC 933", "文字遣い種別": "新字新仮名", "作品著作権フラグ": "なし", "人物著作権フラグ": "なし",
     "没年月日": "", "役割フラグ": "翻訳者", "姓": "訳", "名": "者", "テキストファイルURL": "https://x/3.zip", "図書カードURL": ""},
    {"作品ID": "4", "作品名": "童話", "副題": "", "分類番号": "NDC K913", "文字遣い種別": "新字旧仮名", "作品著作権フラグ": "なし", "人物著作権フラグ": "なし",
     "没年月日": "1943-03-22", "役割フラグ": "著者", "姓": "新美", "名": "南吉", "テキストファイルURL": "https://x/4.zip", "図書カードURL": ""},
    {"作品ID": "5", "作品名": "保護中", "副題": "", "分類番号": "NDC 913", "文字遣い種別": "新字新仮名", "作品著作権フラグ": "あり", "人物著作権フラグ": "あり",
     "没年月日": "", "役割フラグ": "著者", "姓": "今", "名": "人", "テキストファイルURL": "https://x/5.zip", "図書カードURL": ""},
]


class Collect(unittest.TestCase):
    def test_candidates_only_public_domain_in_japan(self):
        from motto_studio import collect as C
        self.assertEqual([c["id"] for c in C.candidates(ROWS)], ["1"])                       # 没年 1970 は使わない・保護中は使わない
        self.assertEqual(sorted(c["id"] for c in C.candidates(ROWS, kana="any")), ["1", "4"])
        self.assertNotIn("3", [c["id"] for c in C.candidates(ROWS, origin="all")])        # 翻訳者の没年が分からない作品は使わない

    def test_strip_head_and_triage_parse(self):
        from motto_studio import collect as C
        self.assertEqual(C.strip_head("鍵\n太宰治\n\n　本文の一行目。\n二行目。\n三行目。", "鍵", "太宰治"), "本文の一行目。\n二行目。\n三行目。")
        ok = C.triage("鍵", "太宰治", "本文")
        self.assertTrue(ok["pass"])
        self.assertEqual(ok["fit"], 8)
        self.assertEqual(ok["genres"], ["謎解き"])
        ng = C.triage("鍵", "太宰治", "見送り")                                               # 疑似の答え：1 と 5（画で見せられる＝必須）がいいえ
        self.assertFalse(ng["pass"])
        self.assertIn("必須", ng["reason"])
        self.assertEqual([c["yes"] for c in ng["checks"]][:5], [False, True, True, True, False])
        self.assertIn("独白", ng["checks"][4]["ja"])
        self.assertIn("秘密", ok["verdict_ja"])

    def test_ai_verdict_skip_overrides_count(self):
        """問いは 8 つとも「はい」でも、AI の判定が見送りなら推さない（理由と状態を食い違わせない）"""
        from motto_studio import collect as C, judge as JG
        ans = "\n".join(f"{i}: はい｜理由" for i in range(1, 9)) + "\nジャンル: 謎解き\n判定: 見送る\n総評: 山場が無い\nあらすじ: あ"
        with mock.patch.object(JG, "_ask", return_value=ans):
            t = C.triage("鍵", "太宰治", "本文")
        self.assertFalse(t["pass"])
        self.assertIn("山場が無い", t["reason"])

    def test_collect_adds_once_and_records_skipped(self):
        from motto_studio import collect as C, db as DB, library as LIB
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"MOTTO_DB": d + "/t.db"}):
            texts = {"https://x/1.zip": "本文。" * 2000, "https://x/4.zip": "見送り。" * 2000}
            with mock.patch.object(C, "load_index", return_value=ROWS), mock.patch.object(C, "fetch_text", side_effect=lambda u: texts[u]):
                r = C.collect("u1", n=5, kana="any", min_chars=100, max_chars=100000)
                self.assertEqual([a["title"] for a in r["added"]], ["鍵"])
                self.assertEqual([s["title"] for s in r["skipped"]], ["童話"])
                again = C.collect("u1", n=5, kana="any", min_chars=100, max_chars=100000)
                self.assertEqual(again["looked"], 0)                                            # 一度見た作品は見ない
            rows = {x["title"]: dict(x) for x in DB.q("SELECT title, status, source, fit FROM stories")}
            self.assertEqual(rows["鍵"]["status"], "candidate")                          # 選題の池（人が加えるまで工場は使わない）
            self.assertEqual(rows["童話"]["status"], "skipped")
            self.assertEqual(rows["鍵"]["source"], "aozora:1")
            st = next(x for x in LIB.visible({"id": "u1", "admin": True}) if x["title"] == "鍵")
            self.assertIn("秘密", st["intro_ja"])
            self.assertEqual(len(st["triage"]["checks"]), 8)
            LIB.add("u1", "人が入れた話", "あ" * 300)
            self.assertEqual(LIB.claim_next("u1")["title"], "人が入れた話")
            self.assertIsNone(LIB.claim_next("u1"))                                         # 池の物語は取らない
            LIB.set_status(st["id"], "new")                                                  # 「加える」
            self.assertEqual(LIB.claim_next("u1")["title"], "鍵")


class DailySwitch(unittest.TestCase):
    def test_daily_switch_keeps_count(self):
        """自動の採集を止めても 1 日の数は残し、止めている間は採集しない"""
        from tests.test_db_auth import fresh_dir
        from motto_studio import collect as COL
        fresh_dir()
        COL.save_daily(5, "amy", {})
        COL.set_daily_on(False)
        st = COL.daily_settings()
        self.assertEqual((st["per_day"], st["on"]), (5, False))
        with mock.patch.object(COL, "start") as start:
            self.assertFalse(COL.daily_tick())
            start.assert_not_called()
        COL.set_daily_on(True)
        self.assertTrue(COL.daily_settings()["on"])


if __name__ == "__main__":
    unittest.main()
