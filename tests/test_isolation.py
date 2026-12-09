"""ユーザーの隔離（v2）：ほかの人の作品・素材・ユーザーの一覧・サーバーの中身が、一般のユーザーから見えないこと"""
import json
import tempfile
import threading
import unittest

from tests.test_db_auth import fresh_dir
from tests.test_routes import Client

from motto_studio import assist as A  # noqa: E402
from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import server as S  # noqa: E402


class Isolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old = (P.PROJECTS_DIR, A.MODE, F.MODE)
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        A.set_mode("mock")
        F.set_mode("mock")
        fresh_dir()
        for uid, adm in (("boss", True), ("amy", False), ("bob", False)):
            AUTH.add_user(uid, uid.title(), "password1", admin=adm)
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.amy, cls.bob, cls.boss = cls.login("amy"), cls.login("bob"), cls.login("boss")
        st, r = cls.amy.call("POST", "/api/projects", {"slug": "amy_secret", "title_ja": "アミーの秘密", "concept_ja": "c", "settings": {"studio": "short"}})
        assert st == 200, r
        f = P.PROJECTS_DIR / "amy_secret" / "project.json"
        pj = json.loads(f.read_text(encoding="utf-8"))
        pj["assets"]["characters"] = [{"id": "hero", "name_ja": "秘密の主人公", "description_en": "secret hero", "images": []}]
        f.write_text(json.dumps(pj, ensure_ascii=False), encoding="utf-8")
        cls.bob.call("POST", "/api/projects", {"slug": "bob_work", "title_ja": "ボブの作品", "concept_ja": "c", "settings": {"studio": "short"}})

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        P.PROJECTS_DIR, ma, mf = cls._old
        A.set_mode(ma)
        F.set_mode(mf)

    @classmethod
    def login(cls, uid):
        c = Client(cls.base)
        assert c.call("POST", "/api/login", {"id": uid, "password": "password1"})[0] == 200
        return c

    def test_project_pages_and_lists(self):
        self.assertEqual(self.bob.call("GET", "/api/project/amy_secret")[0], 403)
        self.assertNotIn("amy_secret", [p["slug"] for p in self.bob.call("GET", "/api/projects")[1]["projects"]])
        self.assertEqual(self.bob.call("POST", "/api/project/amy_secret/assist/send", {"text": "見せて"})[0], 403)
        self.assertEqual(self.bob.call("GET", "/api/file?path=amy_secret/project.json")[0], 403)

    def test_asset_library_only_lists_own_projects(self):
        st, r = self.bob.call("GET", "/api/assets_all")
        self.assertEqual(st, 200)
        self.assertNotIn("amy_secret", {a["slug"] for a in r["assets"]})
        self.assertNotIn("秘密の主人公", json.dumps(r, ensure_ascii=False))
        self.assertIn("amy_secret", {a["slug"] for a in self.amy.call("GET", "/api/assets_all")[1]["assets"]})
        self.assertNotIn("amy_secret", {a["slug"] for a in self.boss.call("GET", "/api/assets_all")[1]["assets"]})   # 管理者の「見るだけ」の作品からも取り込めない

    def test_cannot_import_assets_from_others(self):
        self.assertEqual(self.bob.call("POST", "/api/project/bob_work/assets/import_from", {"src": "amy_secret", "id": "hero"})[0], 403)
        self.assertEqual(self.bob.call("POST", "/api/project/bob_work/assets/import_images", {"src": "amy_secret", "src_id": "hero", "id": "x"})[0], 403)

    def test_server_internals_are_admin_only(self):
        for path in ("/api/browse", "/api/users"):
            self.assertEqual(self.bob.call("GET", path)[0], 403, path)
        self.assertEqual(self.boss.call("GET", "/api/browse")[0], 200)

    def test_team_dialog_does_not_list_all_users(self):
        st, r = self.bob.call("GET", "/api/teams")
        self.assertEqual((st, r["restricted"], [u["id"] for u in r["users"]]), (200, True, ["bob"]))
        self.assertEqual(len(self.boss.call("GET", "/api/teams")[1]["users"]), 3)
        # チームを作って相手の ID で足すと、その人の名前は見える
        self.assertEqual(self.bob.call("POST", "/api/teams", {"op": "add", "id": "bobteam", "name": "Bob Team"})[0], 200)
        self.assertEqual(self.bob.call("POST", "/api/teams", {"op": "member", "id": "bobteam", "uid": "amy", "on": True})[0], 200)
        self.assertEqual(sorted(u["id"] for u in self.bob.call("GET", "/api/teams")[1]["users"]), ["amy", "bob"])

    def test_slug_collision_does_not_reveal_or_overwrite(self):
        st, r = self.bob.call("POST", "/api/projects", {"slug": "amy_secret", "title_ja": "かぶり", "concept_ja": "c", "settings": {"studio": "short"}})
        self.assertEqual(st, 200)
        self.assertNotEqual(r["slug"], "amy_secret")
        self.assertTrue(r["slug"].startswith("amy_secret_"))
        self.assertEqual(json.loads((P.PROJECTS_DIR / "amy_secret" / "project.json").read_text(encoding="utf-8"))["owner"], "amy")

    def test_own_costs_only(self):
        from motto_studio import generation as F
        from motto_studio import usage as UG
        UG.record("gen.video", usd=1.25, user="amy", project="amy_secret", meta={"seconds": 10}, mode=F.MODE)
        from motto_studio.routes import account as ACC
        ACC._cost_cache["report"] = None
        st, r = self.amy.call("GET", "/api/account/costs")
        self.assertEqual((st, [p["slug"] for p in r["projects"]], r["total_usd"], r["clips"]), (200, ["amy_secret"], 1.25, 1))
        st, r = self.bob.call("GET", "/api/account/costs")
        self.assertEqual((st, r["projects"], r["total_usd"]), (200, [], 0))
        self.assertEqual(Client(self.base).call("GET", "/api/account/costs")[0], 401)

    def test_job_errors_do_not_carry_tracebacks(self):
        from motto_studio import jobs as J

        def boom(job):
            raise RuntimeError("だめでした")
        j = J.start("bob_work", "thumbnail", "x", boom, exclusive=False, user={"id": "bob"})
        j._thread.join(5)
        d = j.to_dict()
        self.assertEqual((d["status"], d["error"]), ("failed", "だめでした"))
        self.assertNotIn("Traceback", "\n".join(d["log"]))


if __name__ == "__main__":
    unittest.main()
