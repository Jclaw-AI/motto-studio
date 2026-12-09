"""セリフの切り方：横長の字幕の既定・言い始めと言い終わりの確認"""
import tempfile
import unittest
from pathlib import Path

from motto_studio import project as P
from motto_studio import review as RV
from motto_studio import shot as SH


class SerifuKiri(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def test_wide_subtitle_default(self):
        pj = P.new_project("serifu2", "t", "c")
        pj["settings"]["aspect_ratio"] = "16:9"                               # 横長の作品
        self.assertEqual(P.aspect_of(pj), "16:9")
        st = SH.sub_style(pj)
        self.assertEqual((st["chars"], st["lines"]), (16, 1))                 # 横長の既定は 1 行 16 文字・1 行（7 文字だと言葉の途中で折れた）
        tall = P.new_project("serifu3", "t", "c")
        self.assertEqual(SH.sub_style(tall)["chars"], SH.SUB_FIXED_TALL["chars"])   # 縦は固定

    def test_speech_head_and_tail(self):
        rows, _ = RV.speech_check([{"char": "a", "ja": "今夜、あの人は来なかった"}], [(0, 1, "今夜、あの人は来な")])
        self.assertGreaterEqual(rows[0][2], RV.SPEECH_LINE_MIN)              # 割合だけなら○になる
        self.assertFalse(rows[0][3])                                         # 語尾が欠けた：×
        rows, _ = RV.speech_check([{"char": "a", "ja": "今夜、あの人は来なかった"}], [(0, 1, "今夜あの人は来なかった")])
        self.assertTrue(rows[0][3])
        rows, _ = RV.speech_check([{"char": "a", "ja": "銭湯でございます。この辺りに、まだ一軒だけ残っておりまして"}], [(0, 1, "この辺りにまだ一軒だけ残っておりまして")])
        self.assertFalse(rows[0][3])                                         # 言い始めが抜けた：×


if __name__ == "__main__":
    unittest.main()
