"""権限の抜け道をふさいだことの試験"""
import tempfile
import threading
import unittest
import urllib.parse

from tests.test_api_v1 import req
from tests.test_db_auth import fresh_dir

from motto_studio import assist as A  # noqa: E402
from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import server as S  # noqa: E402
from motto_studio import tokens as TK  # noqa: E402


class Holes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old = (P.PROJECTS_DIR, A.MODE, F.MODE)
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        A.set_mode("mock")
        F.set_mode("mock")
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")
        AUTH.add_user("bob", "Bob", "password1")
        cls.amy, _ = TK.create("amy", "w", ["read", "write"])
        cls.bob, _ = TK.create("bob", "b", ["read", "write"])
        cls.boss_admin, _ = TK.create("boss", "a", ["read", "admin"])
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        st, r = req(cls.base, "POST", "/api/v1/projects", {"concept": "夜勤の店員が謎の客に追い詰められる", "title": "夜勤", "settings": {"studio": "short"}}, token=cls.amy)
        assert st == 200, r
        cls.slug = r["slug"]
        st, r = req(cls.base, "POST", "/api/v1/projects", {"concept": "雨の日の喫茶店で老紳士が昔の恋を語る", "title": "喫茶", "settings": {"studio": "short"}}, token=cls.bob)
        assert st == 200, r
        cls.bob_slug = r["slug"]
        (P.PROJECTS_DIR / ".top_secret.json").write_text("{}", encoding="utf-8")   # 作品のフォルダの外のファイル

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        P.PROJECTS_DIR, mode_a, mode_f = cls._old
        A.set_mode(mode_a)
        F.set_mode(mode_f)

    def _file(self, path, token):
        return req(self.base, "GET", "/api/file?path=" + urllib.parse.quote(path, safe=""), token=token)[0]

    def test_file_of_other_project_is_closed(self):
        own = f"{self.slug}/project.json"
        self.assertEqual(self._file(own, self.amy), 200)                    # 自分の作品は読める
        self.assertEqual(self._file(own, self.boss_admin), 200)             # 管理者は全部見られる（以前からの仕様）
        self.assertEqual(self._file(own, self.bob), 403)                    # 他人の作品
        for sneaky in (f"./{own}", f"x/../{own}", f"{self.bob_slug}/../{own}", f".//{own}"):
            self.assertEqual(self._file(sneaky, self.bob), 403, sneaky)     # 書き方を変えても同じ判定
        for outside in (".top_secret.json", "./.top_secret.json", f"{self.bob_slug}/../.top_secret.json", "../x", ""):
            self.assertEqual(self._file(outside, self.bob), 404, outside)   # 作品のフォルダの外は誰にも返さない
        self.assertEqual(self._file(".top_secret.json", self.boss_admin), 404)

    def test_short_dl_stays_in_own_project(self):
        path = urllib.parse.quote(f"../{self.slug}/project.json", safe="")
        self.assertEqual(req(self.base, "GET", f"/api/project/{self.bob_slug}/short_dl?path={path}", token=self.bob)[0], 404)

    def test_deleting_org_removes_shares(self):
        AUTH.add_team("crew", "Crew", "amy", members=["bob"])
        P.update_fresh(self.slug, lambda pj: pj.__setitem__("shares", [{"org": "crew", "role": "review"}]))
        S._access_cache.pop(self.slug, None)
        self.assertEqual(self._file(f"{self.slug}/project.json", self.bob), 200)                      # 共有されている間は見える
        st, r = req(self.base, "POST", "/api/teams", {"op": "delete", "id": "crew"}, token=self.amy)
        self.assertEqual(st, 200, r)
        self.assertEqual(P.load(self.slug).get("shares"), [])
        st, r = req(self.base, "POST", "/api/teams", {"op": "add", "id": "crew", "name": "Crew2"}, token=self.bob)   # 同じ ID で作り直しても
        self.assertEqual(st, 200, r)
        self.assertEqual(self._file(f"{self.slug}/project.json", self.bob), 403)                      # 前の共有は戻らない
        self.assertEqual({u["id"] for u in r["users"]}, {"bob"})                                      # POST の応答も、自分と同じ組織の人だけ
        req(self.base, "POST", "/api/teams", {"op": "delete", "id": "crew"}, token=self.bob)

    def test_activity_names_only_people_in_the_history(self):
        st, r = req(self.base, "GET", f"/api/project/{self.slug}/activity", token=self.amy)
        self.assertEqual(st, 200, r)
        self.assertLessEqual(set(r["users"]), {"amy"})                                                # 全員の ID と名前を返さない


class LastActiveAdmin(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("old", "Old", "password1", admin=True)
        AUTH.set_disabled("old", True)                                      # 止まっている管理者が残っている

    def test_cannot_lose_the_last_active_admin(self):
        with self.assertRaises(ValueError):
            AUTH.set_admin("boss", False)
        with self.assertRaises(ValueError):
            AUTH.delete_user("boss")
        self.assertTrue(AUTH.get_user("boss")["admin"])                     # 変更は取り消されている


if __name__ == "__main__":
    unittest.main()
