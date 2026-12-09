"""価格表：言語・画像・動画の単価を 1 か所で。記録・見積が同じ値を使う"""
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import models as M  # noqa: E402
from motto_studio import pricing as PR  # noqa: E402


class Pricing(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_video_price_set_by_admin(self):
        m = M.VIDEO_MODELS["seedance20fast"]
        self.assertEqual(M.estimate_video_usd(m, "720p", 10), 0.0)                 # 単価は既定 0（管理者が送り先の料金を入れる）
        PR.set_price("video", "seedance20fast", {"480p": 0.02, "720p": 0.01}, by="t")
        self.assertAlmostEqual(M.estimate_video_usd(m, "720p", 10), 0.1)          # 見積も記録もこの値（video.py は estimate_video_usd を使う）
        self.assertAlmostEqual(M.estimate_video_usd(m, "480p", 5), 0.1)
        row = next(x for x in PR.catalog()["video"] if x["key"] == "seedance20fast")
        self.assertEqual((row["changed"], row["per_sec"]["720p"]), (True, 0.01))
        PR.set_price("video", "seedance20fast", None)
        self.assertEqual(M.estimate_video_usd(m, "720p", 10), 0.0)
        with self.assertRaises(ValueError):
            PR.set_price("video", "seedance20fast", {"4k": 1})

    def test_image_prices_and_openai_key(self):
        self.assertEqual(PR.image_key("openai:gpt-image-2"), "openai:gpt-image-2")
        PR.set_price("image", "openai:gpt-image-2", 0.03)
        from motto_studio import openai_image as OI
        self.assertEqual(OI.spec("openai:gpt-image-2")["usd"], 0.03)              # 1 枚の額は価格表から
        self.assertEqual(M.image_price({"settings": {}}), 0.03)
        with self.assertRaises(KeyError):
            PR.set_price("image", "nope", 1)

    def test_llm_equiv(self):
        PR.set_price("llm", "claude-sonnet-5-5", {"input": 2, "output": 10})
        eq = PR.llm_equiv_usd("claude-sonnet-5-5", {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_input_tokens": 1_000_000})
        self.assertAlmostEqual(eq, 2 + 1 + 0.2)                                     # 入力 2 ＋ 出力 1 ＋ キャッシュ読み 0.1 倍
        self.assertIsNone(PR.llm_equiv_usd("unknown-model", {"input_tokens": 5}))


if __name__ == "__main__":
    unittest.main()
