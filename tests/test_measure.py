"""客観の物差し（測るサービス）：約束どおりに呼んで版に残し、点と直す理由に読み替える"""
import tempfile
import threading
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import infra as INF  # noqa: E402
from motto_studio import measure as ME  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import scoring as SC  # noqa: E402
from tools import fake_measure as FM  # noqa: E402


class Measure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = FM.serve(0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        fresh_dir()
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        pj = P.new_project("meas1", "t", "c")
        scenes, cuts = [], []
        for i, name in enumerate(["b1_badlip", "b2_othervoice", "b3", "b4"], 1):
            scenes.append({"id": f"s{i}", "lines": [{"kind": "action", "text": "立つ", "sec": 2}, {"kind": "line", "char": "主人公", "text": f"セリフ{i}", "sec": 6}]})
            f = P.PROJECTS_DIR / "meas1" / "clips" / f"{name}.mp4"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"fake")
            cuts.append({"n": i, "id": f"c{i}", "episode": "ep1", "shot_ref": f"s{i}#0", "seconds": 8,
                         "video": {"versions": [{"path": f"clips/{name}.mp4", "verdict": {"result": "ok", "grade": "good"}}], "selected": 0}})
        pj["episodes"] = [{"id": "ep1", "n": 1, "scenes": scenes}]
        pj["cuts"] = cuts
        P.save(pj)

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def _connect(self, key="test-key"):
        INF.put("MEASURE_URL", self.url)
        INF.put("MEASURE_KEY", key)
        INF.provider_add("measure")

    def test_not_configured_changes_nothing(self):
        self.assertTrue(ME.ensure("meas1")["skipped"])
        v = SC.video_part(P.load("meas1"), "ep1")
        self.assertEqual((v["points"], v["weak"], v["voice_off"]), (40.0, [], []))

    def test_measure_and_findings(self):
        self._connect()
        self.assertTrue(INF.provider_test("measure")["ok"])
        r = ME.ensure("meas1")
        self.assertEqual((r["measured"], r["left"], r["errors"]), (4, 0, []))
        m = P.load("meas1")["cuts"][0]["video"]["versions"][0]["measure"]
        self.assertEqual((m["path"], m["version"], m["lipsync"]["score"]), ("clips/b1_badlip.mp4", "fake-measure-1", 0.2))
        self.assertEqual(ME.ensure("meas1")["measured"], 0)                       # 同じ版は測り直さない
        v = SC.video_part(P.load("meas1"), "ep1")
        self.assertEqual([w["n"] for w in v["weak"]], [1])                         # 口が合わない → 直す候補（理由は物差しの言葉）
        self.assertIn("口の動きとセリフが合っていません", v["weak"][0]["reason"])
        self.assertEqual(v["weak"][0]["metrics"], ["lipsync"])
        self.assertEqual([x["n"] for x in v["voice_off"]], [2])                    # 声が違う → 直す候補には入れず別に挙げる
        self.assertEqual(v["points"], round((0.5 + 0.8 + 1 + 1) / 4 * 40, 1))
        self.assertEqual(v["measure"]["measured"], 4)

    def test_inner_voice_is_not_judged_by_lips(self):
        """心の声（via）の行は口を閉じるのが正しい：口の合い方が低くても直す候補にしない（本物の試験で 3 回の直しが空回りした）"""
        pj = P.load("meas1")
        pj["episodes"][0]["scenes"][0]["lines"][1]["via"] = "心の声"
        P.save(pj)
        self._connect()
        ME.ensure("meas1")
        v = SC.video_part(P.load("meas1"), "ep1")
        self.assertEqual([w["n"] for w in v["weak"]], [])                          # ビート 1 は心の声なので口で減らさない
        self.assertGreater(v["measure"]["lipsync"], 0.85)                          # 平均も口で話すビートだけ（ビート 1 の 0.2 を入れない）

    def test_short_line_with_pause_is_not_flagged(self):
        """短いセリフに間を取っただけ（足りない分が 1 秒以下）は「収まっていない」にしない"""
        cut = {"n": 1}
        lines = [{"text": "しってたよ", "speaker": "a", "start": 0.0, "end": 1.9, "mouth": True}]
        orig = (ME._sel_measure, ME._lines_of)
        try:
            ME._sel_measure = lambda c: {"speech": {"spoken_sec": 0.9}}
            ME._lines_of = lambda pj, c: lines
            self.assertEqual(ME.beat_findings({}, cut), [])
            lines[0]["end"] = 4.0                                                   # 2 秒以上足りない → 言う
            self.assertEqual([f["metric"] for f in ME.beat_findings({}, cut)], ["speech"])
        finally:
            ME._sel_measure, ME._lines_of = orig

    def test_remeasure_after_new_version(self):
        self._connect()
        ME.ensure("meas1")

        def newver(pj):
            c = pj["cuts"][0]
            c["video"]["versions"].append({"path": "clips/b1_fixed.mp4", "verdict": {"result": "ok"}})
            c["video"]["selected"] = 1
        (P.PROJECTS_DIR / "meas1" / "clips" / "b1_fixed.mp4").write_bytes(b"x")
        P.update_fresh("meas1", newver)
        self.assertEqual(ME.ensure("meas1")["measured"], 1)                       # 作り直した版だけ測る
        self.assertNotIn(1, [w["n"] for w in SC.video_part(P.load("meas1"), "ep1")["weak"]])

    def test_bad_key_reports_error_and_scores_anyway(self):
        self._connect(key="bad")
        r = ME.ensure("meas1")
        self.assertEqual(r["measured"], 0)
        self.assertIn("HTTP 401", r["errors"][0])
        self.assertEqual(SC.video_part(P.load("meas1"), "ep1")["points"], 40.0)   # 測れなくても今までの点で続ける


if __name__ == "__main__":
    unittest.main()



