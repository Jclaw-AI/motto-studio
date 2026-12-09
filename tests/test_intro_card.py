"""人物の紹介：場面の「紹介：名前｜ひと言」→ 地の文の印 → ビートの中の秒 → 字幕のファイル"""
import tempfile
import unittest
from pathlib import Path

from motto_studio import novel as N
from motto_studio import project as P
from motto_studio import shot as SH


class IntroCard(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("intro1", "t", "c")                              # 作品を作る
        P.add_asset(pj, "characters", "kurose", "黒瀬隼人", "a man")        # 主な人物
        P.add_asset(pj, "characters", "mizuki", "白石美月", "a woman")      # 主な人物
        P.add_asset(pj, "characters", "driver", "運転手", "a driver")       # 脇役
        next(a for a in pj["assets"]["characters"] if a["id"] == "driver")["minor"] = True
        P.add_asset(pj, "locations", "street", "坂", "a street")
        self.pj = pj

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    TEXT = ("## 坂｜EXT NIGHT｜客が来る\n登場：黒瀬隼人・運転手\n"
            "ハイヤーが坂を上る。\n"
            "紹介：黒瀬隼人｜黒瀬不動産グループ 副社長\n"
            "後ろの席で、黒瀬隼人がコートの襟に顔を埋めている。\n"
            "黒瀬隼人「……なんだ、この匂い」\n")

    def test_split_marks_next_action(self):
        scenes, errors = N.split(self.pj, self.TEXT)
        self.assertEqual(errors, [])
        lines = scenes[0]["lines"]
        self.assertNotIn("intro", lines[0])                                  # 紹介の前の地の文には付かない
        self.assertEqual(lines[1]["intro"], {"char": "kurose", "text": "黒瀬不動産グループ 副社長"})
        self.assertEqual(len(lines), 3)                                      # 紹介の行そのものは行にならない

    def test_split_errors(self):
        bad = self.TEXT.replace("紹介：黒瀬隼人", "紹介：白石美月")          # 登場にいない人
        self.assertTrue(any("登場" in e for e in N.split(self.pj, bad)[1]))
        bad = self.TEXT.replace("後ろの席で、黒瀬隼人がコートの襟に顔を埋めている。\n", "")   # 次が地の文でない
        self.assertTrue(any("地の文" in e for e in N.split(self.pj, bad)[1]))
        bad = self.TEXT + "紹介：黒瀬隼人｜社長\n"                            # 最後に残る
        self.assertTrue(any("地の文がありません" in e for e in N.split(self.pj, bad)[1]))

    def _with_episode(self):
        scenes, _ = N.split(self.pj, self.TEXT)
        for l, sec in zip(scenes[0]["lines"], (1.5, 2.0, 2.5)):
            l["sec"] = sec
        self.pj["episodes"] = [{"id": "ep1", "n": 1, "scenes": scenes}, {"id": "ep2", "n": 2, "scenes": []}]
        P.sync_cuts_from_scenes(self.pj, "ep1")
        return self.pj["cuts"][0]

    def test_cut_intros_offset(self):
        cut = self._with_episode()
        self.assertEqual(P.cut_intros(self.pj, cut), [(1.5, "黒瀬隼人", "黒瀬不動産グループ 副社長")])   # 前の地の文 1.5 秒のあと

    def test_intro_pending(self):
        self._with_episode()
        eps = self.pj["episodes"]
        self.assertEqual(P.intro_pending(self.pj, eps[0]), ["黒瀬隼人", "白石美月"])   # 脇役は入らない
        self.assertEqual(P.intro_pending(self.pj, eps[1]), ["白石美月"])               # 前の話で紹介した人は外れる

    def test_subtitle_files(self):
        d = Path(tempfile.mkdtemp())
        names = [(1.7, 3.7, "黒瀬隼人", "黒瀬不動産グループ 副社長")]
        st = dict(SH.sub_style({}), intro_fx="fade")                        # 出方の既定は作品ごとのランダム。じわっとは 1 字 1 つの出来事
        SH._write_files(d / "r.vtt", d / "r.srt", [(0.0, 1.0, "やあ")], [], st, names)
        self.assertIn("name1\n00:00:01.700 --> 00:00:03.700", (d / "r.vtt").read_text(encoding="utf-8"))
        vtt = (d / "r.vtt").read_text(encoding="utf-8")
        self.assertIn("<c.nm>黒瀬隼人</c>", vtt)                             # 左上に縦書き：字幕の縦書きの指定で
        self.assertIn("<c.say>黒瀬不動産グループ 副社長</c>", vtt)
        self.assertIn("vertical:lr line:", vtt)
        self.assertIn("name1s\n", vtt)
        SH.write_ass(d / "r.srt", d / "r.ass", 1080, 1920, True, [], st, names)
        ass = (d / "r.ass").read_text(encoding="utf-8")
        self.assertEqual(ass.count("}隼\n"), 2)                               # 1 字ずつ、影と字の 2 層
        (x1, top, *_a), (x2, *_r) = SH._name_cols(1080, 1920, round(1080 * st["size"] / 100), "黒瀬隼人", "黒瀬不動産グループ 副社長")
        self.assertTrue(x2 < x1 < 1080 * 0.3 and top < 1920 * 0.1)              # 左上：名前の列の左にひと言の列（縦書きは右の列から読む）


if __name__ == "__main__":
    unittest.main()
