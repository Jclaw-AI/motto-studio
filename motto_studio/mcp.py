"""MCP（Model Context Protocol）の口。Claude などの AI ツールから Motto Studio を操作する。

2 つの使い方：
  1. HTTP：Motto Studio のサーバーの POST /mcp（Authorization: Bearer dra_…）。リモートの AI ツールから
  2. stdio：python -m motto_studio mcp --url https://… --token dra_…（または環境変数 MOTTO_URL・MOTTO_TOKEN）。手元の AI ツールから
どちらも中身は /api/v1 を同じトークンで呼ぶだけ（権限・範囲・上限は API と同じ）。依存は標準ライブラリだけ。
"""
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "motto-studio", "version": "2"}
INSTRUCTIONS = """Motto Studio turns a story into a short vertical drama (9:16, about 1–3 minutes per episode). Production runs on the server by itself; your job is to start it, watch it, check the result and decide what to do next.

Fully automatic run:
1. whoami — check quota left. If the user has not given a story, ask for one (they must have the right to use it).
2. create_project with source_text (the story) and, optionally, settings such as {"make_until": N} to make only episodes 1..N (default: every episode of the story) and {"target_seconds": 120} per episode. To make more later, POST /api/project/{slug}/autopilot {"op": "upto", "n": M}. The server then writes the script, makes reference images, writes prompts and generates every video on its own. Do not call generate or ask_assistant to drive these steps.
3. get_status every few minutes (production takes tens of minutes to hours; eta_minutes is an estimate). Do not poll faster than once a minute. Follow suggested_next: wait, review_videos, or check_stopped.
4. When all_episodes_done is true: get_videos for the finished episode links and give them to the user. If the user asked you to judge quality, use get_beats for what each beat shows.
5. If something must change: request_fix with the beat numbers and what to change (one episode per call). A new version appears when done; check get_status.
6. publish_to_motto only when the user has asked to publish. Published episodes cannot be withdrawn.

Hands-off factory: the story library (POST /api/library {op:"add", title, text, rights:true}) plus the factory (POST /api/factory {enabled:true, min_score, daily_cap, publish}) produce, score (story 40 + video 40 + watch 20), fix and publish stories one by one on the server, and notify the user. Use this when the user wants many works made without supervision; GET /api/library shows progress.

Everything else the web page can do (subtitles, BGM, speed, thumbnails, assets, looks, voices, episodes, sharing, tags, Studio and Film projects…): call api_catalog with a keyword, read the endpoint's ui_example (the exact body the page sends), then call api_request (or api_upload for files). Permissions are the user's own, the same as in the web page. If something truly needs the page and you can control a browser, browser_login_link opens it signed in.

Rules: every generation uses the user's monthly quota; if a call fails because of quota or a missing model provider, stop and tell the user (an admin must fix it). If get_status shows phase "stopped", report the note to the user instead of retrying blindly. The project's AI assistant (ask_assistant) is for edits to the script or project that no other tool covers; it answers in Japanese by default but understands any language."""


class APIError(Exception):
    def __init__(self, status, message, payload=None):
        super().__init__(message)
        self.status, self.payload = status, payload


class Client:
    """/api/v1 を呼ぶ（トークンを付ける）"""
    def __init__(self, base, token=None, insecure_local=False, headers=None):
        self.base, self.token, self.headers = base.rstrip("/"), token, {k: v for k, v in (headers or {}).items() if v}
        self.ctx = None
        if insecure_local and self.base.startswith("https://127.0.0.1"):   # サーバー自身への折り返し（自己署名の証明書）
            self.ctx = ssl.create_default_context()
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def call(self, method, path, body=None, query=None, timeout=60):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        h = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "motto-mcp/2"}
        h.update(self.headers)
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as r:
                raw, ctype = r.read(), r.headers.get("Content-Type") or ""
                if "json" in ctype or not raw:
                    return json.loads(raw or b"{}")
                if ctype.startswith("text/"):                          # 文字（脚本の書き出し・ヘルプなど）
                    return {"content_type": ctype, "text": raw.decode("utf-8", "replace")}
                return {"content_type": ctype, "bytes": len(raw), "note": "Binary file. Download it with the same Authorization header, or open it in the web page."}
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except ValueError:
                payload = {}
            raise APIError(e.code, payload.get("error") or f"HTTP {e.code}", payload)
        except urllib.error.URLError as e:
            raise APIError(0, f"Motto Studio に届きません: {e.reason}")

    def upload(self, path, field, filename, data, content_type, fields=None, timeout=300):
        """multipart/form-data で 1 つのファイル（と、ほかの欄）を送る。応答は JSON"""
        import uuid
        b = "----Motto Studio" + uuid.uuid4().hex
        parts = []
        for k, v in (fields or {}).items():
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        safe = str(filename).replace('"', "").replace("\r", "").replace("\n", "")
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{safe}"\r\nContent-Type: {content_type}\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{b}--\r\n".encode())
        h = {"Content-Type": f"multipart/form-data; boundary={b}", "Accept": "application/json", "User-Agent": "motto-mcp/2"}
        h.update({k: v for k, v in self.headers.items() if k.lower() != "content-type"})
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=b"".join(parts), method="POST", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as r:
                raw = r.read()
                try:
                    return json.loads(raw or b"{}")
                except ValueError:
                    return {"ok": True, "bytes": len(raw)}
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except ValueError:
                payload = {}
            raise APIError(e.code, payload.get("error") or f"HTTP {e.code}", payload)
        except urllib.error.URLError as e:
            raise APIError(0, f"Motto Studio に届きません: {e.reason}")


S = {"type": "string"}
SLUG = {"type": "string", "description": "Project id (slug), e.g. from list_projects"}


def _obj(props, req=()):
    return {"type": "object", "properties": props, "required": list(req), "additionalProperties": False}


TOOLS = [
    {"name": "whoami", "description": "Current user, token scopes and this month's usage/quota.", "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "list_projects", "description": "List projects the user can see.", "inputSchema": _obj({"archived": {"type": "boolean"}}), "annotations": {"readOnlyHint": True}},
    {"name": "get_project", "description": "Project summary: title, concept, settings, episodes, asset counts, beat progress, spend.", "inputSchema": _obj({"slug": SLUG}, ["slug"]), "annotations": {"readOnlyHint": True}},
    {"name": "get_beats", "description": "Beats (one video clip each): action, generation prompt, video status, adopted clip URL.", "inputSchema": _obj({"slug": SLUG}, ["slug"]), "annotations": {"readOnlyHint": True}},
    {"name": "create_project", "description": "Create a Shot project. Pass source_text (a story you have the right to use) to adapt it: the pipeline then starts automatically (script, assets, videos). Without source_text it creates an empty project from a concept (settings.studio='short').",
     "inputSchema": _obj({"source_text": S, "source_name": S, "concept": S, "title": S, "settings": {"type": "object"}, "start": {"type": "boolean"}})},
    {"name": "ask_assistant", "description": "Send a request to the project's AI assistant (it plans, writes the script and edits the project). Waits up to wait_seconds for the reply.",
     "inputSchema": _obj({"slug": SLUG, "text": S, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 600}}, ["slug", "text"])},
    {"name": "assistant_status", "description": "Whether the assistant is still working, plus the latest messages.",
     "inputSchema": _obj({"slug": SLUG, "tail": {"type": "integer", "minimum": 1, "maximum": 200}}, ["slug"]), "annotations": {"readOnlyHint": True}},
    {"name": "stop_assistant", "description": "Stop the assistant's current work.", "inputSchema": _obj({"slug": SLUG}, ["slug"])},
    {"name": "generate", "description": "Start generation (uses quota): step assets (reference images), boards (storyboards) or video (beats). If a video exceeds the budget the result asks for confirmation; call again with confirm=true only after the user agrees.",
     "inputSchema": _obj({"slug": SLUG, "step": {"type": "string", "enum": ["assets", "boards", "video"]}, "cuts": {"type": "array", "items": {"type": "integer"}},
                          "force": {"type": "boolean"}, "confirm": {"type": "boolean"}}, ["slug", "step"])},
    {"name": "job_status", "description": "Status and recent log of a generation job.", "inputSchema": _obj({"job_id": S}, ["job_id"]), "annotations": {"readOnlyHint": True}},
    {"name": "usage", "description": "This month's usage by task, and quota left.", "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "get_costs", "description": "Cost of your projects at list price (usage × price table, recorded when generated): per project and per episode, split into video, image, language model; with clips, seconds, cost per clip and per minute. Pass slug for one project.",
     "inputSchema": _obj({"slug": SLUG}), "annotations": {"readOnlyHint": True}},
    {"name": "get_status", "description": "Production status of a Shot project: overall phase, estimated minutes left, each episode's phase and beat counts, fixes, Motto publishing, and suggested_next (wait / review_videos / check_stopped). Call every few minutes while production runs.",
     "inputSchema": _obj({"slug": SLUG}, ["slug"]), "annotations": {"readOnlyHint": True}},
    {"name": "get_videos", "description": "The latest finished video of each episode, with a link (opens in a browser where the user is signed in to Motto Studio) and the project page link.",
     "inputSchema": _obj({"slug": SLUG}, ["slug"]), "annotations": {"readOnlyHint": True}},
    {"name": "request_fix", "description": "Regenerate parts of a finished episode. items: beats of ONE episode, each with what to change (text) and/or common fixes (presets). If production is still running the fix is queued.",
     "inputSchema": _obj({"slug": SLUG, "items": {"type": "array", "minItems": 1, "items": {"type": "object", "additionalProperties": False, "required": ["beat"], "properties": {
         "beat": {"type": "integer", "description": "Beat number (n) from get_beats"},
         "text": {"type": "string", "description": "What to change, e.g. 'she looks out of the window before speaking'"},
         "presets": {"type": "array", "items": {"type": "string", "enum": ["no_extra", "no_wide", "in_place", "no_lens", "closer", "no_dup", "no_smile", "no_move"]},
                     "description": "no_extra: remove extra people; no_wide: no wide shot; in_place: start in position; no_lens: no looking into the lens; closer: tighter close-up; no_dup: same person twice; no_smile: no smiling; no_move: no extra movement"}}}}}, ["slug", "items"])},
    {"name": "api_catalog", "description": "List every endpoint the Motto Studio web app uses (method, path, a note, and ui_example: the exact body the web page sends). Use it to find how to do anything the dedicated tools do not cover. Filter with query, e.g. 'bgm', 'subtitle', 'assets', 'episodes'.",
     "inputSchema": _obj({"query": S, "area": {"type": "string", "enum": ["project", "general", "account", "v1", "admin"]}}), "annotations": {"readOnlyHint": True}},
    {"name": "api_request", "description": "Call any Motto Studio web-app endpoint as the signed-in user (same permissions as the web page). path starts with /api/ and may contain a query string; {slug} etc. must be filled in. body is JSON for POST. Returns the JSON response (large responses are cut; use max_chars).",
     "inputSchema": _obj({"method": {"type": "string", "enum": ["GET", "POST"]}, "path": S, "body": {"type": "object"}, "max_chars": {"type": "integer", "minimum": 1000, "maximum": 400000}}, ["method", "path"]),
     "annotations": {"destructiveHint": True}},
    {"name": "api_upload", "description": "Upload a file to an endpoint that takes multipart form data (e.g. asset images, BGM, voice samples). content_base64 is the file; field is the form field name (usually 'file'); fields are extra form fields.",
     "inputSchema": _obj({"path": S, "filename": S, "content_base64": S, "content_type": S, "field": S, "fields": {"type": "object"}}, ["path", "filename", "content_base64"])},
    {"name": "browser_login_link", "description": "Last resort when a task needs the web page itself (only if you can control a browser): returns a one-time link (valid 120 s) that opens Motto Studio signed in as this user. Never show the link to anyone else.",
     "inputSchema": _obj({"next": {"type": "string", "description": "Page to open after signing in, e.g. /?slug=<slug> or /admin"}})},
    {"name": "publish_to_motto", "description": "Publish the finished episodes that are not yet on Motto (the work and episodes are registered automatically). Only when the user has asked to publish: published episodes cannot be withdrawn.",
     "inputSchema": _obj({"slug": SLUG}, ["slug"]), "annotations": {"destructiveHint": True}},
]


def _assistant_digest(st, n=6):
    msgs = st.get("messages") or []
    keep = [{"role": m.get("role"), "text": (m.get("text") or "")[:4000]} for m in msgs if m.get("role") in ("assistant", "system", "error")][-n:]
    return {"busy": st.get("busy"), "run": st.get("run"), "messages": keep}


def run_tool(client, name, args):
    """ツールを 1 つ実行して JSON にできる結果を返す（APIError はそのまま上げる）"""
    a = args or {}
    q = urllib.parse.quote
    if name == "whoami":
        return client.call("GET", "/api/v1/me")
    if name == "list_projects":
        return client.call("GET", "/api/v1/projects", query={"archived": "1"} if a.get("archived") else None)
    if name == "get_project":
        return client.call("GET", f"/api/v1/projects/{q(a['slug'])}")
    if name == "get_beats":
        return client.call("GET", f"/api/v1/projects/{q(a['slug'])}/beats")
    if name == "create_project":
        body = {"concept": a.get("concept"), "title": a.get("title"), "settings": a.get("settings")}
        if a.get("source_text"):
            body["original"] = {"name": a.get("source_name") or "source.txt", "text": a["source_text"]}
        if "start" in a:
            body["start"] = a["start"]
        return client.call("POST", "/api/v1/projects", body)
    if name == "ask_assistant":
        slug = q(a["slug"])
        client.call("POST", f"/api/v1/projects/{slug}/assist", {"text": a["text"], "label": "MCP"})
        wait = int(a.get("wait_seconds", 120))
        end = time.time() + wait
        st = client.call("GET", f"/api/v1/projects/{slug}/assist", query={"tail": 40})
        while st.get("busy") and time.time() < end:
            time.sleep(min(5, max(0.2, end - time.time())))
            st = client.call("GET", f"/api/v1/projects/{slug}/assist", query={"tail": 40})
        out = _assistant_digest(st)
        if st.get("busy"):
            out["note"] = "The assistant is still working. Call assistant_status later."
        return out
    if name == "assistant_status":
        return _assistant_digest(client.call("GET", f"/api/v1/projects/{q(a['slug'])}/assist", query={"tail": int(a.get("tail") or 20)}), n=int(a.get("tail") or 6))
    if name == "stop_assistant":
        return _assistant_digest(client.call("POST", f"/api/v1/projects/{q(a['slug'])}/assist/stop"))
    if name == "generate":
        body = {k: a[k] for k in ("step", "cuts", "force", "confirm") if k in a}
        try:
            return client.call("POST", f"/api/v1/projects/{q(a['slug'])}/generate", body)
        except APIError as e:
            if e.status == 409 and (e.payload or {}).get("confirm"):
                return {"needs_confirmation": e.payload["confirm"], "note": "Over budget. Ask the user, then call generate again with confirm=true."}
            raise
    if name == "job_status":
        return client.call("GET", f"/api/v1/jobs/{q(a['job_id'])}", query={"tail": 20})
    if name == "usage":
        return client.call("GET", "/api/v1/usage")
    if name == "get_costs":                                              # 自分の作品の費用（費用の集計と同じ定価。MCP からも費用を見られるように）
        d = client.call("GET", "/api/account/costs")
        if a.get("slug"):
            d = dict(d, projects=[p for p in d.get("projects") or [] if p.get("slug") == a["slug"]])
            if not d["projects"]:
                d["note"] = "No cost recorded for this project yet (or you cannot see it)."
        return d
    if name == "get_status":
        return client.call("GET", f"/api/v1/projects/{q(a['slug'])}/status")
    if name == "get_videos":
        return client.call("GET", f"/api/v1/projects/{q(a['slug'])}/videos")
    if name == "request_fix":
        return client.call("POST", f"/api/v1/projects/{q(a['slug'])}/fix", {"items": a["items"]})
    if name == "publish_to_motto":
        return client.call("POST", f"/api/v1/projects/{q(a['slug'])}/publish", {})
    if name == "api_catalog":
        query = {k: v for k, v in (("q", a.get("query")), ("area", a.get("area"))) if v}
        return client.call("GET", "/api/v1/catalog", query=query or None)
    if name == "api_request":
        path = str(a["path"])
        if not path.startswith("/api/") or "{" in path or "/api/login" in path or path.startswith("/api/logout"):
            raise APIError(400, "path must start with /api/, have every {placeholder} filled in, and not be login/logout")
        res = client.call(a["method"], path, a.get("body") if a["method"] == "POST" else None)
        text = json.dumps(res, ensure_ascii=False)
        limit = int(a.get("max_chars") or 60000)
        if len(text) > limit:
            return {"truncated": True, "chars": len(text), "head": text[:limit], "note": "Response cut. Ask for a narrower endpoint or raise max_chars."}
        return res
    if name == "api_upload":
        import base64
        path = str(a["path"])
        if not path.startswith("/api/") or "{" in path:
            raise APIError(400, "path must start with /api/ with every {placeholder} filled in")
        return client.upload(path, a.get("field") or "file", a["filename"], base64.b64decode(a["content_base64"]), a.get("content_type") or "application/octet-stream", a.get("fields") or {})
    if name == "browser_login_link":
        return client.call("POST", "/api/v1/login_link", {"next": a.get("next") or "/"})
    raise KeyError(name)


def handle(msg, client):
    """JSON-RPC の 1 通を処理して応答（通知なら None）"""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:                                                    # 通知（notifications/initialized など）
        return None

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, message):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    if method == "initialize":
        want = params.get("protocolVersion")
        return ok({"protocolVersion": want if want in SUPPORTED else SUPPORTED[0], "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return err(-32602, f"Unknown tool: {name}")
        try:
            res = run_tool(client, name, params.get("arguments") or {})
            return ok({"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "structuredContent": res if isinstance(res, dict) else {"result": res}})
        except APIError as e:
            return ok({"content": [{"type": "text", "text": f"Motto Studio error ({e.status}): {e}"}], "isError": True})
        except KeyError as e:
            return ok({"content": [{"type": "text", "text": f"Missing argument: {e}"}], "isError": True})
    return err(-32601, f"Method not found: {method}")


def handle_payload(payload, client):
    """HTTP の本文（1 通か配列）→ 応答（配列・1 通・None）"""
    if isinstance(payload, list):
        out = [r for r in (handle(m, client) for m in payload if isinstance(m, dict)) if r is not None]
        return out or None
    if not isinstance(payload, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    return handle(payload, client)


def serve_stdio(url=None, token=None):
    """標準入出力で MCP を話す（1 行 1 通の JSON）"""
    url = url or os.environ.get("MOTTO_URL") or "http://127.0.0.1:8770"
    token = token or os.environ.get("MOTTO_TOKEN")
    client = Client(url, token)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle_payload(msg, client)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
