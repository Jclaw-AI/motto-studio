"""v2：資源の制御面（②モデルの割り当て＝機能 → 供給元 → モデル）"""
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import config as C  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import resources as RS  # noqa: E402


class Resources(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_every_llm_task_and_function_is_listed(self):
        ids = [f["id"] for f in RS.functions()]
        for task in L.TASKS:                                         # llm.TASKS に足した機能は自動で割り当てに出る
            self.assertIn("llm:" + task, ids)
        for f in RS.FUNCTIONS:
            self.assertIn(f["id"], ids)
        self.assertEqual(set(RS.listing()["providers"]), set(RS.KINDS))

    def test_llm_assign_by_account_then_reset(self):
        acc = L.save_account("openai", "自分の GPT", key="sk-test-0000", base_url="https://example.test/v1")
        aid = acc["id"] if isinstance(acc, dict) else acc
        self.assertIn(aid, [p["id"] for p in RS.providers("llm")])
        RS.assign("llm:judge.critique", aid, "gpt-x", extra={"effort": "low"})
        r = L.route("judge.critique")
        self.assertEqual((r["provider"], r["account"], r["model"], r["effort"]), ("openai", aid, "gpt-x", "low"))
        self.assertEqual(RS.assigned("llm:judge.critique")["provider"], aid)
        RS.assign("llm:judge.critique", None)
        self.assertNotEqual(L.route("judge.critique")["source"], "task")

    def test_image_provider_and_model(self):
        from motto_studio import llm as L
        a = L.save_account("openai", "img", key="sk-test-images-0001")
        RS.assign("image.generate", "openai", "gpt-image-1.5", extra={"account": a["id"]})
        self.assertEqual((C.get("image.engine"), C.get("image.openai_model"), C.get("image.openai_account")), ("openai", "gpt-image-1.5", a["id"]))
        from motto_studio import images as IM
        self.assertEqual(IM.image_model_key({"slug": "x", "settings": {}}), "openai:gpt-image-1.5")   # 作品の種類によらず選んだもの
        with self.assertRaises(ValueError):
            RS.assign("image.generate", "fal", "seedream5")                # 画像は OpenAI 互換の Images API だけ
        from motto_studio import pricing as PR
        self.assertTrue(set(PR.current_image_keys()) <= {x["key"] for x in PR.catalog()["image"] if x["in_use"]})

    def test_measure_can_be_turned_off(self):
        RS.assign("measure.objective", "off")
        self.assertEqual(RS.assigned("measure.objective")["provider"], "off")
        with self.assertRaises(ValueError):
            RS.assign("measure.objective", "elsewhere")

    def test_video_assign_takes_effect_without_restart(self):
        from motto_studio import infra as INF
        from motto_studio import models as M
        RS.assign("video.generate", items=[{"model": "kling30"}, {"model": "seedance20fast"}])
        INF.apply_runtime()
        self.assertEqual(M.ENABLED_VIDEO_MODELS[0], "kling30")
        self.assertEqual([x["model"] for x in RS.assigned("video.generate")["items"]], ["kling30", "seedance20fast"])

    def test_video_rejects_models_of_providers_not_added(self):
        with self.assertRaises(ValueError):
            RS.assign("video.generate", items=[{"model": "veo31"}])


if __name__ == "__main__":
    unittest.main()


class FrameworkView(unittest.TestCase):
    """②の「表示」でフレームワークを選んだとき：段ごとに、流す所と同じ送り先・モデル"""
    def setUp(self):
        fresh_dir()

    def test_steps_follow_assignment_unless_framework_sets_model(self):
        from motto_studio import framework as FW
        fid = FW.list_frameworks()[0]["id"]
        d = FW.get(fid)
        from motto_studio import llm as L
        a = L.save_account("anthropic", "an", key="sk-ant-test-0001")
        RS.assign("llm:assist.script", a["id"], "claude-x", extra={"effort": "low"})
        v = RS.listing(fw=fid)
        self.assertIn(fid, [f["id"] for f in v["frameworks"]])
        steps = {s["id"]: s for s in v["fw"]["steps"]}
        chat = steps.pop("chat", None)                                 # 画面の会話（段の後ろ。FW が chat を持つときだけ）
        self.assertEqual(list(steps), [s["id"] for s in d["steps"]])   # 段の順のまま
        self.assertEqual(bool(chat), bool((d.get("chat") or {}).get("model")))
        if chat:
            self.assertEqual((chat["function"], chat["by_fw"], chat["assigned"]["model"]), ("llm:assist.chat", True, d["chat"]["model"]["model"]))
        for st in d["steps"]:
            route, model = FW.step_route(d, st)
            got = steps[st["id"]]
            self.assertEqual(got["function"], "llm:" + route)
            if model and model.get("provider"):                      # 段が決めた送り先とモデルが割り当てより優先
                self.assertTrue(got["by_fw"])
                self.assertEqual((got["assigned"]["provider"], got["assigned"]["model"]), (model["provider"], model["model"]))
            else:
                self.assertFalse(got["by_fw"])
                self.assertEqual(got["assigned"]["model"], RS.assigned("llm:" + route)["model"])
        if "QF" in steps and "V2" in steps:                          # 点検の段は生成プロンプトの段と同じ
            self.assertEqual((steps["QF"]["function"], steps["QF"]["assigned"]["model"]), (steps["V2"]["function"], steps["V2"]["assigned"]["model"]))
        free = [s for s in steps.values() if not s["by_fw"] and s["function"] == "llm:assist.script"]
        for s in free:                                               # 段が決めていなければ割り当ての値
            self.assertEqual(s["assigned"]["model"], "claude-x")

    def test_uses_split_what_framework_projects_run(self):
        """表示で選んだフレームワークの作品で、割り当てを 使う・作品の外・使わない に分ける"""
        from motto_studio import framework as FW
        for f in FW.list_frameworks():
            v = RS.listing(fw=f["id"])["fw"]
            u = v["uses"]
            self.assertEqual(set(u), {x["id"] for x in RS.functions()})    # どの割り当ても 1 つの組に入る
            for s in v["steps"]:                                          # 段が読む割り当ては「使う」
                if not s["by_fw"]:
                    self.assertEqual(u[s["function"]]["group"], "also")
            for fid in ("image.generate", "video.generate"):
                self.assertEqual(u[fid]["group"], "also")
            self.assertEqual(u["llm:judge.triage"]["group"], "outside")      # 原作ライブラリの簡易審査は作品の外
            self.assertIn(u["llm:judge"]["group"], ("also", "outside"))     # 工場の点数は作品の外（段が読む FW では「使う」）
            for fid in ("llm:assist.chat", "llm:assist.prompt", "llm:assist.review", "llm:image.fix"):   # 会話・書き足し・確認・素材の文の直しは FW が受け持つ
                self.assertNotEqual(u[fid]["group"], "also")
            if all(s["by_fw"] for s in v["steps"]):                       # 段がどれもモデルを決めている（Spine）：いつもの流れの審査は使わない
                self.assertEqual(u["llm:judge.critique"]["group"], "unused")
                self.assertEqual(u["llm:assist.prep"]["group"], "unused")

    def test_unknown_framework_is_standard_flow(self):
        self.assertIsNone(RS.listing(fw="no-such-fw")["fw"])
        self.assertIsNone(RS.listing()["fw"])
