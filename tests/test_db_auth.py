"""v2 のデータ層（motto_studio/db.py）と、その上の auth の試験。python -m unittest discover -s tests"""
import json
import os
import pathlib
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ["MOTTO_AUTH_DIR"] = _TMP.name
os.environ.pop("MOTTO_DB", None)

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import db as DB  # noqa: E402


def fresh_dir(legacy=None):
    """空のフォルダ（legacy={ファイル名: 中身} があれば主線の JSON を置く）に DB を向け直す"""
    d = tempfile.mkdtemp(dir=_TMP.name)
    for name, data in (legacy or {}).items():
        pathlib.Path(d, name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.environ["MOTTO_DB"] = str(pathlib.Path(d) / "motto_studio.db")
    DB.reset_for_tests()
    return d


class LegacyImport(unittest.TestCase):
    def test_imports_users_sessions_teams_once(self):
        pw = AUTH.hash_password("password1")
        d = fresh_dir({
            "users.json": {"users": [{"id": "alice", "name": "Alice", "pw": pw, "admin": True, "created_at": "2026-09-23T10:00:00", "note": "x"},
                                     {"id": "bob", "name": "Bob", "pw": pw, "admin": False}]},
            "sessions.json": {"s1": {"user": "alice", "created": 1, "last": 9e9, "ua": "UA"}, "s2": {"user": "ghost", "created": 1, "last": 9e9}},
            "teams.json": {"teams": [{"id": "all", "name": "全員", "members": ["alice", "bob", "ghost"], "created_by": "alice"}]},
        })
        self.assertTrue(AUTH.enabled())
        a = AUTH.get_user("alice")
        self.assertEqual((a["name"], a["admin"], a["note"]), ("Alice", True, "x"))
        self.assertEqual(AUTH.user_of("s1")["id"], "alice")
        self.assertIsNone(AUTH.user_of("s2"))                       # 居ないユーザーのセッションは取り込まない
        self.assertEqual(AUTH.get_team("all")["members"], ["alice", "bob"])
        self.assertEqual(DB.meta_get("legacy_imported")["users"], 2)
        # 元の JSON は触らない
        self.assertTrue(pathlib.Path(d, "users.json").exists())
        # 2 回目は取り込まない（DB 側の変更を上書きしない）
        AUTH.delete_user("bob")
        DB.reset_for_tests()
        self.assertIsNone(AUTH.get_user("bob"))

    def test_empty_folder_means_auth_off(self):
        fresh_dir()
        self.assertFalse(AUTH.enabled())
        self.assertEqual(AUTH.list_users(), [])


class Users(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("admin1", "管理者", "password1", admin=True)

    def test_add_validates(self):
        with self.assertRaises(ValueError):
            AUTH.add_user("Bad Id", "x", "password1")
        with self.assertRaises(ValueError):
            AUTH.add_user("short", "x", "1234")
        with self.assertRaises(ValueError):
            AUTH.add_user("admin1", "dup", "password1")

    def test_login_logout_and_password_change(self):
        AUTH.add_user("carol", "Carol", "password1")
        sid = AUTH.login("carol", "password1", ip="203.0.113.1")
        self.assertEqual(AUTH.user_of(sid)["id"], "carol")
        with self.assertRaises(PermissionError):
            AUTH.login("carol", "wrong-pass", ip="203.0.113.2")
        AUTH.set_password("carol", "password2")                     # パスワードを変えるとセッションは切れる
        self.assertIsNone(AUTH.user_of(sid))
        sid = AUTH.login("carol", "password2", ip="203.0.113.1")
        AUTH.logout(sid)
        self.assertIsNone(AUTH.user_of(sid))

    def test_last_admin_is_protected(self):
        with self.assertRaises(ValueError):
            AUTH.set_admin("admin1", False)
        self.assertTrue(AUTH.get_user("admin1")["admin"])           # 取り消されている
        AUTH.add_user("solo", "Solo", "password1")
        with self.assertRaises(ValueError):
            AUTH.delete_user("admin1")
        self.assertIsNotNone(AUTH.get_user("admin1"))
        with self.assertRaises(KeyError):
            AUTH.delete_user("nobody")

    def test_delete_cascades_sessions_and_teams(self):
        AUTH.add_user("dave", "Dave", "password1")
        AUTH.add_team("t1", "チーム1", "admin1", members=["dave"])
        sid = AUTH.login("dave", "password1", ip="203.0.113.3")
        AUTH.delete_user("dave")
        self.assertIsNone(AUTH.user_of(sid))
        self.assertEqual(AUTH.get_team("t1")["members"], ["admin1"])


class Teams(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("admin1", "管理者", "password1", admin=True)
        AUTH.add_user("eve", "Eve", "password1")

    def test_team_lifecycle_and_permissions(self):
        t = AUTH.add_team("t1", "制作", "admin1", members=["eve", "ghost"])
        self.assertEqual(t["members"], ["eve", "admin1"])
        AUTH.set_member("t1", "eve", False)
        AUTH.set_member("t1", "eve", True)
        self.assertEqual(AUTH.get_team("t1")["members"], ["admin1", "eve"])
        AUTH.rename_team("t1", "制作部")
        self.assertEqual(AUTH.team_name("t1"), "制作部")
        eve = AUTH.public(AUTH.get_user("eve"))
        self.assertTrue(AUTH.can_edit({"owner": "admin1", "team": "t1"}, eve))
        self.assertFalse(AUTH.can_own({"owner": "admin1", "team": "t1"}, eve))
        self.assertEqual([x["id"] for x in AUTH.list_teams(eve)], ["t1"])
        AUTH.delete_team("t1")
        self.assertIsNone(AUTH.get_team("t1"))
        self.assertFalse(AUTH.can_edit({"owner": "admin1", "team": "t1"}, eve))

    def test_default_team_join_is_a_setting(self):
        from motto_studio import config as C
        AUTH.add_team("all", "全員", "admin1")
        AUTH.add_user("frank", "Frank", "password1")
        self.assertNotIn("frank", AUTH.get_team("all")["members"])  # v2 の既定：自分だけの空間
        C.put("workspace.join_default_team", True)
        AUTH.add_user("gina", "Gina", "password1")
        self.assertIn("gina", AUTH.get_team("all")["members"])


if __name__ == "__main__":
    unittest.main()
