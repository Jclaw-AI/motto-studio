"""人の審査：
FW の欄（review.human・limits.retry_max・review.keys の action human）の点検と判定、判定の記録・作り直しを頼む・切る・3 つの出口・削ったビートを書き出しで飛ばす・審査を終えると全自動が次の話へ"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW
from motto_studio import human_review as HR
from motto_studio import project as P
from motto_studio import server as S


def clip(path, sec=3.0):
    """試しの動画（色の帯と無音の音声）"""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=s=144x256:d={sec}:r=30", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-t", str(sec), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)


class FwFields(unittest.TestCase):
    def test_check(self):
        self.assertEqual(FW._review_issues({"review": {"human": True}}), [])
        self.assertTrue(FW._review_issues({"review": {"human": "yes"}}))
        self.assertEqual(FW._review_issues({"review": {"human": True, "keys": {"a": {"name": "A", "action": "human"}}}}), [])
        self.assertTrue(FW._review_issues({"review": {"keys": {"a": {"name": "A", "action": "ask"}}}}))
        self.assertTrue(FW._limit_issues({"limits": {"retry_max": 9}}))
        self.assertEqual(FW._limit_issues({"limits": {"retry_max": 2}}), [])

    def test_decision_human(self):
        d = {"review": {"keys": {"must": {"name": "必ず", "action": "retry"}, "sug": {"name": "勧める", "action": "human"}, "keep": {"name": "使う", "action": "note"}}}}
        it = lambda **f: {k: {"found": k in f, "time": f.get(k), "note": "n" if k in f else ""} for k in ("must", "sug", "keep")}
        r = FW.review_decision(it(sug=2.0), d=d)
        self.assertEqual((r["result"], r["human"]), ("ok", ["sug"]))
        self.assertIn("人の審査に回す", r["reason"])
        self.assertEqual(FW.review_decision(it(sug=2.0, must=1.0), d=d)["result"], "retry")   # 必ず作り直す物があれば作り直しが先
        self.assertNotIn("human", FW.review_decision(it(), d=d))

    def test_off_without_field(self):
        self.assertFalse(FW.human_review_on({"_fw_draft": {"review": {"keys": {}}}}))
        self.assertTrue(FW.human_review_on({"_fw_draft": {"review": {"human": True}}}))


class Flow(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("hr1", "t", "c")
        pj["settings"].update(studio="short", flow=2)
        ep = pj["episodes"][0]
        clips = P.PROJECTS_DIR / "hr1" / "clips"
        clips.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            c = P.new_cut(pj)
            c.update(n=i + 1, episode=ep["id"])
            pj["cuts"].append(c)
            f = clips / f"b{i + 1}.mp4"
            clip(f)
            c["video"]["versions"] = [{"path": f"clips/b{i + 1}.mp4", "duration": 3.0}]
            c["video"]["selected"] = 0
        pj["autopilot"] = {"active": False, "eps": [ep["id"]], "i": 0, "stage": "human_review", "log": []}
        ep["human_review"] = {"status": "waiting"}
        P.save(pj)
        self.ep = ep["id"]
        self.asked = []
        self.patches = [mock.patch.object(FW, "human_review_on", lambda pj: True),
                        mock.patch.object(S, "_short_fix_begin", lambda slug, items, uid: self.asked.extend(items)),
                        mock.patch.object(S, "_autopilot_step", lambda slug: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR = self._old

    def v(self):
        return HR.view(P.load("hr1"), self.ep)

    def test_judge_regen_trim_exit_finish(self):
        self.assertEqual(self.v()["todo"], [1, 2, 3])
        with self.assertRaises(ValueError):
            HR.put("hr1", 2, "must_regen", 1.0, "")                           # 作り直しはメモが要る（指示になる）
        HR.put("hr1", 1, "keep")
        HR.put("hr1", 2, "must_regen", 1.0, "1 秒で手すりを見ない")
        HR.put("hr1", 3, "suggest_regen", None, "服の色が変わる")
        v = self.v()
        self.assertEqual((v["todo"], v["ask"], v["can_finish"]), ([], [2, 3], False))
        HR.regen("hr1", self.ep)
        self.assertEqual([x["n"] for x in self.asked], [2, 3])
        self.assertIn("1 秒で手すりを見ない", self.asked[0]["text"])
        self.assertEqual(self.v()["ask"], [])                                   # 頼んだ版は二度頼まない
        def newver(pj):                                                         # 作り直しで新しい版ができた
            c = P.get_cut(pj, 2)
            c["video"]["versions"].append(dict(c["video"]["versions"][0]))
            c["video"]["selected"] = 1
        P.update_fresh("hr1", newver)
        b2 = next(b for b in self.v()["beats"] if b["n"] == 2)
        self.assertEqual((b2["kind"], b2["prev"]["kind"], b2["regens"]), (None, "must_regen", 1))   # 新しい版は未判定・前の判定を見せる
        k = HR.trim("hr1", 1, 0.5, 2.5)                                         # 切って避ける
        c1 = P.get_cut(P.load("hr1"), 1)
        self.assertEqual((k, c1["video"]["selected"], c1["human_review"]["kind"]), (2, 1, "trim"))
        self.assertAlmostEqual(c1["video"]["versions"][1]["duration"], 2.0, delta=0.15)
        P.update_fresh("hr1", lambda pj: P.get_cut(pj, 2).setdefault("human_review", {}).update(regens=2))
        HR.put("hr1", 2, "must_regen", 2.0, "まだ見ない")
        self.assertTrue(next(b for b in self.v()["beats"] if b["n"] == 2)["exits"])   # 2 回直らない → 出口
        HR.choose_exit("hr1", 2, "drop")
        pj = P.load("hr1")
        ep = pj["episodes"][0]
        files, _m, _b, used = S._join_inputs_cuts(pj, ep)
        self.assertEqual([c["n"] for c in used], [1, 3])                       # 削ったビートは書き出しで飛ばす
        self.assertTrue(next(s for s in S._short_joined(pj, ep["id"])["segments"] if s["n"] == 2)["skipped"])
        with self.assertRaises(ValueError):
            HR.finish("hr1", self.ep)                                           # 3 はまだ作り直しに分けたまま
        HR.put("hr1", 3, "keep")
        self.assertTrue(HR.finish("hr1", self.ep))
        pj = P.load("hr1")
        self.assertEqual((pj["episodes"][0]["human_review"]["status"], pj["autopilot"]["active"], pj["autopilot"]["i"]), ("done", True, 1))

    def test_undrop(self):
        HR.choose_exit("hr1", 1, "drop")
        HR.choose_exit("hr1", 1, "undrop")
        self.assertFalse(P.get_cut(P.load("hr1"), 1).get("skip_export"))

    def test_retry_cap(self):
        with mock.patch.object(FW, "limit", lambda pj, key, default=None: 2 if key == "retry_max" else default):
            S._unattended_start("hr1", self.ep, [1], 1, 3)
        self.assertEqual(P.load("hr1")["unattended"]["max_retries"], 2)


if __name__ == "__main__":
    unittest.main()
