"""総覧の話の試写と、工場の外の作品の札（motto_studio/routes/status.py）"""
import os
import tempfile
import time
import unittest
from pathlib import Path

from motto_studio import project as P
from motto_studio.routes import status as ST


class EpPlay(unittest.TestCase):
    def setUp(self):
        self.old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        d = P.PROJECTS_DIR / "s1"
        (d / "exports").mkdir(parents=True)
        (d / "clips").mkdir()
        self.d = d

    def tearDown(self):
        P.PROJECTS_DIR = self.old

    def test_newest_joined_then_first_beat(self):
        pj = {"slug": "s1", "cuts": [
            {"n": 2, "episode": "ep1", "video": {"selected": 0, "versions": [{"path": "clips/b2.mp4"}]}},
            {"n": 1, "episode": "ep1", "video": {"selected": 0, "versions": [{"path": "clips/b1.mp4"}]}}]}
        self.assertIsNone(ST._ep_play(pj, "ep1"))
        (self.d / "clips" / "b1.mp4").write_bytes(b"x")
        (self.d / "clips" / "b2.mp4").write_bytes(b"x")
        r = ST._ep_play(pj, "ep1")
        self.assertEqual((r["joined"], r["url"]), (False, "/api/file?path=s1/clips/b1.mp4"))   # つないでいなければ最初のビート
        a, b = self.d / "exports" / "ep1_joined_aaa.mp4", self.d / "exports" / "ep1_joined_bbb.mp4"
        a.write_bytes(b"x"); b.write_bytes(b"x")
        os.utime(a, (time.time() + 60, time.time() + 60))
        (self.d / "exports" / "ep1_2_joined_ccc.mp4").write_bytes(b"x")                      # 別の話（ep1_2）は拾わない
        r = ST._ep_play(pj, "ep1")
        self.assertEqual((r["joined"], r["url"]), (True, "/api/file?path=s1/exports/ep1_joined_aaa.mp4"))

    def test_manual_cards_skip_factory_and_old(self):
        for slug in ("m1", "f1", "old"):
            pj = P.new_project(slug, "題 " + slug, "c")
            pj["owner"] = "u1"
            pj["settings"]["studio"] = "short"
            P.save(pj)
        f = P.PROJECTS_DIR / "old" / "project.json"
        os.utime(f, (time.time() - 10 * 86400, time.time() - 10 * 86400))
        cards = ST._manual_cards({"f1"}, {"u1": {"name": "片岡"}}, {}, {})
        slugs = [c["slug"] for c in cards]
        self.assertIn("m1", slugs)
        self.assertNotIn("f1", slugs)
        self.assertNotIn("old", slugs)
        for c in cards:
            self.assertEqual((c["category"], c["user_name"]), ("manual", "片岡"))


if __name__ == "__main__":
    unittest.main()
