"""新規登録・招待・停止・本人の設定・額度"""
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import config as C  # noqa: E402
from motto_studio import usage as U  # noqa: E402


class Signup(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_team("crew", "Crew", "boss")

    def test_invite_mode_requires_valid_code(self):
        self.assertEqual(AUTH.signup_mode(), "invite")
        with self.assertRaises(PermissionError):
            AUTH.signup("newbie", "N", "password1")
        with self.assertRaises(PermissionError):
            AUTH.signup("newbie", "N", "password1", invite="bogus")
        inv = AUTH.create_invite("boss", max_uses=1, days=7, team="crew")
        u = AUTH.signup("newbie", "N", "password1", invite=inv["code"], email="n@example.com")
        self.assertEqual((u["id"], u["email"], u["admin"]), ("newbie", "n@example.com", False))
        self.assertIn("newbie", AUTH.get_team("crew")["members"])
        with self.assertRaises(PermissionError):                       # 1 回きり
            AUTH.signup("second", "S", "password1", invite=inv["code"])
        self.assertIsNone(AUTH.get_user("second"))

    def test_off_and_open(self):
        C.put("auth.signup", "off")
        inv = AUTH.create_invite("boss")
        with self.assertRaises(PermissionError):
            AUTH.signup("x1", "x", "password1", invite=inv["code"])
        C.put("auth.signup", "open")
        self.assertEqual(AUTH.signup("x2", "x", "password1")["id"], "x2")
        with self.assertRaises(ValueError):
            AUTH.signup("x3", "x", "password1", email="not-an-email")

    def test_invite_validation_and_delete(self):
        with self.assertRaises(ValueError):
            AUTH.create_invite("boss", max_uses=0)
        with self.assertRaises(KeyError):
            AUTH.create_invite("boss", team="nope")
        inv = AUTH.create_invite("boss", days=0)
        self.assertIsNone(inv["expires_at"])
        AUTH.delete_invite(inv["code"])
        self.assertEqual(AUTH.list_invites(), [])


class Account(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")

    def test_disable_blocks_login_and_kills_sessions(self):
        sid = AUTH.login("amy", "password1", ip="1.1.1.1")
        AUTH.set_disabled("amy", True)
        self.assertIsNone(AUTH.user_of(sid))
        with self.assertRaises(PermissionError) as cm:
            AUTH.login("amy", "password1", ip="1.1.1.1")
        self.assertIn("停止", str(cm.exception))
        AUTH.set_disabled("amy", False)
        self.assertIsNotNone(AUTH.login("amy", "password1", ip="1.1.1.1"))
        with self.assertRaises(ValueError):                            # 使える管理者が 0 人になる
            AUTH.set_disabled("boss", True)

    def test_profile_and_own_password(self):
        me = AUTH.update_profile("amy", name="Amy W", email="amy@example.com", lang="en")
        self.assertEqual((me["name"], me["email"], me["lang"]), ("Amy W", "amy@example.com", "en"))
        with self.assertRaises(ValueError):
            AUTH.update_profile("amy", lang="fr")
        with self.assertRaises(PermissionError):
            AUTH.change_own_password("amy", "wrong", "password2")
        AUTH.change_own_password("amy", "password1", "password2")
        self.assertIsNotNone(AUTH.login("amy", "password2", ip="1.1.1.2"))


class Quota(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")

    def test_unlimited_by_default(self):
        for _ in range(5):
            U.record("gen.video", 3.0, user="amy")
        U.check("amy")
        self.assertEqual(U.status("amy")["used"], {"usd": 15.0, "gens": 5, "tokens": 0})

    def test_default_and_per_user_limits(self):
        C.put("quota.default_gen_month", 2)
        U.record("gen.image", 0.15, user="amy")
        U.check("amy")
        U.record("gen.image", 0.15, user="amy")
        with self.assertRaises(U.QuotaError):
            U.check("amy")
        U.check("boss")                                                # 管理者は数えない
        U.set_quota("amy", usd_month=1.0, gen_month=-1)
        U.check("amy")                                                 # 回数は上限なし、金額は 0.30 / 1.00
        with self.assertRaises(U.QuotaError):
            U.check("amy", usd=0.8)
        self.assertEqual(U.status("amy")["left"]["usd"], 0.7)
        U.set_quota("amy")                                             # 既定に戻す
        self.assertFalse(U.quota_of("amy")["custom"])

    def test_mock_rows_do_not_count_against_real(self):
        C.put("quota.default_gen_month", 1)
        U.record("gen.video", 0, user="amy", mode="mock")
        U.check("amy", mode="real")
        with self.assertRaises(U.QuotaError):
            U.check("amy", mode="mock")
        self.assertEqual(U.by_user("mock")["amy"]["gens"], 1)
        self.assertEqual(U.by_task("mock")[0]["task"], "gen.video")

    def test_non_generation_rows_do_not_count_as_gens(self):
        C.put("quota.default_gen_month", 1)
        U.record("ai.assist", 0.02, user="amy", input_tokens=1000, output_tokens=200)
        U.check("amy")
        self.assertEqual(U.status("amy")["used"]["tokens"], 1200)


if __name__ == "__main__":
    unittest.main()


class QuotaHooks(unittest.TestCase):
    """生成の入口（ジョブの開始・送り先に送る前）で額度が効くか"""
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")
        C.put("quota.default_gen_month", 0)

    def test_job_start_refuses_generation_but_not_other_steps(self):
        from motto_studio import jobs as J
        with self.assertRaises(U.QuotaError):
            J.start("q1", "assets", "x", lambda job: None, exclusive=False, user={"id": "amy"})
        j = J.start("q1", "thumbnail", "x", lambda job: None, exclusive=False, user={"id": "amy"})   # 生成しないジョブは止めない
        j._thread.join(5)
        self.assertEqual(j.status, "done")
        j = J.start("q1", "assets", "x", lambda job: None, exclusive=False, user={"id": "boss"})      # 管理者は数えない
        j._thread.join(5)
        self.assertEqual(j.status, "done")

    def test_fal_submit_checks_current_user(self):
        from motto_studio import generation as F
        AUTH.set_current({"id": "amy"})
        try:
            with self.assertRaises(U.QuotaError):
                F.submit("fal-ai/some-model", {})
        finally:
            AUTH.set_current(None)


class UsageReport(unittest.TestCase):
    """使用量の細かい報告：種類・日・ユーザー・モデル・作品ごと、絞り込み"""

    def test_report_breakdowns_and_filters(self):
        fresh_dir()
        from motto_studio import db as DB
        rows = [("2026-11-03T10:00:00", "amy", "p1", "gen.video", "office", "h3office", 0, 0, 1.5),
                ("2026-11-03T11:00:00", "amy", "p1", "gen.image", "openai", "gpt-image-2", 0, 0, 0.04),
                ("2026-11-05T09:00:00", "bob", "p2", "ai.assist.script", "anthropic", "claude-sonnet-5-5", 1000, 200, 0.02),
                ("2026-11-05T09:30:00", "bob", "p2", "gen.video", "office", "h3office", 0, 0, 2.0),
                ("2026-10-30T09:30:00", "bob", "p2", "gen.video", "office", "h3office", 0, 0, 9.0)]
        for r in rows:
            DB.ex("INSERT INTO usage(at,user,project,task,provider,model,input_tokens,output_tokens,usd,meta,mode) VALUES(?,?,?,?,?,?,?,?,?,'{}','real')", r)
        rep = U.report("real", "2026-11-01T00:00:00")
        t = rep["totals"]
        self.assertEqual((t["usd"], t["gens"], t["tokens"], t["users"], t["projects"], t["count"]), (3.56, 3, 1200, 2, 2, 4))
        self.assertEqual({k["kind"]: (k["usd"], k["count"]) for k in rep["kinds"]}, {"video": (3.5, 2), "image": (0.04, 1), "ai": (0.02, 1)})
        self.assertEqual((len(rep["days"]), rep["days"][2], rep["days"][4]["count"]), (30, {"day": "2026-11-03", "usd": 1.54, "count": 2}, 2))
        self.assertEqual([(u["user"], u["usd"]) for u in rep["users"]], [("bob", 2.02), ("amy", 1.54)])
        self.assertEqual([(m["provider"], m["model"], m["count"]) for m in rep["models"]][0], ("office", "h3office", 2))
        only = U.report("real", "2026-11-01T00:00:00", user="amy")
        self.assertEqual((only["totals"]["usd"], [p["project"] for p in only["projects"]], len(only["users"])), (1.54, ["p1"], 2))   # ユーザーの表は絞らない（選択肢を残す）
        self.assertEqual(U.report("real", "2026-11-01T00:00:00", project="p2")["totals"]["count"], 2)
        self.assertEqual(U.kind_of("ai.judge.board"), "ai")
