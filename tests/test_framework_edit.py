"""フレームワークの編集表（受け口 edit）と編集の設定（framework.json の edit）。道具は Motto Studio にあり、その扱い方を FW で調整する。
確かめること：①編集表が遷移・時間の文字・回想・人物紹介・BGM の区間に入る ②書かなかった所は今の自動のまま ③流し直すと前の編集表の分が外れる
④人が選んだ BGM は変えない ⑤設定の字幕の見た目は既定だけ（画面で変えた物が優先） ⑥規格に合わない設定は固めない ⑦途中で止まった BGM のそろいを見つける"""
import json
import unittest
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import framework as FW  # noqa: E402
from motto_studio import music as MU  # noqa: E402
from motto_studio import shot as SH  # noqa: E402
from motto_studio import transitions as TR  # noqa: E402
from tests.fw_fixture import BUILTIN  # noqa: E402

DRAFT = FW.ROOT / BUILTIN                                               # 編集の段（受け口 edit）と編集の設定のある元からある版


def dry():
    j, tpls = FW._read_dir(DRAFT)
    res, pj, ep = FW._dry(j, tpls)
    return dict(j, templates=tpls), res, pj, ep


def cuts_of(pj, ep):
    return MU.beats_of(pj, ep["id"])


class EditTable(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_edit_reaches_every_tool(self):
        d, res, pj, ep = dry()
        self.assertTrue(res["edit"])
        cuts = cuts_of(pj, ep)
        self.assertEqual(TR.plan(ep, cuts)[2], "編集表：一瞬の暗転")          # 試しの答え：場面 2 の頭に dip（場面 2 は 3 本目のビートから）
        self.assertEqual(TR.KIND[TR.plan(ep, cuts)[2]], "dip")
        self.assertEqual(TR.time_cards(ep, cuts)[2], "その夜")
        intros = [x for c in cuts for x in FW.P.cut_intros(pj, c)]
        self.assertEqual([(n, t) for _, n, t in intros], [("佐藤花子", "太郎の恋人")])
        bgm = pj["short_bgm"][ep["id"]]
        self.assertEqual((bgm["by"], bgm["vol"]), ("framework", "lowmid"))    # 音量は Spine の設定（edit.bgm_vol）
        self.assertEqual(bgm["auto"]["ranges"][0]["from"], cuts[0]["id"])
        self.assertIn("【使える道具】", FW.build_prompt(pj, d, FW.step_of(d, "E"), ep, outputs={"R": "脚本", "A": "設計"})[0])

    def test_unwritten_parts_stay_automatic(self):
        d, _, pj, ep = dry()
        FW.apply_edit(pj, ep, json.dumps({"scenes": [{"n": 2, "card": ""}]}), d)
        cuts = cuts_of(pj, ep)
        self.assertEqual(ep["scenes"][1]["edit"], {"card": ""})              # 遷移は書いていない → 見出しから決める今の自動
        self.assertIsNone(TR.time_cards(ep, cuts)[2])                        # 空の文字＝出さない
        self.assertEqual([x for c in cuts for x in FW.P.cut_intros(pj, c)], [])   # 流し直すと前の紹介は外れる
        self.assertFalse(TR.memory_flags(ep, cuts)[2])
        FW.apply_edit(pj, ep, json.dumps({"scenes": [{"n": 2, "flashback": True, "transition": "cut"}]}), d)
        self.assertTrue(TR.memory_flags(ep, cuts)[2])
        self.assertIsNone(TR.plan(ep, cuts)[2])                              # cut＝入れない（回想でも白へ溶けない：編集表が優先）

    def test_bad_entries_are_skipped_with_notes(self):
        d, _, pj, ep = dry()
        FW.apply_edit(pj, ep, json.dumps({"scenes": [{"n": 9, "transition": "dip"}, {"n": 2, "transition": "spin"}],
                                          "intros": [{"beat": "1-01", "name": "誰か", "text": "x"}], "bgm": [{"from": "x", "role": "daily"}]}), d)
        notes = FW.state(pj)["eps"][ep["id"]]["edit_notes"]
        self.assertEqual(len(notes), 4)
        self.assertNotIn("edit", ep["scenes"][1])

    def test_intro_on_shot(self):                                        # 紹介はカットの番号で指したカットの頭（ユーザー指摘「紹介のカットのタイミングで出してほしい」）
        d, _, pj, ep = dry()
        cuts = cuts_of(pj, ep)
        cuts[0]["prompt_en"] = "[Shot 1 · 0-3.9s · wide shot · three]\nOn screen: @taro, @hanako\nThey stand.\n\n[Shot 2 · 3.9-6s · chest-up · Hanako]\nOn screen: @hanako\nShe smiles."
        mat = FW.edit_material(pj, d, ep)
        self.assertIn("カット 2（3.9〜6 秒）映る：佐藤花子", mat)
        FW.apply_edit(pj, ep, json.dumps({"intros": [{"beat": MU.beat_label(cuts[0], 0), "shot": 2, "name": "佐藤花子", "text": "太郎の恋人"}]}), d)
        self.assertEqual(FW.P.cut_intros(pj, cuts[0]), [(3.9, "佐藤花子", "太郎の恋人")])
        FW.apply_edit(pj, ep, json.dumps({"intros": [{"beat": MU.beat_label(cuts[0], 0), "shot": 3, "name": "佐藤花子", "text": "x"}]}), d)
        self.assertEqual(FW.P.cut_intros(pj, cuts[0]), [])                    # 無いカット → 付けずに記録（前の紹介は外れる）
        self.assertEqual(len(FW.state(pj)["eps"][ep["id"]]["edit_notes"]), 1)

    def test_redo_intros_only(self):                                    # 人物紹介だけ付け直す：作品の FW の一番新しい版で、遷移・BGM は変えない
        _, _, pj, ep = dry()
        pj["slug"] = "fw_intro_redo"
        pj.setdefault("settings", {})["framework"] = "spine-terra_v9.3"
        latest = FW.latest_package("spine-terra")[0]
        self.assertEqual(FW.intro_framework(pj)["id"], latest)                 # 前の版で作った作品も、今の版の決まりで
        cuts = cuts_of(pj, ep)
        cuts[0]["prompt_en"] = "[Shot 1 · 0-3s · wide shot · two]\nOn screen: @taro, @hanako\nThey stand.\n\n[Shot 2 · 3-6s · chest-up · Hanako]\nOn screen: @hanako\nShe smiles."
        edit0, bgm0 = json.dumps(ep["scenes"][1].get("edit"), sort_keys=True), json.dumps(pj.get("short_bgm"), sort_keys=True)
        FW.P.save(pj)
        ans = json.dumps({"scenes": [{"n": 2, "transition": "black"}], "bgm": [{"from": "1", "role": "sad"}],
                          "intros": [{"beat": MU.beat_label(cuts[0], 0), "shot": 2, "name": "佐藤花子", "text": "太郎の恋人"}]})
        with mock.patch.object(FW, "_call", return_value=ans) as call, mock.patch.object(FW, "output", return_value="（前の段の結果）"):
            self.assertEqual(FW.redo_intros(pj["slug"], ep["id"]), [])
        self.assertIn("カット 2（3〜6 秒）映る：佐藤花子", call.call_args[0][2])   # 送る文にカット割りが入る
        pj2 = FW.P.load(pj["slug"])
        ep2 = next(e for e in pj2["episodes"] if e["id"] == ep["id"])
        c0 = cuts_of(pj2, ep2)[0]
        self.assertEqual(FW.P.cut_intros(pj2, c0), [(3.0, "佐藤花子", "太郎の恋人")])
        self.assertEqual(json.dumps(ep2["scenes"][1].get("edit"), sort_keys=True), edit0)   # 遷移は変えない
        self.assertEqual(json.dumps(pj2.get("short_bgm"), sort_keys=True), bgm0)         # BGM も変えない
        with mock.patch.object(FW, "_call", return_value="{}"), mock.patch.object(FW, "output", return_value="（前の段の結果）"):
            with self.assertRaises(RuntimeError):
                FW.redo_intros(pj["slug"], ep["id"])                          # 紹介の無い答え：何も変えずに止まる

    def test_intro_snaps_to_real_cut(self):
        self.assertEqual(SH._name_at(10, 13.9, 18, "花子", "x", [10.0, 14.3])[:2], (14.5, 17.3))   # 途中のカット：近くの実際の切り替わりに
        self.assertEqual(SH._name_at(10, 10, 18, "花子", "x", [10.6])[:2], (10.2, 13.0))            # ビートの頭：そろえない
        self.assertEqual(SH._name_at(10, 13.9, 15, "花子", "x", [12.0])[:2], (14.1, 15))            # 遠い切り替わりは見ない・クリップの終わりで切る

    def test_human_bgm_is_kept(self):
        d, _, pj, ep = dry()
        pj["short_bgm"][ep["id"]] = {"rel": "up/mine.mp3", "vol": "high"}     # 人が画面で選んだ曲
        FW.apply_edit(pj, ep, json.dumps({"bgm": [{"from": MU.beat_label(cuts_of(pj, ep)[0], 0), "role": "sad"}]}), d)
        self.assertEqual(pj["short_bgm"][ep["id"]], {"rel": "up/mine.mp3", "vol": "high"})

    def test_allowed_transitions(self):
        d, _, pj, ep = dry()
        d = dict(d, edit={"transitions": ["dip"]})
        self.assertEqual(FW.edit_kinds(d), ["cut", "dip"])
        FW.apply_edit(pj, ep, json.dumps({"scenes": [{"n": 2, "transition": "zoom"}]}), d)
        self.assertNotIn("edit", ep["scenes"][1])

    def test_sub_style_setting_is_only_the_default(self):
        _, _, pj, _ = dry()
        pj["slug"] = "fw_dry"
        pj.setdefault("settings", {})["aspect_ratio"] = "16:9"                # 横の作品：フレームワークの設定は既定、画面で変えた物が優先
        with mock.patch.object(FW, "edit_settings", return_value={"sub_style": {"wide": {"size": 9, "pos": 80}, "tall": {"size": 12, "pos": 30}}}):
            self.assertEqual((SH.sub_style(pj)["size"], SH.sub_style(pj)["pos"]), (9, 80))
            pj["sub_style"] = {"size": 12}                                   # 画面で変えた物が優先
            self.assertEqual((SH.sub_style(pj)["size"], SH.sub_style(pj)["pos"]), (12, 80))
            pj["settings"]["aspect_ratio"] = "9:16"                           # 縦の作品は固定：フレームワークの設定も画面の値も効かない
            self.assertEqual((SH.sub_style(pj)["size"], SH.sub_style(pj)["pos"]), (SH.SUB_FIXED_TALL["size"], SH.SUB_FIXED_TALL["pos"]))

    def test_check_rejects_bad_settings(self):
        j, tpls = FW._read_dir(DRAFT)
        self.assertEqual(FW.check(j, tpls), [])
        bad = FW.check(dict(j, edit={"bgm_vol": "loud", "transitions": ["spin"], "sub_style": {"tall": {"size": 99}}, "x": 1}), tpls)
        self.assertEqual(len(bad), 4)

    def test_interrupted_bgm_set(self):
        pj = {"slug": "bgm_stop", "bgm_set": {"status": "generating"}}
        self.assertTrue(MU.interrupted(pj))
        with mock.patch.object(MU, "working", return_value=True):            # このサーバーで作っている最中なら止まっていない
            self.assertFalse(MU.interrupted(pj))
        self.assertFalse(MU.interrupted({"slug": "x", "bgm_set": {"status": "ready"}}))
        self.assertFalse(MU.interrupted({"slug": "x"}))


if __name__ == "__main__":
    unittest.main()
