"""FW の作品は、作る流れの言語モデルの仕事をすべて FW の段と会話の設定（chat）で行う"""
import json
import re
import unittest
from unittest import mock

from motto_studio import framework as FW
from motto_studio import project as P
from motto_studio import server as S
from tests import test_framework as TF
from tests.fw_fixture import BUILTIN, FID

V71 = BUILTIN                                                            # 直し（X.fix）・BGM の曲の指定・会話の設定（chat）のある元からある版


class Spine71(TF.Autopilot):
    test_runs_to_assets = test_stops_after_failures = None               # 親の試験は固定の版の作品用（ここでは流さない）
    WITH_BUILTIN = True

    def setUp(self):
        super().setUp()
        P.update_fresh("dir1", lambda p: (p["settings"].update(framework=V71), p.pop("bgm_set", None)))

    def run_to_assets(self, call=None):
        with mock.patch.object(FW, "_call", call or (lambda pj, step, prompt: FW.mock_answer(step["id"], prompt, step.get("output")))):
            for _ in range(25):
                S._autopilot_step("dir1")
                if self.assets:
                    break
        pj = P.load("dir1")
        self.assertTrue(self.assets, "素材の画像まで進まなかった：" + " / ".join(x["text"] for x in pj["autopilot"]["log"][-5:]))
        return pj

    def test_bgm_specs_from_design_step(self):
        """BGM の 16 曲の指定は設計の段（A）の答えから（judge に頼まない）"""
        from motto_studio import music as MU
        with mock.patch.object(MU, "write_specs", lambda *a, **k: self.fail("BGM の曲の指定を一般の言語モデルに頼んだ")):
            pj = self.run_to_assets()
        tracks = (pj.get("bgm_set") or {}).get("tracks") or {}
        self.assertEqual(len(tracks), len(MU.ROLES), pj.get("bgm_set"))
        self.assertTrue(all(t.get("prompt") or t.get("prompt_en") or t.get("desc") or len(t) > 1 for t in tracks.values()))

    def test_prompt_errors_redone_by_v2(self):
        """生成プロンプトの段の答えに直せる誤り（セリフの行の数が脚本と合わない）→ そのビートだけ V2 にもう一度頼む"""
        calls = []

        def call(pj, step, prompt):
            ans = FW.mock_answer(step["id"], prompt, step.get("output"))
            if step.get("output") == "prompts":
                calls.append(prompt)
                if len(calls) == 1:
                    return ans.replace("Sound: wind.\n", 'Dialogue: @taro says "Take it."\nSound: wind.\n', 1)   # 1 本目のビートだけセリフの行が 1 本（脚本は 2 本）
            return ans
        pj = self.run_to_assets(call)
        self.assertEqual(len(calls), 2, "やり直しが 1 回だけ流れる")
        self.assertIn("【今回書き直すビート】", calls[1])
        self.assertIn("セリフ行が 1 本", calls[1])
        first = next(c for c in pj["cuts"] if c["episode"] == "ep1")
        self.assertNotIn("Dialogue:", first["prompt_en"])

    def test_acting_kanji_reading_redone_by_fill(self):
        """読みに漢字が残る行は、その行だけ演技の欄の段にもう一度頼む"""
        calls = []

        def call(pj, step, prompt):
            ans = FW.mock_answer(step["id"], prompt, step.get("output"))
            if step.get("output") == "acting":
                calls.append(prompt)
                if len(calls) == 1:
                    arr = json.loads(ans)
                    arr[0]["speech"] = "箕輪です。"
                    return json.dumps(arr, ensure_ascii=False)
            return ans
        pj = self.run_to_assets(call)
        self.assertEqual(len(calls), 2)
        self.assertIn("【今回書き直す行】", calls[1])
        speech = [ln.get("speech") for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln["kind"] == "line"]
        self.assertFalse([s for s in speech if re.search(r"[一-龥]", s or "")], speech)

    def test_acting_unreadable_listener_redone_by_fill(self):
        """話す相手に 2 人の名前の並びが入った行は、その行だけ演技の欄の段にもう一度頼む（たけくらべ：相手が消えて生成の前に止まった）"""
        calls = []

        def call(pj, step, prompt):
            ans = FW.mock_answer(step["id"], prompt, step.get("output"))
            if step.get("output") == "acting":
                calls.append(prompt)
                if len(calls) == 1:
                    arr = json.loads(ans)
                    arr[0]["to"] = "山田太郎、佐藤花子"
                    return json.dumps(arr, ensure_ascii=False)
            return ans
        pj = self.run_to_assets(call)
        self.assertEqual(len(calls), 2)
        self.assertIn("が読めません", calls[1])
        tos = [ln.get("to") for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln["kind"] == "line" and ln.get("char") != P.NARRATOR]
        self.assertFalse([t for t in tos if P.to_kind(pj, t)[0] in ("none", "unknown")], tos)

    def test_offscreen_speaker_gets_voice_mark(self):
        """映る: にいない人のセリフは画面の外の声（via 声）。話す人を映すように絵を変えない"""
        v1 = FW.mock_answer("V1", "", "beats").replace("映る：佐藤花子｜断る", "映る：山田太郎｜断る")
        pj = self.run_to_assets(lambda pj, step, prompt: v1 if step.get("output") == "beats" else FW.mock_answer(step["id"], prompt, step.get("output")))
        ln = next(ln for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln.get("text") == "無理よ。")
        self.assertEqual(ln.get("via"), "声")
        cut = next(c for c in pj["cuts"] if c["episode"] == "ep1")
        self.assertFalse([e for e in FW.gen_errors(pj, {cut["n"]}).get(cut["n"], []) if "characters" in e])

    def test_chat_uses_framework_rules_and_model(self):
        """画面の会話は FW の会話の指示書と段の依頼文・FW のモデル（chat.model）で"""
        from motto_studio import assist as A
        pj = self.run_to_assets()
        ch = FW.chat_of(pj)
        self.assertEqual(ch["model"], FW.get(V71)["chat"]["model"])
        sp = A.system_prompt("dir1")
        self.assertIn(ch["text"].strip().splitlines()[0], sp)
        self.assertIn(FW.chat_rules(pj)[:300], sp)                                         # ビート表・演技の欄・生成プロンプトの段の依頼文

    def test_framework_without_chat_returns_empty(self):
        P.update_fresh("dir1", lambda p: p["settings"].update(framework=FID))   # 会話の設定（chat）の無い版
        self.assertEqual(FW.chat_of(P.load("dir1")), {})
        P.update_fresh("dir1", lambda p: p["settings"].pop("framework"))
        self.assertIsNone(FW.chat_of(P.load("dir1")))

    def test_asset_fix_uses_x_fix(self):
        pj = self.run_to_assets()
        d = FW.get(V71)
        self.assertIn("【直す素材】", FW.asset_fix_text(pj, d, "【直す素材】人物「山田太郎」\n【いまの頭の文】…"))
        with self.assertRaises(ValueError):
            FW.run_asset_fix(pj, "x", FW.get(FID))                     # 直しの依頼文の無い FW は止める

    def stopped_beat(self, error):
        """第 1 話のビート 1 を、一括生成の「修正待ち」にした作品 → (作品, ビートの番号, カットの id)"""
        pj = self.run_to_assets()
        c = next(c for c in pj["cuts"] if c["episode"] == "ep1")

        def _f(p):
            cc = next(x for x in p["cuts"] if x["id"] == c["id"])
            cc["prompt_en"] = cc["prompt_en"].replace("Sound: wind.", 'Dialogue: @taro says "Take it."\nSound: wind.', 1)
            p["unattended"] = {"cuts": {str(c["n"]): {"cid": c["id"], "status": "fixing", "error": error, "sent_at": 1, "attempts": 1}}, "log": []}
        P.update_fresh("dir1", _f)
        return P.load("dir1"), c["n"], c["id"]

    def test_stopped_beat_fixed_by_framework_steps(self):
        """生成の前の点検で止まったビートは、一般のアシストでなく FW の生成プロンプトの段で直して作り直しへ（第 2 話ビート 21 の形）"""
        pj, n, cid = self.stopped_beat("検証エラー：セリフ行の数")
        real = FW.gen_errors
        no_img = lambda pj, ns=None: {k: es for k, es in ((k, [e for e in v if "画像がまだありません" not in e]) for k, v in real(pj, ns).items()) if es}   # 試しの作品は素材の画像が無い
        with mock.patch.object(FW, "gen_errors", no_img):
            self.assertTrue(FW.gen_errors(pj, {n}).get(n))
            S._fw_fix_run("dir1", cid, n, "check", {})
            pj = P.load("dir1")
            st = pj["unattended"]["cuts"][str(n)]
            self.assertEqual((st["verdict"]["result"], st["verdict"]["fw"]), ("retry", "check"), st)
            self.assertFalse(FW.gen_errors(pj, {n}).get(n))
        self.assertTrue(list((FW.work_dir("dir1", "ep1") / "review").glob("V2_redo_b*_prompt.md")))

    def test_refused_beat_goes_to_prompt_fix(self):
        pj, n, cid = self.stopped_beat("ブロック：sexual")
        sent = []
        with mock.patch.object(FW, "_llm", lambda pj, step, prompt, images=None: sent.append(prompt) or "変えない：試し"):
            S._fw_fix_run("dir1", cid, n, "refused", {"error": "ブロック：sexual"})
        self.assertIn("【動画モデルに断られた文】\nブロック：sexual", sent[0])
        self.assertEqual(P.load("dir1")["unattended"]["cuts"][str(n)]["verdict"]["fw"], "refused")

    def test_unfixable_error_gives_up(self):
        """FW の段で直せない誤りは、止めて知らせる（あきらめにして理由を残す）"""
        pj, n, cid = self.stopped_beat("検証エラー")
        with mock.patch.object(FW, "gen_errors", lambda pj, ns=None: {n: [f"カット {n}: 秒数 99 が範囲外です（3〜30 秒）"]}):
            S._fw_fix_run("dir1", cid, n, "check", {})
        st = P.load("dir1")["unattended"]["cuts"][str(n)]
        self.assertEqual(st["status"], "gave_up")
        self.assertIn("FW の段では直せない誤り", st["reason"])

    def test_moved_framework_follows(self):
        """作っている作品を新しい版へ移す決まり（P.FW_MOVED）：古い版の作品は、読むと新しい版になる"""
        with mock.patch.dict(P.FW_MOVED, {FID: V71}):
            P.update_fresh("dir1", lambda p: p["settings"].update(framework=FID))
            self.assertEqual(P.load("dir1")["settings"]["framework"], V71)


class Review(unittest.TestCase):
    def items(self, **found):
        return {k: {"found": k in found, "time": found.get(k), "note": ""} for k in FW.REVIEW_KEYS}

    def test_head_asset_without_trim_point_is_retry(self):
        """切る位置が無い頭の素材は、切らずに作り直し（float(None) で審査の段が落ちていた）"""
        self.assertEqual(FW.review_decision(self.items(head_asset=None))["result"], "retry")
        self.assertEqual(FW.review_decision(self.items(head_asset=None), 1.2)["result"], "trim")

    def test_refused_reason_header(self):
        pj = {"slug": "x", "settings": {"framework": V71}, "episodes": [{"id": "ep1", "n": 1, "scenes": []}],
              "cuts": [{"n": 1, "episode": "ep1", "seconds": 5, "prompt_en": "[Shot 1 · 0-5s · x]\nOn screen: @a\nbody"}], "assets": {}}
        d = FW.get(V71)
        with mock.patch.object(P, "get_cut", lambda pj, n: pj["cuts"][0]), mock.patch.object(FW, "ids_text", lambda *a: ""), mock.patch.object(P, "beat_label", lambda *a: "ビート 1"):
            t = FW.fix_prompt_text(pj, d, 1, None, refused="sexual content")
            self.assertIn("【動画モデルに断られた文】\nsexual content", t)
            self.assertNotIn("\n\n【審査で見つかった所】\n", t)
            t = FW.fix_prompt_text(pj, d, 1, self.items(face=None))
            self.assertIn("\n\n【審査で見つかった所】\n", t)


class Spec(unittest.TestCase):
    def test_v71_carries_new_sockets(self):
        d = FW.get(V71)
        self.assertTrue(next(s for s in d["steps"] if s["id"] == "A").get("bgm"))
        self.assertTrue(next(s for s in d["steps"] if s["id"] == "X").get("fix"))
        self.assertIn("X.fix", d["templates"])
        self.assertIn("chat", d["templates"])
        self.assertTrue(all((s.get("model") or {}).get("provider") in ("openai", "anthropic") and s["model"].get("effort") == "medium" for s in d["steps"]))
        self.assertEqual(FW.check(json.loads((FW._dir(V71) / "framework.json").read_text(encoding="utf-8")), d["templates"]), [])


if __name__ == "__main__":
    unittest.main()
