"""組織（v2）：組織どうしで作品を共有して、互いに編集・審査できる。ただし内容の持ち主と費用の付け先は変わらない"""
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
from motto_studio import usage as U  # noqa: E402


class Orgs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old = (P.PROJECTS_DIR, A.MODE, F.MODE)
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        A.set_mode("mock")
        F.set_mode("mock")
        fresh_dir()
        for uid, adm in (("boss", True), ("amy", False), ("eddy", False), ("rita", False), ("zed", False), ("yan", False)):
            AUTH.add_user(uid, uid.title(), "password1", admin=adm)
        AUTH.add_team("studio_a", "A 社", None, members=["amy"])
        AUTH.add_team("studio_b", "B 社", None, members=["eddy"])
        AUTH.add_team("studio_c", "C 社", None, members=["rita"])
        for uid, org in (("amy", "studio_a"), ("eddy", "studio_b"), ("rita", "studio_c")):
            AUTH.set_org(uid, org)
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.c = {u: cls.login(u) for u in ("amy", "eddy", "rita", "zed", "boss")}
        st, r = cls.c["amy"].call("POST", "/api/projects", {"slug": "amy_work", "title_ja": "アミーの作品", "concept_ja": "c", "settings": {"studio": "short"}})
        assert st == 200, r
        st, r = cls.c["amy"].call("POST", "/api/project/amy_work/team", {"shares": [{"org": "studio_b", "role": "edit"}, {"org": "studio_c", "role": "review"}]})
        assert st == 200, r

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

    def _pj(self):
        return json.loads((P.PROJECTS_DIR / "amy_work" / "project.json").read_text(encoding="utf-8"))

    def test_project_belongs_to_the_creators_org_and_sharing_keeps_it(self):
        pj = self._pj()
        self.assertEqual((pj["owner"], pj["org"], pj["shares"], pj["team"]),
                         ("amy", "studio_a", [{"org": "studio_b", "role": "edit"}, {"org": "studio_c", "role": "review"}], "studio_b"))
        a = self.c["amy"].call("GET", "/api/project/amy_work")[1]["access"]
        self.assertEqual((a["org_name"], a["role"], [(x["name"], x["role"]) for x in a["shares"]]), ("A 社", "owner", [("B 社", "edit"), ("C 社", "review")]))
        self.assertEqual(self.c["amy"].call("POST", "/api/project/amy_work/team", {"shares": [{"org": "studio_b", "role": "boss"}]})[0], 400)
        self.assertEqual(self.c["amy"].call("POST", "/api/project/amy_work/team", {"shares": [{"org": "nope", "role": "edit"}]})[0], 404)
        self.assertEqual(self.c["eddy"].call("POST", "/api/project/amy_work/team", {"shares": []})[0], 403)        # 共有先を変えられるのは持ち主

    def test_roles_edit_review_and_outsider(self):
        get = lambda u: self.c[u].call("GET", "/api/project/amy_work")
        self.assertEqual([get(u)[0] for u in ("eddy", "rita", "zed")], [200, 200, 403])
        self.assertEqual((get("eddy")[1]["access"]["role"], get("eddy")[1]["access"]["can_edit"]), ("edit", True))
        r = get("rita")[1]["access"]
        self.assertEqual((r["role"], r["can_edit"], r["can_review"]), ("review", False, True))
        self.assertEqual(self.c["rita"].call("POST", "/api/project/amy_work/save", {"title_ja": "書き換え"})[0], 403)     # 審査の人は書き換えられない
        self.assertEqual(self.c["rita"].call("POST", "/api/project/amy_work/assist/send", {"text": "直して"})[0], 403)
        self.assertEqual(self.c["rita"].call("POST", "/api/project/amy_work/delete", {})[0], 403)
        self.assertEqual(self.c["eddy"].call("POST", "/api/project/amy_work/delete", {})[0], 403)                         # 編集の人も消せない
        slugs = lambda u: {p["slug"] for p in self.c[u].call("GET", "/api/projects")[1]["projects"]}
        self.assertEqual(("amy_work" in slugs("eddy"), "amy_work" in slugs("rita"), "amy_work" in slugs("zed")), (True, True, False))

    def test_review_comments(self):
        st, r = self.c["rita"].call("POST", "/api/project/amy_work/review", {"text": "第 2 話の表情が硬い"})
        self.assertEqual((st, r["reviews"][-1]["by"], r["reviews"][-1]["org_name"], r["reviews"][-1]["status"]), (200, "rita", "C 社", "open"))
        rid = r["reviews"][-1]["id"]
        self.assertEqual(self.c["zed"].call("POST", "/api/project/amy_work/review", {"text": "x"})[0], 403)              # 共有されていない人は書けない
        self.assertEqual(self.c["boss"].call("POST", "/api/project/amy_work/review", {"text": "x"})[0], 403)             # 管理者の「見るだけ」も書けない
        self.assertEqual(self.c["rita"].call("POST", "/api/project/amy_work/review", {"resolve": rid})[0], 403)          # 対応済みは編集できる人
        st, r = self.c["eddy"].call("POST", "/api/project/amy_work/review", {"resolve": rid})
        self.assertEqual((st, r["reviews"][-1]["status"], r["reviews"][-1]["resolved_by"]), (200, "resolved", "eddy"))
        pj = self._pj()
        self.assertEqual((pj["owner"], pj["org"]), ("amy", "studio_a"))                                                  # 審査しても持ち主は変わらない
        self.assertEqual(self.c["amy"].call("GET", "/api/project/amy_work")[1]["reviews"][-1]["by_name"], "Rita")

    def test_cost_and_quota_stay_with_the_owner(self):
        self.assertEqual((U.owner_of("amy_work"), U.payer_of("amy_work", "eddy"), U.payer_of("nope", "eddy")), (("amy", "studio_a"), "amy", "eddy"))
        U.record("gen.video", 2.5, user="eddy", project="amy_work", provider="office", model="h3office")          # B 社の人が A 社の作品で作った
        t = lambda u: U.totals(u, "real")
        self.assertEqual((t("amy")["usd"], t("amy")["gens"], t("eddy")["usd"]), (2.5, 1, 0))                         # 費用と回数は持ち主に付く
        rep = U.report("real")
        self.assertEqual(([(u["user"], u["usd"]) for u in rep["users"]], [(o["org"], o["usd"]) for o in rep["orgs"]]), ([("amy", 2.5)], [("studio_a", 2.5)]))
        self.assertEqual((rep["rows"][0]["user"], rep["rows"][0]["payer"]), ("eddy", "amy"))                         # 明細には操作した人も残る
        U.set_quota("amy", gen_month=1)
        try:
            with U.bill_to(U.payer_of("amy_work", "eddy")):
                with self.assertRaises(U.QuotaError):                                                                 # 持ち主の額度が尽きていれば、共有先の人も作れない
                    U.check(U.current_payer("eddy"), mode="real")
            U.check("eddy", mode="real")                                                                              # eddy 自身の作品なら作れる
        finally:
            U.set_quota("amy", gen_month=None)

    def test_home_org(self):
        self.assertEqual((AUTH.home_org("amy"), AUTH.home_org("yan"), AUTH.public(AUTH.get_user("amy"))["org"]), ("studio_a", None, "studio_a"))
        AUTH.add_team("studio_d", "D 社", "boss")
        AUTH.set_org("yan", "studio_d")                              # 所属を決めると、その組織のメンバーにもなる
        self.assertIn("yan", AUTH.get_team("studio_d")["members"])
        self.assertEqual(AUTH.home_org("yan"), "studio_d")
        with self.assertRaises(KeyError):
            AUTH.set_org("yan", "nope")


if __name__ == "__main__":
    unittest.main()


class AutoIds(unittest.TestCase):
    """ユーザーと組織の ID は自動で決める。ログインはメールアドレスでもできる"""

    def setUp(self):
        fresh_dir()

    def test_user_id_from_email_and_login_by_email(self):
        a = AUTH.add_user(None, "山田", "password1", email="Taro.Yamada@example.com")
        self.assertEqual(a["id"], "taro_yamada")
        b = AUTH.add_user("", "別の山田", "password1", email="taro.yamada@other.example")     # 同じ頭なら数字を足す
        self.assertEqual(b["id"], "taro_yamada2")
        c = AUTH.add_user(None, "メールなし", "password1")
        self.assertRegex(c["id"], r"^u[0-9a-f]{6}$")
        self.assertEqual(AUTH.add_user(None, "数字", "password1", email="123@example.com")["id"], "u_123")
        with self.assertRaises(ValueError):
            AUTH.add_user(None, "重なり", "password1", email="TARO.yamada@example.com")       # 同じメールは受け付けない
        self.assertTrue(AUTH.login("Taro.Yamada@Example.com", "password1"))                   # メールでログイン（大文字小文字は見ない）
        self.assertTrue(AUTH.login("taro_yamada", "password1"))                               # ID でも
        with self.assertRaises(PermissionError):
            AUTH.login("taro.yamada@example.com", "wrong-password")
        self.assertEqual((AUTH.resolve_user("taro.yamada@other.example"), AUTH.resolve_user("nobody@example.com"), AUTH.resolve_user("taro_yamada")), ("taro_yamada2", None, "taro_yamada"))
        with self.assertRaises(ValueError):
            AUTH.update_profile("taro_yamada2", email="taro.yamada@example.com")

    def test_org_id_is_generated(self):
        AUTH.add_user("amy", "Amy", "password1")
        t = AUTH.add_team("", "制作 A 班", "amy")
        self.assertRegex(t["id"], r"^org_[0-9a-f]{6}$")
        self.assertEqual((t["name"], t["members"]), ("制作 A 班", ["amy"]))
        with self.assertRaises(ValueError):
            AUTH.add_team("", "  ", "amy")
