"""1 話の長さを作り始めるときに選べる：選んだ長さに、Spine の依頼文の秒と字数が合う"""
import unittest

from motto_studio import framework as FW, project as P
from tests.fw_fixture import BUILTIN

DRAFT = FW.ROOT / BUILTIN                                              # 元からある Spine


def work(sec):
    return {"slug": "ep_len_test", "settings": {"studio": "short", "from_original": True, "length_free": False, "target_seconds": sec,
                                                "video_model": "seedance20fast", "aspect_ratio": "9:16"}, "episodes": [], "cuts": []}   # 保存しない（作品のフォルダを作らない）


class EpLength(unittest.TestCase):
    def test_choices(self):                                            # 選べるのは 2 つだけ。ほかの値は受けない
        self.assertEqual([c[0] for c in P.EP_SECONDS_CHOICES], [110, 150])
        self.assertEqual(P.ep_seconds_choice(110), 110)
        self.assertEqual(P.ep_seconds_choice("150"), 150)
        self.assertIsNone(P.ep_seconds_choice(90))
        self.assertIsNone(P.ep_seconds_choice(None))

    def test_values_long(self):                                        # 2分30秒〜3分：今までの文と同じ数字（156〜172.1 秒・600〜660 字）
        v = FW.placeholder_values(work(150))
        self.assertEqual((v["LINE_MIN"], v["LINE_MAX"]), ("156", "172.1"))
        self.assertEqual((v["EP_CHARS_MIN"], v["EP_CHARS_MAX"]), ("600", "660"))

    def test_values_short(self):                                       # 1分30秒〜2分30秒：秒も字数も短くなる
        v = FW.placeholder_values(work(110))
        self.assertEqual((v["LINE_MIN"], v["LINE_MAX"]), ("114.4", "126.2"))
        self.assertEqual((v["EP_CHARS_MIN"], v["EP_CHARS_MAX"]), ("440", "480"))

    def test_spine_has_no_fixed_length(self):                          # Spine の依頼文に、長さ・字数を直に書かない（差し込みで受け取る）
        files = sorted(DRAFT.glob("*.md"))
        self.assertIn("B.md", [f.name for f in files])
        for f in files:
            t = f.read_text(encoding="utf-8")
            for bad in ("2分30秒〜3分", "2 分 30 秒〜3 分", "600〜660字", "500〜590 字"):
                self.assertNotIn(bad, t, f.name)

    def test_spine_prompt_filled(self):                                # 脚本の段の依頼文に、選んだ長さの数字が入る
        t = FW.fill_limits(work(110), (DRAFT / "B.md").read_text(encoding="utf-8"))
        self.assertIn("長さは114.4〜126.2秒", t)
        self.assertIn("合計約440〜480字", t)
        self.assertNotIn("{LINE_MIN}", t)
        self.assertNotIn("{EP_CHARS_MIN}", t)


if __name__ == "__main__":
    unittest.main()
