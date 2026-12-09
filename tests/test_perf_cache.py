"""画面が遅い（ユーザー指摘「打开都特别慢」）の直し：原作ライブラリは作品を毎回読み直さない・8 つの問いは開いたときに取る・上の帯は数秒おぼえる"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import library as LIB
from motto_studio import project as P


class Caches(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        pj = P.new_project("pc_t", "速さ")
        pj["episodes"] = [P.new_episode(pj, 1)]
        P.save(pj)
        LIB._STATE_CACHE.clear()

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def test_project_state_reads_once_until_changed(self):
        real = P.load
        with mock.patch.object(P, "load", side_effect=real) as ld:
            self.assertIsNone(LIB.project_state("pc_t"))
            self.assertIsNone(LIB.project_state("pc_t"))
            self.assertEqual(ld.call_count, 1)
        P.update_fresh("pc_t", lambda pj: pj.__setitem__("archived", True))
        self.assertEqual(LIB.project_state("pc_t"), "archived")         # 変わったら読み直す
        self.assertEqual(LIB.project_state("nope"), "missing")

    def test_library_view_cached(self):
        from motto_studio.routes import library as RL
        RL._VIEW.clear()
        real = P.load
        with mock.patch.object(P, "load", side_effect=real) as ld:
            a = RL._view("pc_t")
            n = ld.call_count
            b = RL._view("pc_t")
            self.assertEqual(ld.call_count, n)                          # 2 回目は読まない
        self.assertEqual(a, b)
        self.assertEqual(a[0]["episodes"][0]["n"], 1)

    def test_status_ttl(self):
        from motto_studio.routes import status as ST
        ST._TTL.clear()
        calls = []
        f = lambda: calls.append(1) or len(calls)
        self.assertEqual(ST._ttl("k", 5, f), 1)
        self.assertEqual(ST._ttl("k", 5, f), 1)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
