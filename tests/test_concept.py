"""構想から作る作品（から Spine だけで流す）。
フレームワークの「原作の段」（原作の受け口 novel の段とそれより前の、作品に 1 回の段）が、構想から企画と原作を書き、原作の欄を書き換える。
その先（設計から動画まで）は原作から作る作品と同じ段を流す。
確かめること：①原作の段の分け方 ②構想の作品は 原作の段 → 設計 → 話ごとの段 の順に流れ、原作が 1 話＝1 章で原作の欄に入る
③原作の作品は原作の段を飛ばす ④くじと章ごとの段の決まり ⑤原作の段の無い版では構想から作らない"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW
from motto_studio import project as P
from motto_studio import server as S
from tests.fw_fixture import FID, install


class PartTest(unittest.TestCase):
    def test_novel_part_is_cut_by_socket(self):
        d = FW.get(FW.default_for("short")["id"])
        part = FW.novel_part(d)
        series = [s["id"] for s in d["steps"] if FW._scope(s) == "series"]
        self.assertTrue(part, "既定の版に原作の段が無い")
        self.assertEqual(part[-1], FW.step_for(d, "novel")["id"])                   # 原作の受け口の段まで
        self.assertEqual(series[:len(part)], part)                                    # 作品に 1 回の段の頭から
        self.assertNotIn(FW.step_for(d, "episodes")["id"], part)                     # 設計は原作の段に入らない

    def test_original_project_skips_novel_part(self):
        fid = FW.default_for("short")["id"]
        d = FW.get(fid)
        pj = {"slug": "x", "settings": {"studio": "short", "from_original": True, "framework": fid}, "framework": {"series_done": False, "eps": {}, "errors": {}}}
        self.assertEqual(FW.next_series_step(pj), FW.step_for(d, "episodes")["id"])   # 原作の作品：設計から
        FW.mark_done(pj, d, FW.step_for(d, "episodes")["id"])
        self.assertTrue(FW.series_ready(pj))                                          # 原作の段を流さなくても話ごとの段へ進む
        pj = {"slug": "x", "settings": {"studio": "short", "from_original": True, "from_concept": True, "framework": fid}, "framework": {"series_done": False, "eps": {}, "errors": {}}}
        self.assertEqual(FW.next_series_step(pj), FW.novel_part(d)[0])                # 構想の作品：原作の段の頭から

    def test_old_version_has_no_novel_part(self):
        install(self, builtin=True)                                    # 原作の段の無い版（固定の版）
        self.assertEqual(FW.novel_part(FW.get(FID)), [])
        self.assertFalse(next(f for f in FW.list_frameworks() if f["id"] == FID)["concept"])
        self.assertTrue(next(f for f in FW.list_frameworks() if f["id"] == FW.default_for("short")["id"])["concept"])

    def test_pick_and_chapter(self):
        with mock.patch.object(FW.random, "choice", lambda xs: xs[1]):
            self.assertEqual(FW.pick_one("1. 旅館の仲居\n2. 港町の漁師\n3. 銀行員\n")[1], "港町の漁師")
        self.assertEqual(FW.pick_one("案が読めない答え")[1], FW.NO_PICK)
        self.assertEqual(FW.chapter_text(3, "第三章　嘘\n本文。"), "第3章　嘘\n本文。\n")     # 答えに番号があっても本体の番号に直す
        self.assertEqual(FW.chapter_text(1, "# 指輪\n本文。"), "第1章　指輪\n本文。\n")

    def test_check_rules(self):
        src = FW.ROOT / FW.default_for("short")["id"]
        j = json.loads((src / "framework.json").read_text(encoding="utf-8"))
        tpls = FW._read_dir(src)[1]
        self.assertEqual(FW.check(j, tpls), [])
        bad = json.loads(json.dumps(j))
        a = next(s for s in bad["steps"] if s.get("output") == "episodes")
        a["inputs"] = a["inputs"] + [{"label": "構想", "from": "concept"}]            # 設計は原作の段ではないので構想の文を読めない
        a["pick"] = True
        self.assertTrue(any("構想の文" in x for x in FW.check(bad, tpls)))
        self.assertTrue(any("くじ" in x for x in FW.check(bad, tpls)))
        bad = json.loads(json.dumps(j))
        nv = next(s for s in bad["steps"] if s.get("output") == "novel")
        bad["steps"].remove(nv)
        bad["steps"].insert(next(i for i, s in enumerate(bad["steps"]) if s.get("output") == "episodes") + 1, nv)   # 原作の段は設計より前
        self.assertTrue(any("原作" in x and "前に並べて" in x for x in FW.check(bad, tpls)))


class FlowTest(unittest.TestCase):
    TOTAL = 3

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = root / "projects"
        P.PROJECTS_DIR.mkdir()
        self.assets, self.order, self.prompts = [], [], []

        def run_now(slug, sid, ep_id):                                 # 段を裏でなく、その場で流す
            FW._busy[slug] = (sid, 0)
            self.order.append(sid)
            FW._run(slug, sid, ep_id)
            return True

        def call(pj, step, prompt):
            self.prompts.append((step["id"], prompt))
            if step.get("pick"):
                return "1. 旅館の仲居と支配人\n2. 港町の漁師と網元\n"
            return FW.mock_answer(step["id"], prompt, output=step.get("output"))
        self.patches = [mock.patch.object(FW, "_call", call),
                        mock.patch.object(FW, "start", run_now),
                        mock.patch.object(S.A, "send", lambda *a, **k: self.fail("フレームワークの作品はアシストに頼まない")),
                        mock.patch.object(S.A, "running", lambda slug: False),
                        mock.patch.object(S.A, "limit_until", lambda: 0),
                        mock.patch.object(S.A, "note", lambda *a, **k: None),
                        mock.patch.object(S.NT, "push", lambda *a, **k: None),
                        mock.patch.object(S.MU, "start", lambda slug: None),
                        mock.patch.object(S, "_blocking_job", lambda slug: None),
                        mock.patch.object(S, "_assets_batch_job", lambda slug: None),
                        mock.patch.object(S.J, "start", lambda *a, **k: self.assets.append(a))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR = self._old
        self.tmp.cleanup()

    def make(self, fid, concept=True):
        pj = P.new_project("con1", "t", "復讐モノ")
        pj["settings"].update(studio="short", flow=2, from_original=True, from_concept=concept, concept_episodes=self.TOTAL, make_until=1,
                              target_seconds=150, video_model="seedance20fast", framework=fid, length_free=True)
        P.save_original(pj, "構想.md", "復讐モノ。舞台は日本。", {})
        P.save(pj)
        P.update_fresh("con1", lambda p: (S.autopilot_start(p, None), p.update(bgm_set={"status": "ready"})))

    def run_steps(self, n=40):
        for _ in range(n):
            S._autopilot_step("con1")
            if self.assets or not (P.load("con1").get("autopilot") or {}).get("active"):
                break
        return P.load("con1")

    def test_concept_runs_novel_part_then_spine(self):
        fid = FW.default_for("short")["id"]
        d = FW.get(fid)
        self.make(fid)
        pj = self.run_steps()
        self.assertTrue(self.assets, "素材の画像まで進まなかった：" + " / ".join(x["text"] for x in pj["autopilot"]["log"][-5:]))
        part = FW.novel_part(d)
        first_ep = next(s["id"] for s in d["steps"] if FW._scope(s) == "episode")
        self.assertEqual(self.order[:len(part) + 2], part + [FW.step_for(d, "episodes")["id"], first_ep])   # 原作の段 → 設計 → 話ごとの最初の段
        novel = P.original_text("con1")
        self.assertEqual(sorted(FW.novel_chapters(novel)), list(range(1, self.TOTAL + 1)))   # 原作の欄が 1 話＝1 章の原作になる
        self.assertEqual(pj["original"]["name"], "原作（構想から）")
        work = P.PROJECTS_DIR / "con1" / "framework"
        nv = FW.step_for(d, "novel")["id"]
        self.assertEqual(len(list((work / f"{nv}_chapters").glob("第*章.md"))), self.TOTAL)   # 章ごとに残る（やり直しは続きから）
        sent = dict(self.prompts)
        self.assertIn("【構想】\n復讐モノ", sent[part[0]])                                   # 構想の文を読む
        st = next(s for s in d["steps"] if s.get("pick"))
        self.assertIn((work / f"{st['id']}.md").read_text(encoding="utf-8").strip(), ("旅館の仲居と支配人", "港町の漁師と網元"))   # くじで 1 つ
        ch = [p for sid, p in self.prompts if sid == nv]
        self.assertEqual(len(ch), self.TOTAL)
        self.assertIn("「第1章」", ch[0])
        self.assertIn("（この章が第 1 章です）", ch[0])
        self.assertIn("【前の章】\n第1章　指輪", ch[1])                                     # 2 章目は前の章の続きから
        self.assertNotIn("{TOTAL}", ch[0])
        self.assertIn("【原作】\n第1章　指輪", sent[FW.step_for(d, "episodes")["id"]])    # 設計は書いた原作を読む
        log = " / ".join(x["text"] for x in pj["autopilot"]["log"])
        self.assertIn("「原作」が済んだ", log)

    def test_original_skips_novel_part(self):
        fid = FW.default_for("short")["id"]
        d = FW.get(fid)
        self.make(fid, concept=False)
        self.run_steps()
        self.assertEqual(self.order[0], FW.step_for(d, "episodes")["id"])            # 原作の作品は設計から
        self.assertFalse(set(FW.novel_part(d)) & set(self.order))

    def test_concept_on_old_version_stops(self):
        self.make(install(self))                                      # 原作の段の無い版（固定の版）
        pj = self.run_steps(3)
        self.assertEqual(self.order, [])                                              # 構想を原作として設計に読ませない
        self.assertEqual(pj["autopilot"]["stage"], "stopped")
        self.assertIn("原作の段が無い", pj["autopilot"]["reason"])


if __name__ == "__main__":
    unittest.main()
