"""作る話数（settings.make_until）：全自動は指定の話まで作って止まり、先の話を押すとその話まで（間の話も）作る"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import judge as JG
from motto_studio import project as P
from motto_studio import server as S
from tests.fw_fixture import BUILTIN


class MakeUntil(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("mu1", "t", "c")
        pj["settings"].update(studio="short", flow=2, from_original=True, target_seconds=150, make_until=3)
        while len(pj["episodes"]) < 6:
            P.add_episode(pj)
        for e in pj["episodes"]:
            e.update(title_ja=f"第 {e['n']} 話", summary_ja="あらすじ")
        P.save(pj)
        self.ids = {e["n"]: e["id"] for e in pj["episodes"]}
        self.patches = [mock.patch.object(S.A, "send", lambda *a, **k: None),
                        mock.patch.object(S.A, "running", lambda slug: False),
                        mock.patch.object(S.A, "limit_until", lambda: 0),
                        mock.patch.object(S.A, "note", lambda *a, **k: None),
                        mock.patch.object(S.NT, "push", lambda *a, **k: None),
                        mock.patch.object(S, "_blocking_job", lambda slug: None)]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        P.PROJECTS_DIR = self._old

    def test_beyond_limit(self):
        pj = P.load("mu1")
        self.assertEqual(S.make_until(pj), 3)
        self.assertEqual([e["n"] for e in pj["episodes"] if S.beyond_limit(pj, e)], [4, 5, 6])
        JG.novel_file("mu1", self.ids[4]).parent.mkdir(parents=True, exist_ok=True)
        JG.novel_file("mu1", self.ids[4]).write_text("脚本\n", encoding="utf-8")       # 作り始めた話は、上限の先でも最後まで作る
        self.assertFalse(S.beyond_limit(pj, pj["episodes"][3]))
        pj["settings"].pop("make_until")                                         # 設定の無い作品（前からある作品・API）は最後の話まで
        self.assertIsNone(S.make_until(pj))
        self.assertFalse(any(S.beyond_limit(pj, e) for e in pj["episodes"]))

    def test_autopilot_stops_at_limit(self):
        def start(p):
            p["autopilot"] = {"active": True, "eps": [e["id"] for e in p["episodes"]], "i": 3, "stage": "prompts", "orig_planned": True, "log": []}
            p["bgm_set"] = {"status": "ready"}
        P.update_fresh("mu1", start)
        with mock.patch.object(P, "original_plan_file", lambda slug: Path(__file__)):   # 地図がある（話が並んだ後）
            S._autopilot_step("mu1")
        ap = P.load("mu1")["autopilot"]
        self.assertFalse(ap["active"])
        self.assertEqual(ap["stage"], "done")
        self.assertIn("第 3 話まで", ap["log"][-1]["text"])
        self.assertEqual(S._autopilot_summary(P.load("mu1"))["queue"], [])

    def run_framework(self, i):
        """元からある Spine の作品（話を並べる段は済み）で、全自動が i 番目の話に来たときの 1 周"""
        started = []
        def setup(p):
            p["settings"]["framework"] = BUILTIN
            p["framework"] = {"series_done": True}
            p["autopilot"] = {"active": True, "eps": [e["id"] for e in p["episodes"]], "i": i, "stage": "prompts", "orig_planned": True, "log": []}
            p["bgm_set"] = {"status": "ready"}
        P.update_fresh("mu1", setup)
        with mock.patch.object(S.FW, "start", lambda slug, sid, ep: started.append((ep, sid))), mock.patch.object(S.FW, "busy", lambda slug: False):
            S._autopilot_step("mu1")
        return P.load("mu1"), started

    def test_framework_stops_at_limit(self):
        """既定の Spine の作品も、作る話数の先の話で止まり、段を始めない"""
        pj, started = self.run_framework(3)                                    # 第 4 話（上限 3）
        self.assertFalse(pj["autopilot"]["active"])
        self.assertEqual(pj["autopilot"]["stage"], "done")
        self.assertEqual(started, [])

    def test_framework_runs_within_limit(self):
        """上限の中の話（第 3 話）は、フレームワークの段を始める"""
        pj, started = self.run_framework(2)
        self.assertTrue(pj["autopilot"]["active"])
        self.assertEqual([ep for ep, _ in started], [self.ids[3]])

    def test_framework_step_done_counts_as_begun(self):
        """フレームワークの段を済ませた話は作り始めた話（上限を下げても作り切る）"""
        pj = P.load("mu1")
        pj["framework"] = {"eps": {self.ids[4]: {"done": ["script"]}}}
        self.assertFalse(S.beyond_limit(pj, pj["episodes"][3]))
        self.assertTrue(S.beyond_limit(pj, pj["episodes"][4]))

    def test_upto_makes_the_gap_too(self):
        """第 3 話まで作った作品で第 5 話を押す → 第 4・5 話を作る（第 6 話は作らない）"""
        res = {}
        P.update_fresh("mu1", lambda p: res.update(r=S.make_upto(p, 5)))
        pj = P.load("mu1")
        self.assertEqual(res["r"], "start")
        self.assertEqual(pj["settings"]["make_until"], 5)
        eps = pj["autopilot"]["eps"]
        self.assertIn(self.ids[4], eps)
        self.assertIn(self.ids[5], eps)
        self.assertNotIn(self.ids[6], eps)
        with self.assertRaises(ValueError):
            P.update_fresh("mu1", lambda p: S.make_upto(p, 9))                   # 無い話

    def test_upto_while_running_raises_limit(self):
        """全自動が動いている間に先の話を押す：上限を上げるだけで、そのまま先へ進む"""
        P.update_fresh("mu1", lambda p: p.update(autopilot={"active": True, "eps": [e["id"] for e in p["episodes"]], "i": 1, "stage": "generating", "log": []}))
        res = {}
        P.update_fresh("mu1", lambda p: res.update(r=S.make_upto(p, 4)))
        self.assertEqual(res["r"], "queued")
        pj = P.load("mu1")
        self.assertEqual(pj["settings"]["make_until"], 4)
        self.assertEqual(S._autopilot_summary(pj)["queue_n"], [3, 4])


if __name__ == "__main__":
    unittest.main()
