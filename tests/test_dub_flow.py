"""声を重ねる 2 段の流れ（video._finish_entry）：1 段目は版にせず同じ要素を次へ、2 段目で声を重ねた 1 本を版にする（mock の動画で）"""
import copy
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_db_auth import fresh_dir
from tests.test_dub import VIA_CUT, _project

from motto_studio import dub as DUB  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import video as V  # noqa: E402


MODEL = "kling30"                                                       # 声を重ねるモデル（型が DUB.ONE_PASS_STYLES に入っていない）


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg が無い")
class DubFlow(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = (P.PROJECTS_DIR, F.MODE)
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        F.MODE = "mock"
        self.pj = _project()
        self.pj["slug"] = "dubflow"
        self.pj["settings"]["video_model"] = MODEL
        cut = copy.deepcopy(VIA_CUT)
        cut.update(id="c6", video={"versions": [], "pending": [], "selected": None, "status": "pending"})
        self.pj["cuts"] = [cut]
        P.paths(self.pj)["clips"].mkdir(parents=True, exist_ok=True)
        self.cut = cut
        self.reports = []
        self.patches = [mock.patch.object(V.time, "sleep"), mock.patch.object(V, "_notify_entry"), mock.patch.object(P, "log_activity"),
                        mock.patch.object(DUB, "voice_spans", return_value=([[1.05, 4.5]], "shot")),          # 文字起こしは重いので行のカットの秒を使う
                        mock.patch.object(V, "speech_spans", return_value=([], "mock"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR, F.MODE = self._old

    def _entry(self, queued):
        m = V.M.VIDEO_MODELS[MODEL]
        e = V._new_entry(m, 4.5, "720p", "voice prompt")
        e.update(endpoint=m.endpoint, request_id="mock-1")
        if queued:
            e["queued_at"] = 1.0
        self.cut["video"]["pending"].append(e)
        return e

    def test_two_phases_make_one_version(self):
        self.assertTrue(DUB.enabled(self.pj))
        e = self._entry(queued=True)
        V._finish_entry(self.pj, self.cut, e, {}, self.reports.append)
        self.assertEqual(self.cut["video"]["versions"], [])                     # 1 段目は版にしない
        self.assertEqual(e["status"], V.LOCAL_WAIT)                             # 同じ要素のまま順番待ちに戻る（一括生成は同じ id で版を待つ）
        self.assertTrue((P.PROJECTS_DIR / "dubflow" / e["dub"]["voice_path"]).exists())
        sent = V.DUB.silent_cut(self.pj, self.cut, e["dub"]["lines"])
        self.assertNotIn("お兄ちゃん", sent["prompt_en"])                      # 2 段目で送る写し
        e.update(status="submitted", request_id="mock-2", prompt_sent="silent prompt")
        V._finish_entry(self.pj, self.cut, e, {}, self.reports.append)
        vers = self.cut["video"]["versions"]
        self.assertEqual(len(vers), 1)
        ver = vers[0]
        self.assertEqual(ver["entry_id"], e["id"])
        self.assertEqual(ver["dub"]["voice_prompt"], "voice prompt")
        self.assertEqual(ver["dub"]["spans"], [[1.05, 4.5]])
        base = P.PROJECTS_DIR / "dubflow"
        for k in ("path",):
            self.assertTrue((base / ver[k]).exists())
        self.assertTrue((base / ver["dub"]["picture_path"]).exists())
        self.assertEqual(e["status"], "done")

    def test_direct_model_sends_picture_at_once(self):
        e = self._entry(queued=False)
        with mock.patch.object(V, "_submit_cut") as sc:
            V._finish_entry(self.pj, self.cut, e, {}, self.reports.append)
        sc.assert_called_once()
        self.assertIs(sc.call_args.kwargs["entry"], e)                          # 同じ要素のまま送る
        self.assertEqual(self.cut["video"]["versions"], [])

    def test_beat_without_offscreen_voice_is_unchanged(self):
        self.cut["dialogue"][0]["via"] = None
        self.cut["prompt_en"] = self.cut["prompt_en"].replace("On screen: @kyogo", "On screen: @kyogo, @kotone")
        e = self._entry(queued=True)
        V._finish_entry(self.pj, self.cut, e, {}, self.reports.append)
        self.assertEqual(len(self.cut["video"]["versions"]), 1)
        self.assertNotIn("dub", self.cut["video"]["versions"][0])


if __name__ == "__main__":
    unittest.main()
