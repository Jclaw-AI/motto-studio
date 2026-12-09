"""脚本とカットの直し：外見の名前を重ねない・場面の意味と重さ・言い始めと言い終わりの確認・時をさかのぼる所の黒・場所の変わり目の切り方"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import novel as N
from motto_studio import project as P
from motto_studio import prompts as PR
from motto_studio import transitions as TR


class CutFixes(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("lcut1", "t", "c")                                # 作品を作る
        P.add_asset(pj, "characters", "kurose", "黒瀬隼人", "a man")        # 話す人
        P.add_asset(pj, "characters", "mizuki", "白石美月", "a woman")      # 聞く人
        P.add_asset(pj, "locations", "hall", "広間", "a hall")
        self.pj = pj

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def test_look_name_not_doubled(self):
        base = {"id": "mizuki", "name_ja": "白石美月", "name_en": "Mizuki Shiraishi"}
        look = {"id": "mizuki:coat", "parent": "mizuki", "name_ja": "白石美月（コート）", "name_en": "Mizuki Shiraishi (coat)"}
        pj = {"assets": {"characters": [base]}}
        with mock.patch.object(P, "ASSET_KINDS", ("characters",)):
            self.assertEqual(PR.asset_name(pj, look, "en"), "Mizuki Shiraishi (coat)")   # 「Mizuki Shiraishi (Mizuki Shiraishi (coat))」にしない
            self.assertEqual(PR.asset_name(pj, dict(look, name_en="coat", name_ja="コート"), "en"), "Mizuki Shiraishi (coat)")

    def test_meaning_weight(self):
        text = "## 広間｜INT NIGHT｜客を迎える\n意味：黒瀬が美月に会いに来たと分かる\n重さ：見せ場｜40 秒\n登場：黒瀬隼人・白石美月\n黒瀬隼人「今夜は、あなたに会いに来た」\n"
        scenes, errors = N.split(self.pj, text)
        self.assertEqual(errors, [])
        sc = scenes[0]
        self.assertEqual((sc["meaning"], sc["weight"], sc["target_sec"]), ("黒瀬が美月に会いに来たと分かる", "見せ場", 40))
        self.assertEqual(len(sc["lines"]), 1)                                # 意味・重さは行にならない
        _s, errors = N.split(self.pj, text.replace("見せ場｜40 秒", "大事"))
        self.assertTrue(any("重さは" in e for e in errors))

    def test_speech_tail(self):
        from motto_studio import review as RV
        rows, _ = RV.speech_check([{"char": "a", "ja": "今夜、あの人は来なかった"}], [(0, 1, "今夜、あの人は来な")])
        self.assertGreaterEqual(rows[0][2], RV.SPEECH_LINE_MIN)              # 割合だけなら○になる
        self.assertFalse(rows[0][3])                                         # 語尾が欠けた：×
        rows, _ = RV.speech_check([{"char": "a", "ja": "今夜、あの人は来なかった"}], [(0, 1, "今夜あの人は来なかった")])
        self.assertTrue(rows[0][3])
        rows, _ = RV.speech_check([{"char": "a", "ja": "銭湯でございます。この辺りに、まだ一軒だけ残っておりまして"}], [(0, 1, "この辺りにまだ一軒だけ残っておりまして")])
        self.assertFalse(rows[0][3])                                         # 言い始めが抜けた：×

    def test_back_in_time_black(self):
        text = ("## 広間｜INT NIGHT｜今\n登場：黒瀬隼人\n黒瀬隼人「来た」\n"
                "## 広間｜INT NIGHT - 三週間前｜前\n登場：白石美月\n白石美月「まだ」\n")
        scenes, errors = N.split(self.pj, text)
        self.assertEqual(errors, [])
        self.pj["episodes"] = [{"id": "ep1", "n": 1, "scenes": scenes}]
        self.pj["cuts"] = []
        P.sync_cuts_from_scenes(self.pj, "ep1")
        ep = self.pj["episodes"][0]
        why = TR.plan(ep, [c for c in self.pj["cuts"] if c.get("episode") == "ep1"])
        self.assertEqual(why[-1], "時をさかのぼる")
        self.assertEqual(TR.KIND[why[-1]], "black")

    def test_place_change_cut_or_dip(self):
        """場所が変わるだけ＝何も入れずに切る、場所が変わり時間も飛ぶ＝一瞬の暗転"""
        text = ("## 広間｜INT NIGHT｜今\n登場：黒瀬隼人\n黒瀬隼人「来た」\n"
                "## 庭｜EXT NIGHT｜外\n登場：白石美月\n白石美月「まだ」\n"
                "## 書斎｜INT DAY - 三日後｜後\n登場：黒瀬隼人\n黒瀬隼人「三日たった」\n")
        P.add_asset(self.pj, "locations", "garden", "庭", "a garden")      # 場所を 3 つ
        P.add_asset(self.pj, "locations", "study", "書斎", "a study")
        scenes, errors = N.split(self.pj, text)
        self.assertEqual(errors, [])
        self.pj["episodes"] = [{"id": "ep1", "n": 1, "scenes": scenes}]
        self.pj["cuts"] = []
        P.sync_cuts_from_scenes(self.pj, "ep1")
        ep = self.pj["episodes"][0]
        why = TR.plan(ep, [c for c in self.pj["cuts"] if c.get("episode") == "ep1"])
        self.assertEqual(why, [None, None, "場所と時間が変わる"])                 # 広間 → 庭（同じ夜）は切る、庭 → 書斎（三日後）は暗転
        self.assertEqual(TR.KIND[why[-1]], "dip")
        self.assertNotIn("wipe", TR.KIND.values())                           # 横のワイプはどこにも使わない


if __name__ == "__main__":
    unittest.main()
