"""motto_studio/routes/ の道を、本物の HTTP サーバー（一時フォルダ・認証あり）で確かめる"""
import http.cookiejar
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from tests.test_db_auth import fresh_dir

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import server as S  # noqa: E402


class Client:
    def __init__(self, base):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with self.op.open(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_projects = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("worker", "Worker", "password1")
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        P.PROJECTS_DIR = cls._old_projects

    def login(self, uid):
        c = Client(self.base)
        st, r = c.call("POST", "/api/login", {"id": uid, "password": "password1"})
        self.assertEqual(st, 200, r)
        return c

    def test_requires_login(self):
        st, r = Client(self.base).call("GET", "/api/admin/settings")
        self.assertEqual(st, 401)

    def test_non_admin_is_forbidden(self):
        c = self.login("worker")
        self.assertEqual(c.call("GET", "/api/admin/settings")[0], 403)
        self.assertEqual(c.call("GET", "/api/users")[0], 403)
        self.assertEqual(c.call("POST", "/api/admin/settings", {"key": "ai.assist.model", "value": "x"})[0], 403)

    def test_admin_settings_roundtrip(self):
        c = self.login("boss")
        st, r = c.call("GET", "/api/admin/settings?group=ai")
        self.assertEqual(st, 200)
        self.assertIn("ai.assist.model", [x["key"] for x in r["settings"]])
        st, r = c.call("POST", "/api/admin/settings", {"key": "ai.review.model", "value": "claude-haiku-5-5"})
        self.assertEqual((st, r["setting"]["value"], r["setting"]["source"], r["setting"]["updated_by"]), (200, "claude-haiku-5-5", "db", "boss"))
        self.assertEqual(c.call("POST", "/api/admin/settings", {"key": "ai.assist.effort", "value": "turbo"})[0], 400)
        self.assertEqual(c.call("POST", "/api/admin/settings", {"key": "nope", "value": 1})[0], 404)
        st, r = c.call("POST", "/api/admin/settings", {"key": "ai.review.model", "value": None})
        self.assertEqual(r["setting"]["source"], "default")

    def test_users_endpoints_moved(self):
        c = self.login("boss")
        st, r = c.call("GET", "/api/users")
        self.assertEqual(st, 200)
        self.assertLessEqual({"boss", "worker"}, {u["id"] for u in r["users"]})
        st, r = c.call("POST", "/api/users", {"op": "add", "id": "temp1", "name": "T", "password": "password1"})
        self.assertEqual(st, 200)
        self.assertEqual(c.call("POST", "/api/users", {"op": "delete", "id": "boss"})[0], 400)
        self.assertEqual(c.call("POST", "/api/users", {"op": "add", "id": "temp1", "password": "password1"})[0], 400)
        st, r = c.call("POST", "/api/users", {"op": "delete", "id": "temp1"})
        self.assertNotIn("temp1", {u["id"] for u in r["users"]})

    def test_old_routes_still_work(self):
        c = self.login("worker")
        st, r = c.call("GET", "/api/me")
        self.assertEqual((st, r["me"]["id"]), (200, "worker"))
        st, r = c.call("GET", "/api/teams")
        self.assertEqual(st, 200)

    def test_signup_with_invite_then_account(self):
        boss = self.login("boss")
        st, r = boss.call("POST", "/api/admin/invites", {"op": "create", "max_uses": 1, "days": 3})
        self.assertEqual(st, 200)
        code = r["invite"]["code"]
        guest = Client(self.base)
        self.assertEqual(guest.call("GET", "/api/signup")[1]["mode"], "invite")
        self.assertEqual(guest.call("POST", "/api/signup", {"id": "joiner", "password": "password1"})[0], 403)
        st, r = guest.call("POST", "/api/signup", {"id": "joiner", "name": "J", "password": "password1", "invite": code})
        self.assertEqual((st, r["me"]["id"]), (200, "joiner"))
        st, r = guest.call("GET", "/api/account")                    # 登録した Cookie のまま使える
        self.assertEqual((st, r["me"]["id"], r["usage"]["used"]["gens"]), (200, "joiner", 0))
        st, _ = guest.call("POST", "/api/account", {"op": "profile", "lang": "zh"})
        self.assertEqual(st, 200)
        self.assertEqual(guest.call("POST", "/api/account", {"op": "passwd", "old": "nope", "new": "password2"})[0], 403)
        st, _ = guest.call("POST", "/api/account", {"op": "passwd", "old": "password1", "new": "password2"})
        self.assertEqual(st, 200)
        self.assertEqual(guest.call("GET", "/api/account")[0], 200)  # 新しい Cookie で続けて使える
        self.assertEqual(guest.call("GET", "/api/admin/usage")[0], 403)

    def test_admin_quota_disable_and_usage(self):
        boss = self.login("boss")
        st, r = boss.call("POST", "/api/users", {"op": "quota", "id": "worker", "usd_month": 5, "gen_month": ""})
        self.assertEqual(st, 200)
        w = next(u for u in r["v2"]["users"] if u["id"] == "worker")
        self.assertEqual((w["quota"]["usd_month"], w["quota"]["gen_month"], w["quota"]["custom"]), (5.0, None, True))
        self.assertEqual(boss.call("POST", "/api/users", {"op": "disable", "id": "boss", "disabled": True})[0], 400)
        st, r = boss.call("GET", "/api/admin/usage?month=2026-11")
        self.assertEqual((st, r["month"]), (200, "2026-11"))
        self.assertEqual(boss.call("GET", "/api/admin/usage?month=bad")[0], 400)
        st, r = boss.call("GET", "/api/admin/users")
        self.assertIn("month", r["users"][0])

    def test_admin_infra(self):
        self.assertEqual(self.login("worker").call("GET", "/api/admin/infra")[0], 403)
        c = self.login("boss")
        st, r = c.call("GET", "/api/admin/infra")
        self.assertEqual(st, 200)
        self.assertIn("MOTTO_VIDEO_API_KEY", [v["key"] for v in r["values"]])
        st, r = c.call("POST", "/api/admin/infra", {"op": "value_set", "key": "MOTTO_VIDEO_API_KEY", "value": "video-secret-4321"})
        self.assertEqual(next(v for v in r["values"] if v["key"] == "MOTTO_VIDEO_API_KEY")["value"], "…4321")
        self.assertEqual(c.call("POST", "/api/admin/infra", {"op": "video_models_set", "keys": ["bogus"]})[0], 400)
        st, r = c.call("POST", "/api/admin/infra", {"op": "value_reset", "key": "MOTTO_VIDEO_API_KEY"})
        self.assertEqual(st, 200)

    def test_board_admin_only_and_lists_all_users(self):
        from motto_studio import library as LIB
        from motto_studio import usage as U
        st, _ = self.login("worker").call("GET", "/api/overview/board")
        self.assertEqual(st, 403)
        pj = P.new_project("pb" + os.urandom(3).hex(), "夜勤", "c", owner="worker")
        pj["episodes"] = [{"id": "ep1", "n": 1}]
        P.save(pj)
        s = LIB.add("worker", "夜勤", "昔々、ある村に一人の娘がいた。" * 30)
        run = LIB.new_run("worker", s)
        LIB.update_run(run["id"], slug=pj["slug"], state="producing")
        from motto_studio import generation as F
        U.record("gen.video", usd=1.5, user="worker", project=pj["slug"], provider="video", meta={"seconds": 8}, mode=F.MODE)
        st, r = self.login("boss").call("GET", "/api/overview/board")
        self.assertEqual(st, 200, r)
        self.assertEqual({p["id"] for p in r["people"]}, {"boss", "worker"})
        self.assertIn("summary", r)
        self.assertEqual([x["title"] for x in r["runs"]], ["夜勤"])
        self.assertEqual((r["runs"][0]["user_name"], r["runs"][0]["usd_today"]), ("Worker", 1.5))
        w = next(p for p in r["people"] if p["id"] == "worker")
        self.assertEqual((w["usd_today"], w["videos_today"], w["runs_active"]), (1.5, 1, 1))
        self.assertEqual(r["summary"]["active"], 1)
        LIB.update_run(run["id"], state="stuck", reason="評審で戻しました：x")       # 止まった回の物語を作品の書庫で消すと、総覧から消える
        LIB.set_status(s["id"] if isinstance(s, dict) else s, "returned")
        sid = s["id"] if isinstance(s, dict) else s
        st, r = self.login("boss").call("GET", "/api/overview/board")
        self.assertEqual((r["runs"][0]["category"], r["runs"][0]["story"], r["runs"][0]["story_status"]), ("attention", sid, "returned"))   # 総覧のボタンが物語を操作できる
        LIB.requeue(sid)
        run2 = LIB.new_run("worker", LIB.get(sid))
        LIB.update_run(run2["id"], slug=pj["slug"], state="producing")
        st, r = self.login("boss").call("GET", "/api/overview/board")
        self.assertEqual([x["id"] for x in r["runs"]], [run2["id"]])     # 並べ直した物語の前の止まった回は出さない
        LIB.update_run(run2["id"], state="stuck", reason="x")
        LIB.delete(sid)
        st, r = self.login("boss").call("GET", "/api/overview/board")
        self.assertEqual(r["runs"], [])

    def test_alerts_same_in_topbar_overview_monitor(self):
        """上の帯・総覧・監視は同じ預警を出す"""
        from unittest import mock
        from motto_studio.routes import admin_monitor as AM
        snap = {"at": 1.0, "mode": "mock", "services": [{"group": "video", "id": "video:2", "name": "Video 2", "state": "warn"}],
                "alerts": [{"level": "warn", "code": "video_resting", "args": ["video-1"]}]}
        with mock.patch.object(AM, "snapshot", return_value=snap):
            AM._CACHE.update(at=0.0, val=None)
            c = self.login("boss")
            _, mon = c.call("GET", "/api/admin/monitor")
            _, st = c.call("GET", "/api/status")
            _, ov = c.call("GET", "/api/overview")
        self.assertEqual([a["code"] for a in mon["alerts"]], ["video_resting"])
        self.assertEqual([a["code"] for a in st["resources"]["alerts"]], ["video_resting"])
        self.assertIn("alert.video_resting", [p["key"] for p in ov["problems"]])
        AM._CACHE.update(at=0.0, val=None)


if __name__ == "__main__":
    unittest.main()
