"""BGM の書庫：
書庫に入れる（短い曲・同じ曲は入れない）→ 役目の候補（近い役目・書庫全体）→ そろいを選んで置く（同じ曲を 2 つの役目に使わない）→ 1 曲を決まった曲に"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import bgm_library as BL  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import music as MU  # noqa: E402
from motto_studio import project as P  # noqa: E402


def tone(path: Path, sec=70, hz=440):
    """試しの曲（mp3・中くらいの高さの音）"""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={sec}", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "96k", str(path)],
                   check=True, timeout=120)
    return path


AMACHA_PAGE = """<div class="content_main"><div class="box">
<div class="title">
夏の霧
</div>
<div class="listen"><a href="mp3/natsunokiri.mp3">試聴</a></div>
<div class="data">
2019.08 | 悲しい | ピアノ | 2分31秒/2.30 MB
</div>
<div class="download"><img src="img/dl.png" /><a href="music_natsunokiri.html">ダウンロード</a>
</div>
</div>
<div class="box">
<div class="title">短い曲</div>
<div class="data">2019.03 | 悲しい | ニューエイジ | 0分48秒/0.56 MB</div>
<div class="download"><a href="music_short.html">ダウンロード</a>
</div>
</div>
<a href="image_kanashii2.html">2</a><a href="image_kanashii3.html">3</a><a href="image_kanashii_time.html">演奏時間順</a>"""


class Library(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self.tmp = Path(tempfile.mkdtemp())
        self.patches = [mock.patch.object(BL, "DIR", self.tmp / "lib"), mock.patch.object(P, "PROJECTS_DIR", self.tmp / "projects"),
                        mock.patch.object(F, "MODE", "mock")]
        for p in self.patches:
            p.start()
        self.src = self.tmp / "src"
        self.src.mkdir()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def put(self, tid, roles, sec=70, hz=440, genres=()):
        f = tone(self.src / f"{tid}.mp3", sec, hz)
        return BL.add({"id": tid, "site": tid.split("-")[0], "title": tid, "roles": roles, "genres": list(genres)}, f)

    def test_add_skips_short_and_same(self):
        self.assertEqual(self.put("amacha-a", ["sad"]), ("added", "amacha-a"))
        self.assertEqual(self.put("amacha-b", ["sad"], sec=30, hz=500), ("short", "amacha-b"))                   # 1 分未満は入れない
        f = tone(self.src / "again.mp3")                                                                          # 中身が同じ曲（id が違っても）
        self.assertEqual(BL.add({"id": "opentracks-x", "site": "opentracks", "title": "x", "roles": ["sad"]}, f)[0], "same")
        t = BL.tracks()["amacha-a"]
        self.assertTrue(BL.file_of("amacha-a"))
        self.assertGreaterEqual(t["seconds"], 69)
        with self.assertRaises(ValueError):
            BL.add({"id": "maou-x", "site": "maou", "title": "x", "roles": ["sad"]}, f)                         # 魔王魂は使わない（サイトに無い）

    def test_candidates_near_and_all(self):
        self.put("amacha-tri", ["triumph"], hz=300)
        self.put("amacha-sad", ["sad"], hz=350)
        self.assertEqual([t["id"] for t in BL.candidates("sad")], ["amacha-sad"])
        self.assertEqual([t["id"] for t in BL.candidates("hope")], ["amacha-tri"])                              # 希望 → 雄大・明るい
        self.assertEqual({t["id"] for t in BL.candidates("theme")}, {"amacha-tri", "amacha-sad"})               # メインテーマ → 書庫全体
        self.assertEqual(BL.candidates("sad", exclude={"amacha-sad"}), [])                                     # その役目の曲を使い切っても、ほかの気分の曲に広げない

    def test_build_picks_from_library(self):
        for i, (r, _) in enumerate(MU.ROLES):
            self.put(f"amacha-t{i}", [r], hz=300 + 20 * i)
        pj = P.new_project("b1", "t", "c")
        P.save(pj)
        res = MU.build("b1")
        self.assertEqual(res["failed"], [])
        pj = P.load("b1")
        self.assertTrue(MU.ready(pj))
        srcs = [pj["bgm_set"]["tracks"][r]["source"]["id"] for r, _ in MU.ROLES]
        self.assertEqual(len(set(srcs)), len(MU.ROLES), "同じ曲を 2 つの役目に使った")
        self.assertEqual(pj["bgm_set"]["status"], "ready")
        self.assertTrue(all(BL.tracks()[s]["uses"] == 1 for s in srcs))
        cur = pj["bgm_set"]["tracks"]["sad"]["source"]["id"]                                                  # 1 曲を決まった曲に
        other = next(s for s in srcs if s != cur)
        MU.choose("b1", "sad", other)
        self.assertEqual(P.load("b1")["bgm_set"]["tracks"]["sad"]["source"]["id"], other)
        with self.assertRaises(ValueError):
            MU.choose("b1", "sad", "amacha-nothing")

    def test_pick_asks_assistant(self):
        """本物：アシストに 書庫から選ぶ の決まり・作品の概要・候補を送り、答えの曲を使う。候補に無い答え・同じ曲の 2 度目は使った数の少ない候補で埋める"""
        from motto_studio import judge as JG
        self.put("amacha-s1", ["sad"], hz=300)
        self.put("amacha-s2", ["sad"], hz=320)
        self.put("amacha-b1", ["bright"], hz=340)
        pj = {"slug": "x", "title_ja": "雨の町", "world_ja": "昭和の港町"}
        sent = []
        with mock.patch.object(MU, "_is_mock", return_value=False), \
             mock.patch.object(JG, "_ask", lambda text, **k: sent.append(text) or '{"sad": "amacha-s2", "bright": "amacha-s2", "dark": "nothing"}'):
            got = BL.pick(pj, [("sad", "悲しい"), ("bright", "明るい"), ("dark", "暗い")], specs={"sad": {"tags": "solo piano"}})
        self.assertEqual(got["sad"], "amacha-s2")
        self.assertEqual(got["bright"], "amacha-b1")                                                         # 同じ曲は 2 度使わない → 候補で埋める
        self.assertIn(got["dark"], {"amacha-s1"})                                                            # 直接の曲が無い役目は書庫全体（使っていない曲）
        self.assertIn("作品の世界観に一番合う", sent[0])                                                     # スキルの「書庫から選ぶ」の節
        self.assertIn("昭和の港町", sent[0])
        self.assertIn("曲の指定：solo piano", sent[0])
        self.assertNotIn("<roles>", sent[0])

    def test_build_empty_library(self):
        P.save(P.new_project("b2", "t", "c"))
        MU.build("b2")
        bs = P.load("b2")["bgm_set"]
        self.assertEqual(bs["status"], "failed")
        self.assertIn("書庫に曲がありません", bs["error"])

if __name__ == "__main__":
    unittest.main()
