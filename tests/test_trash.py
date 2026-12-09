"""回収箱：入れる → 戻す／期限で画像・動画を消す。記録・費用・統計は残り、状態だけ示す。工場の記録はアーカイブと絞り込み"""
import json
import tempfile
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import library as LIB  # noqa: E402
from motto_studio import project as P  # noqa: E402

TEXT = "昔々、ある村に一人の娘がいた。" * 30


class Trash(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        pj = P.new_project("tr1", "回収箱の試験", "c")
        P.save(pj)
        d = P.PROJECTS_DIR / "tr1"
        (d / "clips").mkdir(exist_ok=True)
        (d / "clips" / "a.mp4").write_bytes(b"x" * 1000)
        (d / "costs.jsonl").write_text(json.dumps({"ts": "2026-11-11T10:00:00", "usd": 1.5, "mode": "real", "kind": "video"}) + "\n", encoding="utf-8")

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def test_trash_restore(self):
        P.trash("tr1", user="amy")
        sm = next(x for x in P.list_projects() if x["slug"] == "tr1")
        self.assertEqual((P.state_by_slug("tr1"), sm["deleted"]["by"]), ("trash", "amy"))
        self.assertTrue((P.PROJECTS_DIR / "tr1" / "clips" / "a.mp4").exists())       # 回収箱ではまだ消さない
        P.restore("tr1")
        self.assertIsNone(P.state_by_slug("tr1"))

    def test_purge_keeps_records_and_costs(self):
        with self.assertRaises(ValueError):
            P.purge("tr1")                                                          # 回収箱に入っていないものは消さない
        P.trash("tr1")
        freed = P.purge("tr1")
        d = P.PROJECTS_DIR / "tr1"
        self.assertEqual((freed >= 1000, (d / "clips").exists()), (True, False))
        self.assertTrue((d / "project.json").exists() and (d / "costs.jsonl").exists() and (d / "activity.jsonl").exists())
        self.assertEqual(P.state_by_slug("tr1"), "purged")
        with self.assertRaises(ValueError):
            P.restore("tr1")                                                        # 消した後は戻せない
        acts = (d / "activity.jsonl").read_text(encoding="utf-8")
        self.assertIn("ゴミ箱に入れた", acts)
        self.assertIn("画像・動画を消した", acts)

    def test_purge_expired(self):
        P.trash("tr1")
        self.assertEqual(P.purge_expired(days=30), [])                             # まだ期限前
        P.update_fresh("tr1", lambda pj: pj["deleted"].update(at="2020-01-01T00:00:00"), touch=False)
        self.assertEqual(P.purge_expired(days=30), ["tr1"])
        self.assertEqual(P.state_by_slug("tr1"), "purged")

class RunArchive(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        AUTH.add_user("amy", "Amy", "password1")
        pj = P.new_project("tr2", "t", "c", owner="amy")
        P.save(pj)
        st = LIB.add("amy", "夜勤", TEXT)
        self.run_ = LIB.new_run("amy", st)
        LIB.update_run(self.run_["id"], slug="tr2")

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def test_archive_only_finished_and_project_state(self):
        with self.assertRaises(ValueError):
            LIB.set_run_archived(self.run_["id"], "amy", True)                     # 動いている回はできない
        LIB.update_run(self.run_["id"], state="stuck")
        with self.assertRaises(KeyError):
            LIB.set_run_archived(self.run_["id"], "bob", True)                     # ほかの人の記録
        r = LIB.set_run_archived(self.run_["id"], "amy", True)
        self.assertTrue(r["detail"]["archived"])
        self.assertEqual(len(LIB.runs_for("amy")), 1)                               # 記録は消えない（数にも入る）
        self.assertIsNone(LIB.project_state("tr2"))
        P.trash("tr2")
        self.assertEqual(LIB.project_state("tr2"), "trash")
        self.assertEqual(LIB.project_state("nope"), "missing")

    def test_factory_stops_when_work_trashed(self):
        from motto_studio import factory as FAC
        LIB.update_run(self.run_["id"], state="producing")
        P.trash("tr2")
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "stuck")
        self.assertIn("ゴミ箱", r["reason"])


if __name__ == "__main__":
    unittest.main()
