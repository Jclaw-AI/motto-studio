"""原作から作る作品：話ごとの範囲（original_range）の終わりの決め方"""
import tempfile
import unittest

from motto_studio import project as P


class OriginalRange(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def _pj(self, src, n=2):
        pj = P.new_project("orig1", "t", "c")
        pj["episodes"] = [{"id": f"ep{i}", "n": i} for i in range(1, n + 1)]
        P.save(pj)
        f = P.PROJECTS_DIR / "orig1" / P.ORIGINAL_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(src, encoding="utf-8")
        return pj

    def novel(self, ep):
        return (P.PROJECTS_DIR / "orig1" / "drafts" / f"novel_{ep}.md").read_text(encoding="utf-8").strip()

    def test_one_paragraph_two_episodes(self):
        self._pj("灯は店に立つ。客が来た。客は珈琲を頼む。灯は写真を見る。翌晩、客は来なかった。手紙が届く。")   # 改行の無い 1 段落
        P.original_range("orig1", "ep1", "灯は店に立つ。", "客は珈琲を頼む。")
        P.original_range("orig1", "ep2", "灯は写真を見る。", "手紙が届く。")
        self.assertEqual((self.novel("ep1"), self.novel("ep2")), ("灯は店に立つ。客が来た。客は珈琲を頼む。", "灯は写真を見る。翌晩、客は来なかった。手紙が届く。"))

    def test_continuation_after_quote_is_kept(self):
        self._pj("山嵐は「帰れ」と云って、さっさと学校へ帰って来た。おれは宿へ戻った。")
        P.original_range("orig1", "ep1", "山嵐は「帰れ", "帰れ」")
        self.assertEqual(self.novel("ep1"), "山嵐は「帰れ」と云って、さっさと学校へ帰って来た。")       # 閉じの後ろの地の文を落とさない
        P.original_range("orig1", "ep2", "おれは宿へ戻った。", "おれは宿へ戻った。")
        self.assertEqual(self.novel("ep2"), "おれは宿へ戻った。")

    def test_closed_quote_then_new_sentence(self):
        self._pj("「行こう。」彼女は立った。")
        P.original_range("orig1", "ep1", "「行こう。」", "「行こう。」")
        self.assertEqual(self.novel("ep1"), "「行こう。」")                                          # 次の文まで取らない

    def test_mid_sentence_end_extends_to_sentence(self):
        self._pj("雪の夜、澪は古本屋に入った。店主は絵本を出した。\n次の段落。")
        P.original_range("orig1", "ep1", "雪の夜", "店主は絵本")
        self.assertEqual(self.novel("ep1"), "雪の夜、澪は古本屋に入った。店主は絵本を出した。")


if __name__ == "__main__":
    unittest.main()
