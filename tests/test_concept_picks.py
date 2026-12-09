"""構想をタップで選ぶ版（framework.json の picks）。
確かめること：①picks の読み方（名前だけ・補足つき・形の合わない物）②選んだ物から構想の文を作る ③選び方が合わないときは止める ④picks の無い版は今までどおり"""
import unittest

from motto_studio import framework as FW

PK = {"picks": {"genres": [{"name": "スカッと", "note": "見下された人の逆転"}, "家族", {"name": "やり直し"}, {"name": ""}, "家族"],
                "targets": ["全年代", {"name": "大人", "note": "30〜40 代"}]}}


class PicksTest(unittest.TestCase):
    def test_reads_names_and_notes(self):
        pk = FW.picks_of(PK)
        self.assertEqual([g["name"] for g in pk["genres"]], ["スカッと", "家族", "やり直し"])   # 空と重なりは落とす
        self.assertEqual(pk["genres"][0]["note"], "見下された人の逆転")
        self.assertEqual([t["name"] for t in pk["targets"]], ["全年代", "大人"])
        self.assertEqual(pk["max"], FW.PICK_GENRES_MAX)

    def test_no_picks_means_free_text(self):
        for d in ({}, {"picks": None}, {"picks": []}, {"picks": {"genres": []}}, {"picks": {"targets": ["大人"]}}):
            self.assertIsNone(FW.picks_of(d))
        self.assertIsNone(FW.picks_of(FW.get("spine-terra_v10.5")))                  # 今ある版は構想の文のまま

    def test_max_is_capped(self):
        self.assertEqual(FW.picks_of({"picks": {"genres": ["a", "b", "c"], "genres_max": 1}})["max"], 1)
        self.assertEqual(FW.picks_of({"picks": {"genres": ["a", "b", "c"], "genres_max": 9}})["max"], FW.PICK_GENRES_MAX)
        self.assertEqual(FW.picks_of({"picks": {"genres": ["a"]}})["max"], 1)

    def test_concept_text(self):
        pk = FW.picks_of(PK)
        text, genres, target = FW.concept_from_picks(pk, ["家族", "スカッと"], "大人")
        self.assertEqual(text, "ジャンル：家族 ＋ スカッと（見下された人の逆転）\nターゲット：大人（30〜40 代）")
        self.assertEqual((genres, target), (["家族", "スカッと"], "大人"))
        self.assertGreaterEqual(len(text), FW.CONCEPT_MIN)

    def test_no_targets_in_version(self):
        text, genres, target = FW.concept_from_picks(FW.picks_of({"picks": {"genres": ["スカッと"]}}), ["スカッと"], "")
        self.assertEqual((text, target), ("ジャンル：スカッと", ""))

    def test_bad_choice_stops(self):
        pk = FW.picks_of(PK)
        for genres, target in (([], "大人"), (None, "大人"), (["無いジャンル"], "大人"), (["スカッと", "無い"], "大人"),
                               (["スカッと", "家族", "やり直し"], "大人"), (["スカッと"], ""), (["スカッと"], "子ども")):
            with self.assertRaises(ValueError, msg=f"{genres} {target}"):
                FW.concept_from_picks(pk, genres, target)


if __name__ == "__main__":
    unittest.main()
