"""プロジェクト概要：gpt-6.1-terra（medium）が原作と作品の情報を読んで題名・あらすじ・ジャンルなどを書き、
project["work_info"] に残す。ジャンルは 14 ジャンルの 1 つ、手で直して保存もできる"""
import json
import pathlib
import tempfile
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import generation as F  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import work_info as WI  # noqa: E402


class _Res:
    def __init__(self, text):
        self.text = text


ANSWER = {"title": "夜勤の写真", "catch": "一枚の写真が、看護師の夜を変える", "synopsis": "夜勤の看護師・葵は、患者の枕元で古い写真を見つける。写っていたのは誰なのか。",
          "synopsis_long": "長いあらすじ", "genre": "謎解き", "tags": ["#病院", "夜勤", "写真"],
          "characters": [{"name": "葵", "role": "看護師", "note": "まじめで頑固"}, {"role": "名前なし"}], "setting": "現代の地方の病院", "extra": "捨てる"}


class WorkInfo(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = (P.PROJECTS_DIR, F.MODE, L.complete)
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        pj = P.new_project("wi", "夜勤の写真", "c")
        pj["logline_ja"] = "夜勤の看護師が一枚の写真から真実に近づく"
        pj["assets"]["characters"] = [{"id": "aoi", "name_ja": "葵", "role_ja": "看護師", "images": []}]
        P.save(pj)
        (P.PROJECTS_DIR / "wi" / P.ORIGINAL_FILE).parent.mkdir(parents=True, exist_ok=True)
        (P.PROJECTS_DIR / "wi" / P.ORIGINAL_FILE).write_text("原作の本文。葵は夜勤の病棟で写真を見つけた。", encoding="utf-8")
        F.MODE = "real"
        self.asked = []

        def complete(task, prompt, slug=None, timeout=600, override=None, **k):
            self.asked.append({"task": task, "prompt": prompt, "override": override})
            return _Res("```json\n" + json.dumps(ANSWER, ensure_ascii=False) + "\n```")
        L.complete = complete

    def tearDown(self):
        P.PROJECTS_DIR, F.MODE, L.complete = self._old

    def test_generate_with_writer_model(self):
        out = WI.generate("wi")
        a = self.asked[0]
        self.assertEqual(a["override"], {"provider": "openai", "model": "gpt-6.1-terra", "effort": "medium"})
        self.assertIn("葵は夜勤の病棟で写真を見つけた", a["prompt"])          # 原作を渡す
        self.assertIn("夜勤の看護師が一枚の写真から真実に近づく", a["prompt"])  # 作品の情報も渡す
        self.assertIn("謎解き", a["prompt"])                                    # ジャンルの選択肢
        w = P.load("wi")["work_info"]
        self.assertEqual(w["genre"], "謎解き")
        self.assertEqual(w["tags"], ["病院", "夜勤", "写真"])                    # 「#」は外す
        self.assertEqual(w["characters"], [{"name": "葵", "role": "看護師", "note": "まじめで頑固"}])   # 名前の無い人は捨てる
        self.assertNotIn("extra", w)
        self.assertEqual((w["status"], w["by"]), (None, "gpt-6.1-terra"))
        self.assertEqual(out["title"], "夜勤の写真")

    def test_seishun_is_allowed(self):                                        # 青春は概要だけの選択肢
        self.assertEqual(WI.clean(json.dumps(dict(ANSWER, genre="青春"), ensure_ascii=False))["genre"], "青春")
        self.assertIn("青春", WI.build_prompt(P.load("wi")))

    def test_unknown_genre_is_blank(self):
        self.assertEqual(WI.clean(json.dumps(dict(ANSWER, genre="宇宙西部劇"), ensure_ascii=False))["genre"], "")

    def test_failure_is_recorded(self):
        L.complete = lambda *a, **k: _Res("ごめんなさい")
        with self.assertRaises(ValueError):
            WI.generate("wi")
        w = P.load("wi")["work_info"]
        self.assertEqual(w["status"], "failed")
        self.assertIn("JSON", w["error"])

    def test_long_original_keeps_head_and_tail(self):
        body = "頭" + "あ" * (WI.ORIGINAL_MAX + 1000) + "終わり"
        (P.PROJECTS_DIR / "wi" / P.ORIGINAL_FILE).write_text(body, encoding="utf-8")
        s = WI._original("wi")
        self.assertTrue(s.startswith("頭") and s.endswith("終わり"))
        self.assertLess(len(s), WI.ORIGINAL_MAX + 100)

    def test_save_by_hand(self):
        WI.generate("wi")
        w = WI.save("wi", {"title": " 直した題名 ", "tags": "病院、夜勤,写真", "characters": [{"name": "葵", "role": "主人公"}], "unknown": 1})
        self.assertEqual(w["title"], "直した題名")
        self.assertEqual(w["tags"], ["病院", "夜勤", "写真"])
        self.assertEqual(w["characters"], [{"name": "葵", "role": "主人公", "note": ""}])
        self.assertNotIn("unknown", w)
        self.assertTrue(w["edited_at"])
        self.assertEqual(w["synopsis"], ANSWER["synopsis"])                    # 直していない項目はそのまま

    def test_fills_only_blanks(self):                                         # AI で記入は空欄だけを埋める
        WI.save("wi", {"title": "人が決めた題名", "genre": "青春"})
        self.assertNotIn("title", WI.blanks(P.load("wi")))
        out = WI.generate("wi")
        self.assertIn("人が決めた題名", self.asked[0]["prompt"])               # 決まっている項目を渡してそろえさせる
        w = P.load("wi")["work_info"]
        self.assertEqual((w["title"], w["genre"]), ("人が決めた題名", "青春"))   # 埋まっている項目は変えない
        self.assertEqual(w["synopsis"], ANSWER["synopsis"])                    # 空欄は埋まる
        self.assertNotIn("title", out)
        self.assertEqual(WI.blanks(P.load("wi")), [])

    def test_title_becomes_project_title(self):                               # 概要のタイトルが埋まれば作品の題名になる
        WI.generate("wi")
        self.assertEqual(P.load("wi")["title_ja"], ANSWER["title"])
        WI.save("wi", {"title": "手で決めた題名"})
        self.assertEqual(P.load("wi")["title_ja"], "手で決めた題名")
        WI.save("wi", {"title": ""})                                         # 空にしても作品の題名は消さない
        self.assertEqual(P.load("wi")["title_ja"], "手で決めた題名")
        WI.save("wi", {"synopsis": "あらすじだけ直す"})
        self.assertEqual(P.load("wi")["title_ja"], "手で決めた題名")

    def test_mock_does_not_call_model(self):
        F.MODE = "mock"
        WI.generate("wi")
        self.assertEqual(self.asked, [])
        self.assertEqual(P.load("wi")["work_info"]["by"], "mock")


if __name__ == "__main__":
    unittest.main()
