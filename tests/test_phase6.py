"""画面のファイルの圧縮・再検証、額度のバッジ、管理画面の点検と成本中心の API"""
import gzip
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from tests.test_db_auth import fresh_dir
from tests.test_routes import Client

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import config as C  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import server as S  # noqa: E402


class Phase6(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        P.PROJECTS_DIR = cls._old

    def login(self, uid):
        c = Client(self.base)
        self.assertEqual(c.call("POST", "/api/login", {"id": uid, "password": "password1"})[0], 200)
        return c

    def test_static_gzip_and_revalidate(self):
        req = urllib.request.Request(self.base + "/login", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req) as r:
            body, etag = r.read(), r.headers["ETag"]
            self.assertEqual(r.headers["Content-Encoding"], "gzip")
            self.assertEqual(r.headers["Cache-Control"], "no-cache")
        self.assertIn(b"<html", gzip.decompress(body).lower())
        req = urllib.request.Request(self.base + "/login", headers={"If-None-Match": etag})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 304)

    def test_quota_badge_data(self):
        c = self.login("amy")
        self.assertIsNone(c.call("GET", "/api/projects")[1]["quota"])        # 上限なし
        C.put("quota.default_gen_month", 10)
        q = c.call("GET", "/api/projects")[1]["quota"]
        self.assertEqual((q["quota"]["gen_month"], q["left"]["gens"]), (10, 10))
        self.assertIsNone(self.login("boss").call("GET", "/api/projects")[1]["quota"])   # 管理者は出さない
        C.put("quota.default_gen_month", None)

    def test_checklist_and_cost(self):
        self.assertEqual(self.login("amy").call("GET", "/api/admin/checklist")[0], 403)
        c = self.login("boss")
        st, r = c.call("GET", "/api/admin/checklist")
        self.assertEqual(st, 200)
        keys = {i["key"]: i["ok"] for i in r["items"]}
        self.assertTrue(keys["chk.users"])
        self.assertIn("chk.cost", keys)


if __name__ == "__main__":
    unittest.main()


class Pwa(unittest.TestCase):
    """PWA（ホーム画面に置く）：manifest・Service Worker・アイコンはログイン前でも届く。画面はそれを指している"""

    def test_files_and_links(self):
        import json as _json
        from pathlib import Path
        st = Path(__file__).resolve().parent.parent / "static"
        m = _json.loads((st / "pwa" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual((m["display"], m["start_url"], m["scope"]), ("standalone", "/", "/"))
        for ic in m["icons"]:
            self.assertTrue((st / ic["src"].lstrip("/")).is_file(), ic["src"])
        self.assertIn("maskable", [ic["purpose"] for ic in m["icons"]])
        sw = (st / "pwa" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("/offline.html", sw)
        self.assertNotIn("/api/", sw)                                # API・作品の中身は保存しない
        for page in ("index.html", "login.html", "v2/admin.html", "v2/account.html"):
            self.assertIn('rel="manifest"', (st / page).read_text(encoding="utf-8"), page)

    def test_served_without_login(self):
        import threading
        import urllib.request
        from tests.test_db_auth import fresh_dir
        from motto_studio import auth as AUTH, server as S
        fresh_dir()
        AUTH.add_user("pwa_u", "P", "password1")
        srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            for path, ct in (("/manifest.webmanifest", "application/manifest+json"), ("/sw.js", "text/javascript"), ("/offline.html", "text/html"), ("/pwa/icon-192.png", "image/png")):
                with urllib.request.urlopen(base + path) as r:
                    self.assertEqual(r.status, 200, path)
                    self.assertTrue(r.headers["Content-Type"].startswith(ct), path)
        finally:
            srv.shutdown()
            srv.server_close()
