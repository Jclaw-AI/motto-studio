"""画像の文を FW が決める。
確かめること：①受け口 assets の image_prompt_en を保存し、作品のスタイルの文を続けて 1 段落で送る
②画面で見た目を直すと image_prompt_en が外れる ③規格に合わない image は固められない"""
import unittest

from motto_studio import framework as FW
from motto_studio import images as IM
from motto_studio import project as P

CAP = "The image is a bright studio character reference photograph of a young woman."


def project(fw="spine-terra_v11.1", art="star"):
    pj = FW.test_project("img", engine="seedance")                       # 試しの作品（保存しない）
    pj["settings"]["framework"] = fw
    pj["style"]["art_style"] = art
    return pj


class FrameworkImageTest(unittest.TestCase):
    def test_location_extras_reach_image_prompt(self):
        pj = project()
        FW.apply_assets(pj, pj["episodes"][0], {"locations": [{"id": "hall", "name_ja": "集会の広間", "description_en": "A wide assembly hall.",
                                                             "extras_ja": "制服の生徒が数十人、列を作って立っている", "extras_en": "dozens of students in school uniforms standing in rows"},
                                                            {"id": "room", "name_ja": "寝室", "description_en": "A quiet bedroom."}]})
        hall, room = P.find_asset(pj, "hall")[1], P.find_asset(pj, "room")[1]
        self.assertEqual(hall["extras_en"], "dozens of students in school uniforms standing in rows")   # 舞台の背景の人（FW の表が書いたとき）
        self.assertIn("as this place normally has them: dozens of students", IM.asset_prompt(pj, "locations", hall))   # 舞台の画像に背景の人が入る
        self.assertEqual(room["extras_en"], "")                                # 書かなければ今までどおり誰もいない
        FW.apply_assets(pj, pj["episodes"][0], {"props": [{"id": "class_sign", "name_ja": "クラスの札", "description_en": "A Japanese school-class placard.", "shows_en": "Japanese text only: 「三年八組」"}]})
        sign = P.find_asset(pj, "class_sign")[1]
        self.assertEqual(sign["shows_en"], "Japanese text only: 「三年八組」")   # 物に映る字（FW の表が書いたとき。それまでは捨てていた）
        self.assertIn("「三年八組」", IM.asset_prompt(pj, "props", sign))       # 素材の画像に、そのとおりの字が入る
        self.assertIn("No people", IM.asset_prompt(pj, "locations", room))

    def test_caption_saved_and_sent_as_is(self):
        pj = project()
        ep = pj["episodes"][0]
        FW.apply_assets(pj, ep, {"characters": [{"id": "mio", "name_ja": "澪", "description_en": "A Japanese woman.", "image_prompt_en": CAP,
                                                 "looks": [{"look": "coat", "name_ja": "澪（コート）", "description_en": "In a coat.", "image_prompt_en": CAP + " Coat."}]}]})
        a = P.find_asset(pj, "mio")[1]
        head = IM.presets.sheet_style("star", "characters")
        self.assertEqual(IM.asset_prompt(pj, "characters", a), CAP + " " + head)   # FW の文のあとに作品のスタイルの文を続けて 1 段落（並べ方・否定文を足さない）
        self.assertEqual(IM.asset_prompt(pj, "characters", P.find_asset(pj, "mio:coat")[1]), CAP + " Coat. " + head)
        self.assertEqual(IM.asset_prompt(pj, "locations", a), CAP + " " + IM.presets.sheet_style("star", "locations"))   # 種類ごとのスタイルの文
        self.assertIn("Subject: A Japanese woman", IM.asset_prompt(pj, "characters", a, subject="A Japanese woman"))   # 断られたあとの直しは今までの形

    def test_style_rules_go_to_design_and_assets_steps(self):
        pj = project()
        d = FW.get("spine-terra_v11.1")
        for st in d["steps"]:
            if st.get("output") in ("episodes", "assets", "beats"):
                ep = None if st.get("scope") == "series" else pj["episodes"][0]
                outs = {s["id"]: "x" for s in d["steps"]}
                text = FW.build_prompt(pj, d, st, ep, outputs=outs, novel_text="原作")[0]
                self.assertEqual("【画風（作品のスタイル" in text, st["output"] != "beats", st["id"])   # 人物の見た目の段と画像の文の段だけ
                if st["output"] != "beats":
                    self.assertIn('name="スター"', text)                          # スターのカードが入る

    def test_editing_look_drops_caption(self):
        pj = project()
        FW.apply_assets(pj, pj["episodes"][0], {"characters": [{"id": "mio", "name_ja": "澪", "description_en": "A Japanese woman.", "image_prompt_en": CAP}]})
        P.update_fields(pj, {"assets": {"characters": [{"id": "mio", "description_en": "A Japanese woman."}]}})   # 同じ文：外さない
        self.assertEqual(P.find_asset(pj, "mio")[1].get("image_prompt_en"), CAP)
        P.update_fields(pj, {"assets": {"characters": [{"id": "mio", "description_en": "A tall Japanese woman."}]}})
        self.assertIsNone(P.find_asset(pj, "mio")[1].get("image_prompt_en"))

    def test_check_rejects_unknown_image_model(self):
        d = dict(FW.get("spine-terra_v11.1"))
        self.assertFalse([b for b in FW.check(d, d["templates"]) if "画像のモデル" in b])
        d["image"] = {"model": "fal:flux"}
        self.assertTrue([b for b in FW.check(d, d["templates"]) if "画像のモデル" in b])

    def test_spine_v81_allows_star_only(self):
        pj = project()
        self.assertEqual(FW.styles_of(pj), ["star"])
        with self.assertRaises(ValueError):
            P.update_fields(pj, {"style": {"art_style": "anime"}})             # スター以外は断る
        self.assertEqual(pj["style"]["art_style"], "star")
        d = dict(FW.get("spine-terra_v11.1"))
        d["styles"] = ["no_such_style"]
        self.assertTrue([b for b in FW.check(d, d["templates"]) if "選べる画風" in b])


if __name__ == "__main__":
    unittest.main()
