"""原作の作品の流れ：脚本 → 場面に写す → 話が伝わるかの関門 → 制作の準備 → 長さの関門"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import judge as JG
from motto_studio import project as P
from motto_studio import server as S


def _line(kind, text, sec, char=None):
    return {"kind": kind, "text": text, "sec": sec, **({"char": char} if char else {})}   # 秒を書いた行


class OriginalFlow(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("orig1", "t", "c")                                    # 原作から作る Shot の作品
        pj["settings"].update(studio="short", flow=2, from_original=True, target_seconds=150, video_model="seedance20fast")
        ep = pj["episodes"][0]
        ep.update(title_ja="第 1 話", summary_ja="あらすじ")
        P.save(pj)
        f = P.original_plan_file("orig1")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("読み解き\n\n## 第1話\n- 見せ場：x\n", encoding="utf-8")       # 地図がある（話が並んだ後）
        JG.novel_file("orig1", ep["id"]).write_text("脚本\n", encoding="utf-8")     # 脚本がある
        def start(p):
            S.autopilot_start(p, [p["episodes"][0]["id"]])
            p["bgm_set"] = {"status": "ready"}                                    # BGM は済んだことにする
        P.update_fresh("orig1", start)
        self.ep_id = ep["id"]
        self.sent = []
        self.patches = [mock.patch.object(S.A, "send", lambda slug, text, **k: self.sent.append((k.get("label"), text))),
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

    def ap(self):
        return P.load("orig1")["autopilot"]

    def test_compose_then_gate(self):
        with mock.patch.object(JG, "compose_need", lambda pj, e: ["scenes"]):
            S._autopilot_step("orig1")
        self.assertIn("脚本を場面に写す", self.sent[-1][0])                       # まず写す
        with mock.patch.object(JG, "compose_need", lambda pj, e: []), mock.patch.object(JG, "gate_need", lambda pj, e: ["understand"]), \
             mock.patch.object(S.threading, "Thread") as th:
            S._autopilot_step("orig1")
        th.assert_called_once()                                                  # 関門を裏で始める
        self.assertTrue(self.ap().get("gate_at"))

    def test_gate_fail_rewrites_then_stops(self):
        last = {"fixes": "主人公の望みが分からない", "viewer": "筋：…"}
        with mock.patch.object(JG, "compose_need", lambda pj, e: []), mock.patch.object(JG, "gate_need", lambda pj, e: ["understand_fail"]), \
             mock.patch.object(JG, "gate_last", lambda pj, e: last):
            for _ in range(JG.GATE_MAX_REWRITES):
                S._autopilot_step("orig1")
                self.assertIn("脚本を書き直す", self.sent[-1][0])
                self.assertIn("主人公の望みが分からない", self.sent[-1][1])     # 伝わっていない所を添える
            S._autopilot_step("orig1")
        ap = self.ap()
        self.assertEqual(ap["stage"], "stopped")                                 # 書き直しても不合格なら止める（動画は作らない）
        self.assertIn("話が伝わるか", ap["reason"])

    def test_length_band(self):
        pj = P.load("orig1")
        self.assertEqual(P.length_band(pj), (156.0, 172.1))
        ep = pj["episodes"][0]
        ep["scenes"] = [{"lines": [_line("action", "a", 80), _line("line", "b", 80, "x")]}]
        self.assertIsNone(P.length_issue(pj, ep))                                # 160 秒は帯の中
        ep["scenes"][0]["lines"][0]["sec"] = 65
        self.assertEqual(P.length_issue(pj, ep), (145.0, 156.0, 172.1, False))   # 少し足りない（帯の 1 割まで）：秒でそろえる
        ep["scenes"][0]["lines"][0]["sec"] = 20
        self.assertTrue(P.length_issue(pj, ep)[3])                               # 大きく外れた：脚本を書き直す

    def test_length_gate_asks_and_stops(self):
        def put(p):
            e = p["episodes"][0]
            e["scenes"] = [{"lines": [_line("action", "a", 75), _line("line", "b", 70, "x")]}]   # 145 秒（帯の外・近い）
            p.setdefault("cuts", []).append({"n": 1, "id": "c1", "episode": e["id"], "prompt_en": "", "video": {"versions": []}})
        P.update_fresh("orig1", put)
        for k in range(2):
            S._autopilot_step("orig1")
            self.assertIn("長さをそろえる", self.sent[-1][0])
        S._autopilot_step("orig1")
        self.assertEqual(self.ap()["stage"], "stopped")                          # 2 回で入らなければ止める
        self.assertIn("長さが帯に入りませんでした", self.ap()["reason"])

    def test_hard_gate_skips_length_for_written(self):
        from motto_studio import gates as GT
        pj = P.load("orig1")
        ep = pj["episodes"][0]
        with mock.patch.object(JG, "_is_mock", lambda: False):
            r = GT.check(pj, ep, "")
        self.assertFalse(any("長さ" in x for x in r["items"]))                   # 脚本を書いた話は写す段で長さを見ない（長さの関門に任せる。第 2 話が写す段で 4 回止まった）

    def test_no_divide_for_written_episodes(self):
        pj = P.load("orig1")
        ep = pj["episodes"][0]
        ep["scenes"] = [{"lines": [_line("action", "a", 1)] * 2000}]
        self.assertIsNone(P.divide_need(pj, ep))                                 # 脚本を書いた話（原作の範囲が無い）は割らない


class WideSubtitle(unittest.TestCase):
    def test_wide_default(self):
        from motto_studio import shot as SH
        tall = {"settings": {"aspect_ratio": "9:16"}}
        wide = {"settings": {"aspect_ratio": "16:9"}}
        self.assertEqual(SH.sub_default(tall), SH.SUB_FIXED_TALL)              # 縦は固定
        self.assertEqual(SH.sub_default(wide), SH.SUB_DEFAULT_WIDE)            # 横は 1 行 16 文字・1 行（言葉の途中で折れない）


if __name__ == "__main__":
    unittest.main()
