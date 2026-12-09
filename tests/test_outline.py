"""改編の大綱の点検（motto_studio/outline.py）：どの門も、通らない例で本当に止まることを確かめる"""
import copy
import unittest

from motto_studio import outline as OL

SRC = "夜の館に男が来た。\n「ここは誰の家だ」と男は問うた。\n娘は骨の部屋の鍵を隠した。"


def good():
    return {
        "core": "館に囚われた娘が、骨の部屋の秘密で男と取り引きする話",
        "keep": [{"what": "鍵を隠す娘", "why": "娘の選択が軸", "evidence": "娘は骨の部屋の鍵を隠した。"}],
        "cut": [{"what": "執事の過去の線", "why": "主な線に効かない"}],
        "merge": [{"what": "二人の下男を一人に", "why": "役目が同じ"}],
        "characters": [
            {"id": "C01", "name": "娘", "tier": "lead", "role": "主人公", "arc": "隠すから明かすへ", "from": ["原作の娘"]},
            {"id": "C02", "name": "男", "tier": "lead", "role": "訪ね人", "arc": "疑いから信へ", "from": ["原作の男"]},
            {"id": "C03", "name": "下男", "tier": "functional", "role": "見張り", "from": ["合わせた：下男 2 人"]},
        ],
        "beats": [
            {"id": "B01", "type": "明かし", "weight": "minor", "episode": 1, "setup": "男が来る", "payoff": "娘が鍵を隠す"},
            {"id": "B02", "type": "反転", "weight": "major", "episode": 2, "setup": "鍵を探す男", "payoff": "娘が鍵を差し出す"},
            {"id": "B03", "type": "決着", "weight": "major", "episode": 3, "setup": "骨の部屋", "payoff": "秘密が明かされる"},
        ],
        "episodes": [
            {"ep": 1, "synopsis": "夜の館に男が来て、娘は鍵を隠す。", "hook": "男は鍵に気づくのか", "characters": ["C01", "C02"], "warnings": []},
            {"ep": 2, "synopsis": "男が館を探り、娘は鍵を差し出す。", "hook": "骨の部屋に何があるのか", "characters": ["C01", "C02"], "warnings": []},
            {"ep": 3, "synopsis": "三人で骨の部屋に入り、秘密が明かされる。", "hook": "館を出られるのか", "characters": ["C01", "C02", "C03"],
             "crowd_plan": "下男は扉の外の背中だけ", "warnings": []},
        ],
    }


class TestOutline(unittest.TestCase):
    def fails(self, o):
        return OL.check(o, SRC)

    def test_good_passes(self):
        self.assertEqual(self.fails(good()), [])

    def test_evidence_must_be_in_source(self):
        o = good()
        o["keep"][0]["evidence"] = "娘は鍵を燃やした。"
        self.assertTrue(any("原作に見つかりません" in x for x in self.fails(o)))
        o["keep"][0]["evidence"] = "娘は骨の部屋の\n鍵を隠した。"           # 改行・空白の違いは同じとみる
        self.assertEqual(self.fails(o), [])

    def test_cut_required(self):
        o = good()
        o["cut"] = []
        self.assertTrue(any("cut" in x for x in self.fails(o)))

    def test_tier_limits_and_arc(self):
        o = good()
        o["characters"] = [dict(o["characters"][0], id=f"C{i}") for i in range(6)]
        self.assertTrue(any("主役の組" in x for x in self.fails(o)))
        o = good()
        o["characters"][1]["arc"] = ""
        self.assertTrue(any("arc" in x for x in self.fails(o)))

    def test_beat_gap(self):
        o = good()
        o["episodes"] += [dict(o["episodes"][0], ep=k) for k in range(4, 9)]
        self.assertTrue(any("第 4〜8 話に見せ場がありません" in x for x in self.fails(o)))

    def test_first_major_not_last(self):
        o = good()
        o["beats"][1]["weight"] = o["beats"][2]["weight"] = "minor"
        self.assertTrue(any("major" in x for x in self.fails(o)))
        o = good()
        o["beats"][1]["weight"] = "minor"
        self.assertTrue(any("最終話" in x for x in self.fails(o)))

    def test_no_dialogue_in_synopsis(self):
        o = good()
        o["episodes"][0]["synopsis"] = "男が「誰だ」と問う。"
        self.assertTrue(any("セリフ" in x for x in self.fails(o)))

    def test_refs_and_idle(self):
        o = good()
        o["episodes"][0]["characters"].append("C09")
        self.assertTrue(any("C09" in x for x in self.fails(o)))
        o = good()
        o["episodes"][2]["characters"] = ["C01", "C02"]
        self.assertTrue(any("どの話にも出ない" in x for x in self.fails(o)))

    def test_crowd_plan(self):
        o = good()
        o["episodes"][2]["crowd_plan"] = ""
        self.assertTrue(any("crowd_plan" in x for x in self.fails(o)))

    def test_warnings_scan(self):
        o = good()
        o["episodes"][1]["synopsis"] = "雨の夜、男が館を探り、娘は鍵を差し出す。"
        self.assertTrue(any("雨" in x for x in self.fails(o)))
        o["episodes"][1]["warnings"] = ["雨"]
        self.assertEqual(self.fails(o), [])

    def test_episode_order(self):
        o = good()
        o["episodes"][1]["ep"] = 5
        self.assertTrue(any("順に" in x for x in self.fails(o)))

    def test_add(self):
        """足し（原作に無い出来事）：3 つまで・原作にいる人物で・観点と話の番号つき。人物は足さない"""
        o = good()
        o["add"] = [{"what": "娘と男が鍵をめぐって言い争う", "why": "原作では二人の関係が動かない", "for": "心", "episode": 2, "uses": ["C01", "C02"]}]
        self.assertEqual(self.fails(o), [])
        self.assertIn("娘と男が鍵をめぐって言い争う", OL.brief(o))
        self.assertIn("娘と男が鍵をめぐって言い争う", OL.episode_brief(o, 2))
        self.assertNotIn("言い争う", OL.episode_brief(o, 1))
        self.assertEqual(OL.decisions(o)["add"], ["娘と男が鍵をめぐって言い争う"])
        o["add"] = o["add"] * 4
        self.assertTrue(any("3 つまで" in x for x in self.fails(o)))
        o = good()
        o["add"] = [{"what": "x", "why": "y", "for": "派手", "episode": 9, "uses": ["C09"]}]
        f = self.fails(o)
        self.assertTrue(any("for" in x for x in f))
        self.assertTrue(any("episode" in x for x in f))
        self.assertTrue(any("C09" in x for x in f))
        o["add"][0]["uses"] = []
        self.assertTrue(any("uses" in x for x in self.fails(o)))
        o = good()
        o["characters"][2]["from"] = ["新しく作った人物"]
        self.assertTrue(any("人物は足さない" in x for x in self.fails(o)))

    def test_texts(self):
        o = good()
        self.assertIn("執事の過去の線", OL.brief(o))
        self.assertIn("娘が鍵を差し出す", OL.episode_brief(o, 2))
        self.assertIn("第 3 話", OL.score_text(o, "骸骨館"))
        self.assertEqual(OL.decisions(o)["major"], [2, 3])
        self.assertEqual(OL.check("x"), ["大綱が JSON のオブジェクトではありません"])
        self.assertEqual(OL.decisions(copy.deepcopy(o))["eps"], 3)


class TestScoreAverage(unittest.TestCase):
    """工場の採点は 3 回聞いて平均する"""
    def test_average(self):
        from unittest import mock
        from motto_studio import judge as JG
        seq = iter([{"points": {"心": 1, "予想": 2}, "reasons": {"心": "a"}, "flags": {"取って付けた": True}, "total": 3, "raw": "1"},
                    {"points": {"心": 2, "予想": 3}, "reasons": {"心": "b"}, "flags": {"取って付けた": False}, "total": 5, "raw": "2"},
                    {"points": {"心": 3, "予想": 3}, "reasons": {"心": "c"}, "flags": {"取って付けた": False}, "total": 6, "raw": "3"}])
        with mock.patch.object(JG, "score_outline", side_effect=lambda *a, **k: next(seq)):
            r = JG.score_outline_avg("x", runs=3)
        self.assertEqual(r["points"], {"心": 2.0, "予想": 2.7})
        self.assertFalse(r["flags"]["取って付けた"])                    # 3 回中 1 回だけ → 欠格にしない
        self.assertEqual(r["reasons"], {"心": "b"})                      # 平均 4.7 に近い回（5）の理由
        self.assertEqual(r["spread"], 3)
        seq2 = iter([{"point": 2, "reason": "p"}, {"point": 4, "reason": "q"}, {"point": 3, "reason": "r"}])
        orig = JG.watch_score
        with mock.patch.object(JG, "watch_score", side_effect=lambda t, c="", s=None, runs=1: orig(t, c, s, runs) if runs > 1 else next(seq2)):
            w = JG.watch_score("x", "", None, 3)
        self.assertEqual((w["point"], w["reason"]), (3.0, "r"))

    def test_forced_flag_in_prompt(self):
        from motto_studio import judge as JG
        q, keys, flags = JG._score_prompt("x")
        self.assertIn("取って付けた", flags)


class TestCardMarks(unittest.TestCase):
    def test_faithful_and_adapt_lines(self):
        import tempfile
        from pathlib import Path
        from motto_studio import rulepack as RP
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "c.md"
            f.write_text("- 共通\n- 原作どおり〔忠実だけ〕\n- 核抽出〔核抽出だけ〕\n- 原作外の行〔原作外〕\n", encoding="utf-8")
            self.assertEqual(RP.card_text(f, original=True).split("\n"), ["- 共通", "- 原作どおり"])
            self.assertEqual(RP.card_text(f, original=True, adapted=True).split("\n"), ["- 共通", "- 核抽出"])
            self.assertEqual(RP.card_text(f).split("\n"), ["- 共通", "- 原作外の行"])

    def test_real_cards_split(self):
        from motto_studio import rulepack as RP
        card = RP.SCRIPT_DIR / "原作.md"                               # 核抽出の決まりは脚本段階の原作カードだけ（〜：制作段階は書いた脚本を写すだけ）
        a, b = RP.card_text(card, True), RP.card_text(card, True, True)
        self.assertNotIn("核抽出の改編", a)
        self.assertIn("核抽出の改編", b)
        self.assertNotIn("〔", "".join(x for x in b.split("\n") if "忠実だけ" in x or "核抽出だけ" in x))
        prod = RP.PROD_DIR / "原作.md"
        self.assertEqual(RP.card_text(prod, True), RP.card_text(prod, True, True))   # 制作の原作カードは忠実・核抽出で同じ


if __name__ == "__main__":
    unittest.main()
