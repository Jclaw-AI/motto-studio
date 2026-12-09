"""API トークン・/api/v1・MCP（HTTP と標準入出力）"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from tests.test_db_auth import fresh_dir

from motto_studio import assist as A  # noqa: E402
from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import db as DB  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import mcp as MCP  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import server as S  # noqa: E402
from motto_studio import tokens as TK  # noqa: E402


def req(base, method, path, body=None, token=None, cookie=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if cookie:
        h["Cookie"] = cookie
    data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
    r = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None)


class TokensUnit(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")

    def test_create_verify_revoke(self):
        tok, row = TK.create("amy", "script", ["read", "write"], days=30)
        self.assertTrue(tok.startswith("dra_"))
        self.assertNotIn(tok, json.dumps([dict(r) for r in DB.q("SELECT * FROM api_tokens")]))   # 平文は保存しない
        u, scopes, _ = TK.verify(tok)
        self.assertEqual((u["id"], scopes), ("amy", ["read", "write"]))
        self.assertIsNone(TK.verify(tok + "x"))
        with self.assertRaises(KeyError):
            TK.revoke(row["id"], user="boss")                         # 他人のは取り消せない（管理者は user=None で）
        TK.revoke(row["id"], user="amy")
        self.assertIsNone(TK.verify(tok))

    def test_rules(self):
        with self.assertRaises(PermissionError):
            TK.create("amy", "x", ["admin"])
        with self.assertRaises(ValueError):
            TK.create("amy", "x", ["root"])
        tok, row = TK.create("amy", "x", ["read"])
        AUTH.set_disabled("amy", True)
        self.assertIsNone(TK.verify(tok))                             # 止めた人のトークンは使えない
        AUTH.set_disabled("amy", False)
        DB.ex("UPDATE api_tokens SET expires_at='2000-01-01T00:00:00' WHERE id=?", (row["id"],))
        self.assertIsNone(TK.verify(tok))
        tok2, _ = TK.create("boss", "adm", ["admin"])
        AUTH.set_admin("amy", True)
        AUTH.set_admin("boss", False)
        self.assertEqual(TK.verify(tok2)[1], [])                      # 管理者でなくなると admin を失う


class V1(unittest.TestCase):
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
        cls.read_tok, _ = TK.create("amy", "r", ["read"])
        cls.write_tok, _ = TK.create("amy", "w", ["read", "write"])
        cls.bob_tok, _ = TK.create("bob", "b", ["read", "write"])
        cls.admin_tok, _ = TK.create("boss", "a", ["read", "admin"])
        cls.srv = S.QuietServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        P.PROJECTS_DIR, mode_a, mode_f = cls._old
        A.set_mode(mode_a)
        F.set_mode(mode_f)

    def test_auth_and_scopes(self):
        self.assertEqual(req(self.base, "GET", "/api/v1/me")[0], 401)
        self.assertEqual(req(self.base, "GET", "/api/v1/me", token="dra_bogus")[0], 401)
        st, r = req(self.base, "GET", "/api/v1/me", token=self.read_tok)
        self.assertEqual((st, r["user"]["id"], r["scopes"]), (200, "amy", ["read"]))
        self.assertEqual(req(self.base, "POST", "/api/v1/projects", {"concept": "x", "settings": {"studio": "short"}}, token=self.read_tok)[0], 403)
        self.assertEqual(req(self.base, "GET", "/api/admin/users", token=self.write_tok)[0], 403)
        self.assertEqual(req(self.base, "GET", "/api/admin/users", token=self.admin_tok)[0], 200)
        self.assertEqual(req(self.base, "POST", "/api/account/tokens", {"op": "create", "name": "x"}, token=self.write_tok)[0], 403)   # トークンでトークンを増やせない
        self.assertEqual(req(self.base, "POST", "/api/account", {"op": "profile", "name": "x"}, token=self.write_tok)[0], 403)
        self.assertEqual(req(self.base, "GET", "/api/v1/openapi.json", token=self.read_tok)[1]["openapi"], "3.1.0")

    def test_project_flow(self):
        st, r = req(self.base, "POST", "/api/v1/projects", {"concept": "夜勤の店員が謎の客に追い詰められる", "title": "夜勤", "settings": {"studio": "short"}}, token=self.write_tok)
        self.assertEqual(st, 200, r)
        slug = r["slug"]
        self.assertEqual(req(self.base, "POST", "/api/v1/projects", {"concept": "x"}, token=self.write_tok)[0], 403)   # Shot 以外は管理者だけ
        st, r = req(self.base, "GET", "/api/v1/projects", token=self.read_tok)
        self.assertIn(slug, [p["slug"] for p in r["projects"]])
        st, r = req(self.base, "GET", f"/api/v1/projects/{slug}", token=self.read_tok)
        self.assertEqual((st, r["title"], r["owner"]), (200, "夜勤", "amy"))
        self.assertEqual(req(self.base, "GET", f"/api/v1/projects/{slug}", token=self.bob_tok)[0], 403)   # 他人の作品
        self.assertNotIn(slug, [p["slug"] for p in req(self.base, "GET", "/api/v1/projects", token=self.bob_tok)[1]["projects"]])
        self.assertEqual(req(self.base, "GET", "/api/v1/projects/nope", token=self.read_tok)[0], 404)
        self.assertEqual(req(self.base, "GET", f"/api/v1/projects/{slug}/beats", token=self.read_tok)[0], 200)
        st, r = req(self.base, "POST", f"/api/v1/projects/{slug}/assist", {"text": "設定を考えて"}, token=self.write_tok)
        self.assertEqual(st, 200, r)
        end = time.time() + 30
        while time.time() < end:
            st, r = req(self.base, "GET", f"/api/v1/projects/{slug}/assist", token=self.read_tok)
            if not r["busy"]:
                break
            time.sleep(0.5)
        self.assertFalse(r["busy"])
        self.assertTrue(any(m["role"] == "assistant" for m in r["messages"]))
        self.assertEqual(req(self.base, "POST", f"/api/v1/projects/{slug}/generate", {"step": "nope"}, token=self.write_tok)[0], 400)
        self.assertEqual(req(self.base, "GET", "/api/v1/jobs/abc123", token=self.read_tok)[0], 404)
        st, r = req(self.base, "GET", "/api/v1/usage", token=self.read_tok)
        self.assertEqual(st, 200)

    def test_mcp_http(self):
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, token=self.read_tok)
        self.assertEqual((st, r["result"]["protocolVersion"], r["result"]["serverInfo"]["name"]), (200, "2025-06-18", "motto-studio"))
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, token=self.read_tok)
        self.assertEqual(st, 202)
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=self.read_tok)
        self.assertIn("ask_assistant", [t["name"] for t in r["result"]["tools"]])
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 21, "method": "tools/call", "params": {"name": "get_costs", "arguments": {}}}, token=self.read_tok)
        self.assertEqual(st, 200)                                       # 成本（読むだけのトークンでも見られる）
        costs = json.loads(r["result"]["content"][0]["text"])
        self.assertFalse(r["result"].get("isError"))
        self.assertIn("projects", costs)
        self.assertIn("total_usd", costs)
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}}, token=self.read_tok)
        self.assertEqual(r["result"]["structuredContent"]["user"]["id"], "amy")
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "create_project", "arguments": {"concept": "x", "settings": {"studio": "short"}}}}, token=self.read_tok)
        self.assertTrue(r["result"]["isError"])                       # 読むだけのトークンでは作れない
        self.assertIn("403", r["result"]["content"][0]["text"])
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 5, "method": "nope"}, token=self.read_tok)
        self.assertEqual(r["error"]["code"], -32601)
        self.assertEqual(req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 401)

    def test_automation_endpoints_and_tools(self):
        """Claude に全自動で任せるための口：進み具合・完成した動画・直す・次の話・公開"""
        st, r = req(self.base, "POST", "/api/v1/projects", {"concept": "夜勤の店員", "title": "夜勤", "settings": {"studio": "short"}, "start": False}, token=self.write_tok)
        self.assertEqual(st, 200, r)
        slug = r["slug"]
        st, r = req(self.base, "GET", f"/api/v1/projects/{slug}/status", token=self.read_tok)
        self.assertEqual(st, 200, r)
        for k in ("phase", "eta_minutes", "episodes", "all_episodes_done", "suggested_next", "page_url", "publish"):
            self.assertIn(k, r)
        self.assertTrue(r["page_url"].endswith(f"/?slug={slug}"))
        self.assertEqual(req(self.base, "GET", f"/api/v1/projects/{slug}/status", token=self.bob_tok)[0], 403)        # 他人の作品
        # 完成した回を 1 つ置く（話 1 の第 1 回）
        def put(pj):
            pj["episodes"] = [{"id": "ep1", "n": 1, "title_ja": "一", "scenes": [{"id": "s1"}]}]
            pj["short_rounds"] = [{"n": 1, "ep": "ep1", "file": "exports/r1.mp4", "at": "2026-11-11T10:00:00"}]
        P.update_fresh(slug, put)
        (P.PROJECTS_DIR / slug / "exports").mkdir(parents=True, exist_ok=True)
        (P.PROJECTS_DIR / slug / "exports" / "r1.mp4").write_bytes(b"x")
        st, r = req(self.base, "GET", f"/api/v1/projects/{slug}/videos", token=self.read_tok)
        self.assertEqual((st, r["episodes"][0]["ready"], r["episodes"][0]["version"]), (200, True, 1), r)
        self.assertTrue(r["episodes"][0]["url"].endswith(f"/api/file?path={slug}/exports/r1.mp4"))
        import urllib.request
        rq = urllib.request.Request(f"{self.base}/api/file?path={slug}/exports/r1.mp4", headers={"Authorization": "Bearer " + self.read_tok})
        with urllib.request.urlopen(rq) as resp:
            self.assertEqual((resp.status, resp.read()), (200, b"x"))                                                # トークンで動画も取れる
        self.assertEqual(req(self.base, "POST", f"/api/v1/projects/{slug}/fix", {"items": [{"beat": 99, "text": "x"}]}, token=self.write_tok)[0], 409)
        self.assertEqual(req(self.base, "POST", f"/api/v1/projects/{slug}/fix", {"items": [{"beat": 1}]}, token=self.read_tok)[0], 403)
        st, r = req(self.base, "POST", f"/api/v1/projects/{slug}/publish", {"target": "nope"}, token=self.write_tok)
        self.assertEqual(st, 409)                                                                                      # 無い発行先
        self.assertEqual(req(self.base, "POST", f"/api/v1/projects/{slug}/publish", {}, token=self.read_tok)[0], 403)
        st, r = req(self.base, "POST", f"/api/v1/projects/{slug}/publish", {}, token=self.write_tok)
        self.assertEqual((st, r.get("target"), r.get("episodes")), (200, "local", 1), r)                              # 既定はローカルへの書き出し
        from motto_studio import publishers as PUB
        for _ in range(100):
            if PUB.status(slug).get("status") != "running":
                break
            time.sleep(0.02)
        self.assertEqual(PUB.status(slug)["status"], "done", PUB.status(slug))
        self.assertTrue((P.PROJECTS_DIR / slug / "publish" / "ep001.mp4").exists())
        st, r = req(self.base, "GET", f"/api/v1/projects/{slug}/status", token=self.read_tok)
        self.assertEqual(r["publish"]["published_episodes"], ["1"])
        st, r = req(self.base, "GET", "/api/v1/publishers", token=self.read_tok)
        self.assertIn("local", [x["id"] for x in r["publishers"]])
        self.assertEqual(req(self.base, "POST", f"/api/v1/projects/{slug}/next", {"count": 2}, token=self.write_tok)[0], 404)   # 「次の話を作る」は外した（原作から一発で仕上げる）
        # MCP からも同じ
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, token=self.read_tok)
        names = [t["name"] for t in r["result"]["tools"]]
        for n in ("get_status", "get_videos", "request_fix", "publish_to_motto"):
            self.assertIn(n, names)
        self.assertNotIn("make_next_episodes", names)
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "get_videos", "arguments": {"slug": slug}}}, token=self.read_tok)
        self.assertEqual(r["result"]["structuredContent"]["episodes"][0]["ready"], True)
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 11, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, token=self.read_tok)
        self.assertIn("get_status every few minutes", r["result"]["instructions"])

    def _mcp(self, name, args, token=None):
        st, r = req(self.base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, token=token or self.write_tok)
        return r["result"]

    def test_full_api_through_mcp(self):
        """画面でできることは全部 MCP から：一覧・何でも呼べる口・ファイル・ブラウザの入口（権限は画面と同じ）"""
        r = self._mcp("api_catalog", {"query": "bgm"})["structuredContent"]
        self.assertTrue(any(e["path"] == "/api/project/{slug}/short_bgm" and "rel" in e["ui_example"] for e in r["endpoints"]), r)
        self.assertFalse(any(e["admin"] for e in self._mcp("api_catalog", {})["structuredContent"]["endpoints"]))   # 管理者でなければ管理の口は出さない
        self.assertTrue(any(e["admin"] for e in self._mcp("api_catalog", {}, token=self.admin_tok)["structuredContent"]["endpoints"]))
        st, r = req(self.base, "POST", "/api/v1/projects", {"concept": "x", "title": "全部", "settings": {"studio": "short"}, "start": False}, token=self.write_tok)
        slug = r["slug"]
        r = self._mcp("api_request", {"method": "GET", "path": f"/api/project/{slug}"})
        self.assertEqual(r["structuredContent"]["project"]["title_ja"], "全部")
        r = self._mcp("api_request", {"method": "POST", "path": f"/api/project/{slug}/archive", "body": {"archived": True}})
        self.assertFalse(r.get("isError"), r)
        self.assertTrue(P.load(slug).get("archived"))
        r = self._mcp("api_request", {"method": "GET", "path": f"/api/project/{slug}"}, token=self.bob_tok)
        self.assertTrue(r["isError"]) and self.assertIn("403", r["content"][0]["text"])                     # 他人の作品は画面と同じく見られない
        r = self._mcp("api_request", {"method": "POST", "path": f"/api/project/{slug}/archive", "body": {"archived": False}}, token=self.read_tok)
        self.assertIn("403", r["content"][0]["text"])                                                         # 読むだけのトークンでは変えられない
        for bad in ("/api/project/{slug}", "/mcp", "/api/login", "/api/logout"):
            self.assertTrue(self._mcp("api_request", {"method": "GET", "path": bad})["isError"], bad)
        r = self._mcp("api_request", {"method": "GET", "path": "/api/admin/users"})
        self.assertIn("403", r["content"][0]["text"])                                                         # 管理の口は admin の範囲が要る
        import base64
        r = self._mcp("api_upload", {"path": f"/api/project/{slug}/short_bgm_upload", "filename": "a.mp3", "content_base64": base64.b64encode(b"not audio").decode()})
        self.assertTrue(r["isError"])                                                                         # 届いて、中身を確かめて断られた
        self.assertNotIn("Motto Studio に届きません", r["content"][0]["text"])
        # 1 回だけのブラウザのログイン
        r = self._mcp("browser_login_link", {"next": f"/?slug={slug}"})["structuredContent"]
        self.assertIn("/login/link?c=", r["url"])
        self.assertTrue(r["url"].startswith(self.base + "/login/link"), r["url"])                              # 外から見た住所（MCP の中の折り返しの住所ではない）
        link = r["url"].split("127.0.0.1", 1)[-1].split("/", 1)[1]
        import http.client
        host, port = self.base.split("//")[1].split(":")
        c = http.client.HTTPConnection(host, int(port))
        c.request("GET", "/" + link)
        resp = c.getresponse()
        cookie = resp.getheader("Set-Cookie") or ""
        self.assertEqual((resp.status, resp.getheader("Location")), (302, f"/?slug={slug}"))
        self.assertIn("motto_sid=", cookie)
        sid = cookie.split("motto_sid=", 1)[1].split(";", 1)[0]
        self.assertEqual(req(self.base, "GET", "/api/me", cookie="motto_sid=" + sid)[1]["me"]["id"], "amy")
        c = http.client.HTTPConnection(host, int(port))
        c.request("GET", "/" + link)                                                                            # 2 回目は使えない
        resp = c.getresponse()
        self.assertEqual((resp.status, resp.getheader("Location"), resp.getheader("Set-Cookie")), (302, "/login", None))
        evil = self._mcp("browser_login_link", {"next": "//evil.example.com/"})["structuredContent"]["url"]
        self.assertIn("next=/", evil)
        self.assertNotIn("evil", evil)

    def test_mcp_links_use_public_address(self):
        """前段のプロキシの後ろでも、MCP が返すリンクは外から見た住所（https://公開の名前）になる"""
        import http.client
        host, port = self.base.split("//")[1].split(":")
        c = http.client.HTTPConnection(host, int(port))
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "browser_login_link", "arguments": {}}})
        c.request("POST", "/mcp", body, {"Content-Type": "application/json", "Authorization": "Bearer " + self.write_tok,
                                         "Host": "motto.example.test", "X-Forwarded-Proto": "https"})
        r = json.loads(c.getresponse().read())
        c.close()
        self.assertTrue(r["result"]["structuredContent"]["url"].startswith("https://motto.example.test/login/link?c="), r)

    def test_mcp_stdio(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}}]
        env = dict(os.environ, MOTTO_URL=self.base, MOTTO_TOKEN=self.read_tok)
        r = subprocess.run([sys.executable, "-m", "motto_studio", "mcp"], input="\n".join(json.dumps(m) for m in msgs) + "\nnot json\n",
                           capture_output=True, text=True, timeout=60, env=env, cwd=str(P.ROOT))
        out = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
        self.assertEqual(len(out), 3, r.stderr[-500:])
        self.assertEqual(out[0]["result"]["protocolVersion"], MCP.SUPPORTED[0])
        self.assertIn("projects", out[1]["result"]["structuredContent"])
        self.assertEqual(out[2]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
