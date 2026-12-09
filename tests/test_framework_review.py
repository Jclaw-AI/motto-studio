"""フレームワークの審査の段階：段 Q の答えの読み取りと判定、段 QF の答えの読み取り、版ごとの段は話の段に入らない、頭の素材の混入の終わりを探す"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from motto_studio import framework as FW
from motto_studio import review as RV


def items(**found):
    """found＝{キー: 時刻}（時刻 None も可）。ほかは見つからない"""
    return {k: {"found": k in found, "time": found.get(k), "note": "x" if k in found else ""} for k in FW.REVIEW_KEYS}


class ReviewAnswer(unittest.TestCase):
    def test_parse(self):
        ans = "```json\n" + json.dumps({k: {"found": k == "split", "time": 1.5 if k == "split" else None, "note": ""} for k in FW.REVIEW_KEYS}) + "\n```"
        got = FW.parse_review(ans)
        self.assertTrue(got["split"]["found"])
        self.assertFalse(got["background"]["found"])

    def test_missing_key_is_error(self):
        with self.assertRaises(ValueError):
            FW.parse_review(json.dumps({"background": {"found": False}}))   # 抜けた項目を「見つからない」にしない

    def test_decision(self):
        self.assertEqual(FW.review_decision(items())["result"], "ok")
        for k in FW.RETRY_KEYS:
            self.assertEqual(FW.review_decision(items(**{k: 2.0}))["result"], "retry", k)
        d = FW.review_decision(items(head_asset=0.0), leak_end=0.4)
        self.assertEqual((d["result"], d["trim_at"]), ("trim", 0.4))
        self.assertEqual(FW.review_decision(items(head_asset=0.0, duplicate="0.1"), leak_end=0.77)["result"], "trim")   # 素材の中だけの分身は頭を切れば消える
        self.assertEqual(FW.review_decision(items(head_asset=0.0, duplicate=3.0), leak_end=0.77)["result"], "retry")    # 素材の後ろにもあれば作り直す
        self.assertEqual(FW.review_decision(items(duplicate=0.1), leak_end=0.77)["result"], "retry")                     # 頭の素材が見つかっていなければ切らない


class FixAnswer(unittest.TestCase):
    OLD = "[Shot 1 · 0-3s · MCU · a]\nOn screen: @a\nThe camera holds.\n\n[Shot 2 · 3-6s · CU · b]\nOn screen: @a\nShe looks."

    def test_keep(self):
        self.assertIsNone(FW.parse_fix("変えない：たまたま崩れた", self.OLD))

    def test_rewrite(self):
        new = self.OLD.replace("She looks.", "She lifts her eyes.")
        self.assertEqual(FW.parse_fix("### ビート｜6秒\n" + new, self.OLD), new)

    def test_spans_must_match(self):
        with self.assertRaises(ValueError):
            FW.parse_fix(self.OLD.replace("3-6s", "3-7s"), self.OLD)

    def test_refused_fix_can_reword_voice(self):
        """断られたときは声の説明も見せ、言い換えを受け取る（声の説明が審査に当たると、本文だけ直しても同じ文で断られ続けた）"""
        cut = {"episode": "ep1", "prompt_en": self.OLD, "dialogue": [{"ja": "やめて。", "voice_en": "a slightly strained voice"}, {"ja": "……"}, {"ja": "帰る。", "voice_en": "a low voice"}]}
        self.assertEqual(FW._voices_text(cut), "\n\n【セリフの声の説明】（送るときに、こちらでセリフごとに付ける文）\n1. 「やめて。」：a slightly strained voice\n3. 「帰る。」：a low voice")
        ans = "### ビート｜6秒\n" + self.OLD + "\n\n### 声\n1. a firm, steady voice.\n3. a low voice\n9. x"
        self.assertEqual(FW.parse_fix(ans, self.OLD), self.OLD)                   # 本文は声の欄の手前まで
        self.assertEqual(FW.parse_fix_voices(ans, cut), {1: "a firm, steady voice"})   # 変わった行だけ・無い番号は入れない
        self.assertEqual(FW.parse_fix_voices("変えない：文に当たる所なし\n\n### 声\n1. a firm voice", cut), {1: "a firm voice"})   # 本文を変えず声だけ
        self.assertIsNone(FW.parse_fix("変えない：文に当たる所なし\n\n### 声\n1. a firm voice", self.OLD))
        pj = {"episodes": [{"id": "ep1", "scenes": [{"lines": [{"text": "やめて。", "voice_en": "a slightly strained voice"}, {"text": "帰る。", "voice_en": "a low voice"}]}]}]}
        FW.apply_fix_voices(pj, cut, {1: "a firm, steady voice"})
        self.assertEqual(cut["dialogue"][0]["voice_en"], "a firm, steady voice")
        self.assertEqual([ln["voice_en"] for ln in pj["episodes"][0]["scenes"][0]["lines"]], ["a firm, steady voice", "a low voice"])   # 脚本の行にも入る


class VersionSteps(unittest.TestCase):
    def test_version_steps_not_in_episode_order(self):
        d = {"steps": [{"id": "V2", "output": "prompts"}, {"id": "Q", "scope": "version", "output": "review"}, {"id": "QF", "scope": "version", "output": "prompt_fix"}], "templates": {}}
        pj = {"settings": {"framework": "x"}, "framework": {"eps": {"ep1": {"done": ["V2"]}}}}
        orig = FW.get
        FW.get = lambda did: d
        try:
            self.assertIsNone(FW.next_step(pj, "ep1"))
            self.assertTrue(FW.has_review(d))
        finally:
            FW.get = orig


class HeadLeak(unittest.TestCase):
    """頭に止まった絵（素材）が出てから動画に変わる所を探す"""
    def make(self, still_sec):
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "v.mp4"
        mov = "testsrc2=s=128x228:d=1.5:r=30"
        if still_sec:
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=red:s=128x228:d={still_sec}:r=30", "-f", "lavfi", "-i", mov,
                   "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", str(out)]
        else:
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", mov, str(out)]
        subprocess.run(cmd, check=True)
        return out

    def test_finds_end(self):
        t = RV.head_leak_end(self.make(0.2))
        self.assertIsNotNone(t)
        self.assertAlmostEqual(t, 0.2, delta=0.05)

    def test_none_without_still(self):
        self.assertIsNone(RV.head_leak_end(self.make(0)))


class BatchHook(unittest.TestCase):
    """一括生成：審査の段のあるフレームワークの作品は、版の確認をアシストでなく審査の段で行い、作り直すときはプロンプトの点検を通す"""
    OLD = "[Shot 1 · 0-5s · medium close-up / eye level · test]\nOn screen: @taro\nOld text.\nSound: wind."
    NEW = "[Shot 1 · 0-5s · medium close-up / eye level · test]\nOn screen: @taro\nNew text.\nSound: wind."

    def setUp(self):
        from unittest import mock
        from motto_studio import project as P
        from motto_studio import server as S
        self.P, self.S = P, S
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("q1", "t", "c")
        pj["settings"].update(studio="short", from_original=True, framework="fwq_test", video_model="h3office")
        ep = pj["episodes"][0]["id"] if pj.get("episodes") else None
        pj["cuts"] = [{"id": "c1", "n": 1, "episode": ep, "prompt_en": self.OLD, "seconds": 5,
                       "video": {"versions": [{"path": "clips/a.mp4"}], "pending": [], "selected": 0}}]
        pj["unattended"] = {"active": True, "ep": ep, "max_parallel": 1, "max_retries": 3, "targets": [1], "scope": "full", "versions": 1,
                            "cuts": {"1": {"cid": "c1", "status": "reviewing", "attempts": 1, "entry_ids": [], "ver": 1, "sent_at": None,
                                           "reason": "", "verdict": None, "error": "", "best": None}},
                            "through": {"stage": None, "sent_at": None}, "log": []}
        P.save(pj)
        self.fixes = []
        fw = {"steps": [{"id": "V2", "output": "prompts"}, {"id": "Q", "scope": "version", "output": "review"}, {"id": "QF", "scope": "version", "output": "prompt_fix"}]}   # 審査の段は受け口（review）で見つける
        self.patches = [mock.patch.object(FW, "get", lambda did: fw if did == "fwq_test" else None),
                        mock.patch.object(S, "_fw_review_async", lambda slug, cid, ver, can_retry: S._fw_review_run(slug, cid, ver, can_retry)),
                        mock.patch.object(S.A, "send", lambda *a, **k: self.fail("審査の段のある作品はアシストに確認を頼まない")),
                        mock.patch.object(S.A, "running", lambda slug: False),
                        mock.patch.object(S.A, "limit_until", lambda: 0),
                        mock.patch.object(S.NT, "push", lambda *a, **k: None),
                        mock.patch.object(S, "_blocking_job", lambda slug: None),
                        mock.patch.object(S.J, "start", lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.P.PROJECTS_DIR = self._old

    def review(self, decision, fix=None):
        from unittest import mock
        r = {"items": items(**({k: 1.0 for k in decision.get("keys") or []})), "decision": decision}
        with mock.patch.object(FW, "run_review", lambda pj, n, k, d: r), \
             mock.patch.object(FW, "run_fix", lambda pj, n, it, d: self.fixes.append(n) or (fix or {"changed": False})):
            self.S._unattended_step("q1")                            # 審査の段にかけて判定を書く
            self.S._unattended_step("q1")                            # 判定を消費する
        return self.P.load("q1")["unattended"]["cuts"]["1"]

    def test_ok_settles(self):
        st = self.review({"result": "ok", "reason": "問題なし", "keys": []})
        self.assertEqual(st["status"], "ok")
        self.assertEqual(self.fixes, [])

    def test_retry_rewrites_prompt(self):
        st = self.review({"result": "retry", "reason": "同じ人が 2 人以上", "keys": ["duplicate"]}, fix={"changed": True, "body": self.NEW})
        self.assertNotEqual(st["status"], "ok")                       # 作り直しへ（試しの作品は検証で直しに回ることもある）
        self.assertIn("生成プロンプトを書き直した", st["reason"])
        self.assertEqual(self.fixes, [1])
        self.assertEqual(self.P.get_cut(self.P.load("q1"), 1)["prompt_en"], self.NEW)

    def test_waits_when_review_slots_are_full(self):
        from unittest import mock
        sent = []
        with mock.patch.object(self.S, "FW_Q_PARALLEL", 0), \
             mock.patch.object(self.S.A, "send", lambda *a, **k: sent.append(a)):   # 審査の段が埋まっている：アシストに回さず空くまで待つ（試験：埋まっている間の版がアシストの確認に流れた）
            self.S._unattended_step("q1")
        self.assertEqual(sent, [])
        st = self.P.load("q1")["unattended"]["cuts"]["1"]
        self.assertEqual(st["status"], "reviewing")
        self.assertIsNone(st.get("sent_at"))

    def test_review_failure_falls_back_to_assistant(self):
        from unittest import mock
        def boom(*a):
            raise ValueError("読めない")
        with mock.patch.object(FW, "run_review", boom):
            self.S._unattended_step("q1")
        st = self.P.load("q1")["unattended"]["cuts"]["1"]
        self.assertTrue(st.get("fw_q_failed"))
        self.assertIsNone(st.get("sent_at"))


if __name__ == "__main__":
    unittest.main()
