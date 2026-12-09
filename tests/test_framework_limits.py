"""FW が本体の値と送る文の足し物を決める欄（limits・render・review・bgm・edit の字数・image・chat.base・差し込み）。
欄を書かない FW は、今の値をそのまま書いた FW と送る文が 1 字も変わらないことも確かめる"""
import copy
import json
import unittest

from motto_studio import framework as FW
from motto_studio import models as M
from motto_studio import project as P
from motto_studio import prompts as PR

NOVEL = "題\n\n第一章　はじまり\n　一章の本文。\n\n第二章　つづき\n　二章の本文。\n\n第十一章　おわり\n　十一章の本文。\n"


def spine_id():
    return [x["id"] for x in FW.list_frameworks() if not x["no_default"]][0]   # 既定の FW（Spine の今の版）


def golden(did, engine="h3", fw=None, sent=None):
    """固めた版を試しの作品に通しで流した作品（段の答えは mock_answer）。fw＝framework.json に足す欄（_fw_draft で差し込む）、sent＝段ごとの送る文を入れる dict"""
    d = FW.get(did)
    pj, outs, ep = FW.test_project("golden", engine=engine), {}, None
    pj["settings"]["length_free"] = True
    if fw:
        pj["_fw_draft"] = dict(copy.deepcopy(FW._meta(did)[1]), **fw)
    for st in d["steps"]:
        if st.get("scope") == "version":
            continue
        series = st.get("scope") == "series"
        if not series:
            ep = next(e for e in pj["episodes"] if e["n"] == 1)
        prompt, _ = FW.build_prompt(pj, d, st, None if series else ep, outputs=outs, novel_text=NOVEL)
        if sent is not None:
            sent[st.get("output") or st["id"]] = prompt
        outs[st["id"]] = FW.finish_answer(pj, st["id"], None if series else ep, FW.mock_answer(st["id"], prompt, output=st.get("output")), d)
        FW.apply_step(pj, st["id"], None if series else ep["id"], outs[st["id"]], d)
    return pj


def with_fw(pj, **fields):
    """作品に FW の framework.json の中身（Spine の今の版＋書いた欄）を差し込む（適合試験と同じ _fw_draft）"""
    j = copy.deepcopy(FW._meta(spine_id())[1])
    j.update(fields)
    pj = copy.deepcopy(pj)
    pj["_fw_draft"] = j
    return pj


def send(pj, mk, n=1):
    c = next(x for x in pj["cuts"] if x["n"] == n)
    return PR.render_video(pj, c, M.VIDEO_MODELS[mk])[0]


class SpineUnchanged(unittest.TestCase):
    def test_explicit_defaults_same(self):
        """今の値をそのまま書いた FW と、書かない FW の送る文が同じ"""
        pj = golden(spine_id())
        full = with_fw(pj, render=dict(FW.RENDER_DEFAULT), limits={"speech": {"rate": 6, "pad": 0.5}, "max_speakers": 2, "redo_max": 2})
        for mk in M.VIDEO_MODELS:
            for c in pj["cuts"]:
                self.assertEqual(send(pj, mk, c["n"]), send(full, mk, c["n"]), mk)


class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pj = golden(spine_id())

    def test_house_rules_off_keeps_shell(self):
        pj = with_fw(self.pj, render={"house_rules": False})
        fl = send(pj, "seedance20fast")
        self.assertIn(PR.SD_NO_TEXT_MUSIC, fl)                            # 殻：文字なし・BGM なし
        self.assertNotIn(PR.SD_FLASH_CONSTRAINTS, fl)                     # 決まり文句
        self.assertIn(PR.SD_FLASH_CONSTRAINTS, send(self.pj, "seedance20fast"))
        kl = send(pj, "kling30")
        self.assertIn("No subtitles, no background music", kl)
        self.assertNotIn(PR.MOTION_RULE, kl)

    def test_people_count_off(self):
        c = next(x for x in self.pj["cuts"] if x["n"] == 1)
        line = PR.people_count_line(self.pj, c)
        pj = with_fw(self.pj, render={"people_count": False})
        for mk in ("seedance20fast", "kling30"):
            self.assertIn(line, send(self.pj, mk), mk)
            self.assertNotIn(line, send(pj, mk), mk)

    def test_style_text_off(self):
        style = PR._video_style(self.pj)
        pj = with_fw(self.pj, render={"style_text": False})
        for mk in ("seedance20fast", "kling30"):
            self.assertIn(style.rstrip("."), send(self.pj, mk), mk)
            self.assertNotIn(style.rstrip("."), send(pj, mk), mk)

    def test_dialogue_text(self):
        """text：脚本のセリフの文のまま（読みのひらがなにしない）"""
        pj = with_fw(self.pj, render={"dialogue": "text"})
        for mk in ("seedance20fast",):
            self.assertNotIn("受け取ってくれ。", send(self.pj, mk), mk)    # 試しの作品の読みは「はい。」
            self.assertIn("受け取ってくれ", send(pj, mk), mk)

    def test_round_shots_off(self):
        pj = copy.deepcopy(self.pj)
        c = next(x for x in pj["cuts"] if x["n"] == 1)
        c["prompt_en"] = c["prompt_en"].replace("[Shot 1 · 0-5s", "[Shot 1 · 0-2.5s") + "\n\n[Shot 2 · 2.5-6s · close-up / eye level · b]\nOn screen: @taro\nThe camera holds."
        self.assertIn("Shot 1 (0-2s)", send(pj, "seedance20fast"))        # 今：整数秒にそろえる
        self.assertIn("Shot 1 (0-2.5s)", send(with_fw(pj, render={"round_shots": False}), "seedance20fast"))


class Limits(unittest.TestCase):
    def pj(self, **lm):
        pj = FW.test_project("lim")
        pj["settings"]["flow"] = 2
        pj["_fw_draft"] = {"limits": lm}
        return pj

    def test_beat_seconds_clamped_to_model(self):
        e = FW.engine_of(self.pj())                                       # 作品の動画生成モデルの依頼文の種類（beat_seconds のキー）
        hi = M.video_model(self.pj()).max_seconds
        self.assertEqual(P.beat_max_seconds(self.pj()), min(hi, P.SHOT_BEAT_MAX))
        self.assertEqual(P.beat_max_seconds(self.pj(beat_seconds={e: [5, 9]})), 9)
        self.assertEqual(P.beat_max_seconds(self.pj(beat_seconds={e: [5, 60]})), hi)   # モデルの最長より長くしない
        other = "kling" if e != "kling" else "seedance"
        self.assertEqual(P.beat_max_seconds(self.pj(beat_seconds={other: [5, 9]})), min(hi, P.SHOT_BEAT_MAX))   # ほかのモデルの値は使わない
        self.assertEqual(P.beat_min_seconds(self.pj(beat_seconds={e: [5, 9]}), 4), 5)
        self.assertEqual(P.beat_min_seconds(self.pj(beat_seconds={e: [1, 9]}), 4), 4)    # モデルの最短より短くしない
        v = FW.placeholder_values(self.pj(beat_seconds={e: [5, 9]}))
        self.assertEqual((v["BEAT_MIN"], v["BEAT_MAX"]), ("5", "9"))

    def test_episode_and_band(self):
        pj = self.pj(episode_seconds=100, line_band=[1, 1.2])
        pj["settings"].pop("target_seconds", None)
        self.assertEqual(P.length_band(pj), (100.0, 120.0))
        v = FW.placeholder_values(pj)
        self.assertEqual((v["EP_SECONDS"], v["LINE_MIN"], v["LINE_MAX"]), ("100", "100", "120"))
        self.assertEqual(FW.fill_limits(pj, "{LINE_MIN}〜{LINE_MAX} 秒・{N}"), "100〜120 秒・{N}")

    def test_speech(self):
        pj = self.pj(speech={"rate": 4, "pad": 1})
        self.assertEqual((P.speech_cps(pj), P.speech_pad(pj)), (4.0, 1.0))
        line = {"kind": "line", "char": "a", "speech": "あいうえおかきくけこ"}
        self.assertEqual(P.estimate_line_seconds(line, P.speech_cps(pj), P.speech_pad(pj)), 3.5)   # 10 字 ÷ 4 ＋ 1
        self.assertEqual(P.speech_pad(self.pj()), P.SPEECH_PAD)

    def test_max_speakers(self):
        self.assertEqual(FW.limit(self.pj(max_speakers=3), "max_speakers", 2), 3)
        self.assertEqual(FW.limit(self.pj(), "redo_max", FW.REDO_MAX), FW.REDO_MAX)
        self.assertEqual(FW.limit(self.pj(redo_max=0), "redo_max", FW.REDO_MAX), 0)

    def test_cut_values_in_time_beats(self):
        """セリフの無いカットの秒（cut_len）が FW の値になる"""
        table = "## 1 公園｜夜\n### ビート 1\n- カット1｜普通｜引き / eye level｜映る：山田太郎｜x\n  山田太郎が立つ。\n"
        pj = golden(spine_id())
        ep = next(e for e in pj["episodes"] if e["n"] == 1)
        now = FW.time_beats(pj, ep, table)
        pj2 = with_fw(pj, limits={"cut_len": {"普通": 6}, "size_min": {"引き": 1}, "beat_seconds": {FW.engine_of(pj): [4, 15]}})
        got = FW.time_beats(pj2, ep, table)
        self.assertNotEqual(now, got)
        self.assertRegex(got, r"カット1｜0-6(\.0)?秒")


class Review(unittest.TestCase):
    D = {"review": {"keys": {"bg": {"name": "背景", "action": "retry"}, "logo": {"name": "文字", "action": "trim"}, "tone": {"name": "色", "action": "note"}}}}

    def test_keys_and_actions(self):
        self.assertEqual(FW.retry_keys(self.D), ("bg",))
        items = FW.parse_review(json.dumps({k: {"found": k == "tone", "time": None, "note": ""} for k in ("bg", "logo", "tone")}), self.D)
        dec = FW.review_decision(items, None, self.D)
        self.assertEqual(dec["result"], "ok")
        self.assertIn("色", dec["reason"])
        items["logo"]["found"] = True
        self.assertEqual(FW.review_decision(items, 0.5, self.D)["result"], "trim")
        items["bg"]["found"] = True
        self.assertEqual(FW.review_decision(items, 0.5, self.D)["result"], "retry")
        self.assertIn("【審査の項目】", FW.review_items_text(self.D))
        self.assertEqual(FW.review_items_text({}), "")                    # 書かない FW は今の送る文
        self.assertEqual(FW.retry_keys({}), FW.RETRY_KEYS)


class EditBgmImageChat(unittest.TestCase):
    def test_edit_max(self):
        self.assertEqual(FW.edit_max({}, "card_max"), FW.CARD_MAX)
        self.assertEqual(FW.edit_max({"edit": {"card_max": 20, "intro_max": 30}}, "intro_max"), 30)

    def test_bgm_roles(self):
        from motto_studio import music as MU
        pj = FW.test_project("b")
        self.assertEqual(MU.roles_of(pj), list(MU.ROLES))
        pj["_fw_draft"] = {"bgm": {"roles": {"calm": "静か", "tense": "緊張"}}}
        self.assertEqual([k for k, _ in MU.roles_of(pj)], ["calm", "tense"])

    def test_image_style_text(self):
        from motto_studio import images as IM
        pj = FW.test_project("i")
        a = {"id": "x", "image_prompt_en": "A wooden box on a table."}
        self.assertNotEqual(IM.asset_prompt(pj, "props", a), a["image_prompt_en"])
        pj["_fw_draft"] = {"image": {"style_text": False}}
        self.assertEqual(IM.asset_prompt(pj, "props", a), a["image_prompt_en"])

    def test_image_style_card(self):
        on, off = {}, {}
        golden(spine_id(), sent=on)
        golden(spine_id(), fw={"image": {"style_card": False}}, sent=off)
        self.assertIn("【画風（作品のスタイル", on["assets"])
        self.assertNotIn("【画風（作品のスタイル", off["assets"])

    def test_chat_ops(self):
        from motto_studio import assist as A
        full = A.SHOT2_PROD_FILE.read_text(encoding="utf-8")
        ops = A.ops_part(full)
        self.assertIn("## 書き込みの手順", ops)
        self.assertIn("{rulepack}", ops)
        self.assertIn("まとめて読み書きする", ops)
        self.assertNotIn("## 進め方", ops)
        self.assertNotIn("連続性表**（シーンごと", ops)
        self.assertEqual(FW.chat_base({}), "full")
        self.assertEqual(FW.chat_base({"_fw_draft": {"chat": {"base": "ops"}}}), "ops")


class Check(unittest.TestCase):
    def issues(self, **fields):
        d = FW.get(spine_id())
        j = dict(copy.deepcopy(FW._meta(spine_id())[1]), **fields)
        return FW.check(j, d["templates"])

    def test_good(self):
        self.assertEqual(self.issues(limits={"beat_seconds": {"h3": [4, 15]}, "speech": {"rate": 6}}, render={"house_rules": False},
                                     review={"keys": {"a": {"name": "あ", "action": "note"}}}, bgm={"roles": {"calm": "静か"}}), [])

    def test_bad(self):
        for f in ({"limits": {"beat": 1}}, {"limits": {"beat_seconds": {"h3": [10, 4]}}}, {"limits": {"beat_seconds": {"veo": [4, 8]}}},
                  {"limits": {"speech": {"rate": 0}}}, {"limits": {"max_speakers": 1.5}}, {"render": {"house_rules": "no"}},
                  {"render": {"dialogue": "kana"}}, {"review": {"keys": {"a": {"name": "あ", "action": "skip"}}}}, {"bgm": {"roles": {"none": "無し"}}},
                  {"chat": {"base": "lite"}}, {"image": {"style_card": "no"}}, {"edit": {"card_max": 0}}):
            self.assertTrue(self.issues(**f), f)


class Placeholders(unittest.TestCase):
    def test_drama_skills_filled(self):
        """DramaSkills の依頼文の {BEAT_MAX} などが送る文で値になっている（適合試験の作品で）"""
        tpl = (FW.ROOT / "drama-skills_v1.6" / "storyboard.md").read_text(encoding="utf-8")
        self.assertIn("{BEAT_MAX}", tpl)
        pj = FW.test_project("p")
        pj["settings"]["flow"] = 2
        pj["_fw_draft"] = {"limits": {"beat_seconds": {FW.engine_of(pj): [4, 15]}}}
        out = FW.fill_limits(pj, tpl)
        self.assertNotRegex(out, r"\{(BEAT_MIN|BEAT_MAX|LINE_MIN|LINE_MAX|EP_SECONDS)\}")
        self.assertIn("最長 15 秒（最短 4 秒）", out)


if __name__ == "__main__":
    unittest.main()
