"""動いている Motto Studio を外から通しで確かめる（E2E）。標準ライブラリだけ。
    python3 tools/e2e_v2.py --base http://localhost:8770 --env ./.env [--keep]
管理者のパスワードは --env のファイル（MOTTO_ADMIN_ID・MOTTO_ADMIN_PASSWORD）から読み、表示しない。
試験用のユーザー（e2e_…）はこの実行で作り、パスワードは --env のファイルと同じフォルダの .e2e_users に残す（表示しない）。
mock モードの環境で使う（生成は疑似・課金なし）。変えた設定は最後に元に戻す。"""
import argparse
import gzip
import http.cookiejar
import json
import os
import pathlib
import secrets
import sys
import time
import urllib.error
import urllib.request

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  — {detail}" if detail and not ok else ""), flush=True)
    return ok


class Client:
    def __init__(self, base, token=None):
        self.base, self.token = base.rstrip("/"), token
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method, path, body=None, headers=None, raw=False, timeout=60):
        h = {"Content-Type": "application/json", **(headers or {})}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.op.open(req, timeout=timeout) as r:
                b = r.read()
                return r.status, (b if raw else (json.loads(b) if b else None)), dict(r.headers)
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                return e.code, json.loads(b) if b else None, dict(e.headers)
            except ValueError:
                return e.code, b, dict(e.headers)


def env_file(path):
    out = {}
    for line in pathlib.Path(os.path.expanduser(path)).read_text(encoding="utf-8").splitlines():
        k, _, v = line.partition("=")
        if k.strip():
            out[k.strip()] = v.strip()
    return out


STORY = """夜勤の始まりは、いつも同じ音だった。自動ドアが開き、冷たい風と一緒に、紺のコートの老人が入ってくる。
老人は毎晩二時に缶コーヒーを一本だけ買い、釣り銭を必ず募金箱に入れて帰っていった。店員の真奈は、その背中を見送るのが少しだけ好きだった。
ある晩、老人はコーヒーを買わなかった。代わりに、古い写真を一枚、レジの上に置いた。「この店がまだ酒屋だったころの写真です。私の店でした」
写真の中では、若い男が同じ場所に立って笑っていた。真奈は言葉を探したが、老人はもう背を向けていた。
次の晩、老人は来なかった。その次の晩も。三日目、真奈は募金箱の底に、小さな封筒を見つけた。
封筒には一行だけ書いてあった。「店を、温かい場所のままにしてくれてありがとう」
真奈はその夜、二時になると、缶コーヒーを一本、自分のために買った。釣り銭は、募金箱に入れた。"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--keep", action="store_true", help="試験で作ったユーザー・作品を残す")
    ap.add_argument("--wait", type=int, default=420, help="動画ができるまで待つ秒数")
    a = ap.parse_args()
    env = env_file(a.env)
    base = a.base.rstrip("/")

    # ---- 1. 画面のファイル・辞書 -------------------------------------------------
    st, body, hd = Client(base).call("GET", "/i18n/en.json", headers={"Accept-Encoding": "gzip"}, raw=True)
    check("static: en.json gzip", st == 200 and hd.get("Content-Encoding") == "gzip")
    en = json.loads(gzip.decompress(body))
    zh = Client(base).call("GET", "/i18n/zh.json")[1]
    check("i18n: zh and en have the same keys", set(en["exact"]) == set(zh["exact"]), f"{len(en['exact'])} vs {len(zh['exact'])}")
    st, _, _ = Client(base).call("GET", "/i18n/en.json", headers={"If-None-Match": hd.get("ETag", "")})
    check("static: 304 on revalidate", st == 304, str(st))
    check("auth: API needs login", Client(base).call("GET", "/api/v1/me")[0] == 401)

    # ---- 2. 管理者 ---------------------------------------------------------------
    adm = Client(base)
    st, r, _ = adm.call("POST", "/api/login", {"id": env["MOTTO_ADMIN_ID"], "password": env["MOTTO_ADMIN_PASSWORD"]})
    if not check("admin: login", st == 200, str(st)):
        return finish()
    st, r, _ = adm.call("GET", "/api/admin/checklist")
    check("admin: checklist", st == 200 and r["total"] == 6, str(r)[:120])
    orig = {s["key"]: s for s in adm.call("GET", "/api/admin/settings")[1]["settings"]}
    check("admin: settings list", "quota.default_gen_month" in orig and "cost.jpy_per_usd" in orig)
    for tab in ("users", "invites", "usage", "ai", "infra", "tokens"):
        path = {"users": "/api/admin/users", "invites": "/api/admin/invites", "usage": "/api/admin/usage", "ai": "/api/admin/ai",
                "infra": "/api/admin/infra", "tokens": "/api/admin/tokens"}[tab]
        st, r, _ = adm.call("GET", path)
        check(f"admin: GET {path}", st == 200, str(st))
    st, r, _ = adm.call("GET", "/admin", raw=True)
    check("admin: page", st == 200 and b"Motto Studio Admin" in r)

    # 設定を変えて試す（最後に戻す）
    adm.call("POST", "/api/admin/settings", {"key": "auth.signup", "value": "invite"})
    adm.call("POST", "/api/admin/settings", {"key": "quota.default_gen_month", "value": 200})

    # ---- 3. 招待 → 新規登録 ------------------------------------------------------
    st, r, _ = adm.call("POST", "/api/admin/invites", {"op": "create", "max_uses": 1, "days": 1, "note": "e2e"})
    code = r["invite"]["code"] if st == 200 else ""
    check("invite: create", st == 200)
    uid, pw = f"e2e_{secrets.token_hex(3)}", secrets.token_urlsafe(14)
    store = pathlib.Path(os.path.expanduser(a.env)).parent / ".e2e_users"
    with open(store, "a", encoding="utf-8") as f:
        os.chmod(store, 0o600)
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {uid} {pw}\n")
    user = Client(base)
    check("signup: without code refused", user.call("POST", "/api/signup", {"id": uid, "password": pw})[0] == 403)
    st, r, _ = user.call("POST", "/api/signup", {"id": uid, "name": "E2E テスト", "password": pw, "invite": code})
    if not check("signup: with invite", st == 200, str(r)[:200]):
        return finish()
    check("signup: invite is single use", Client(base).call("POST", "/api/signup", {"id": uid + "x", "password": pw, "invite": code})[0] == 403)
    check("user: admin API forbidden", user.call("GET", "/api/admin/users")[0] == 403)
    st, r, _ = user.call("GET", "/api/projects")
    check("user: quota badge data", st == 200 and r.get("quota") and r["quota"]["quota"]["gen_month"] == 200, str(r.get("quota"))[:150])

    # ---- 4. 原作から Shot を作る（mock で動画まで） ---------------------------------
    slug = f"e2e_{time.strftime('%m%d_%H%M%S')}"
    settings = {"studio": "short", "from_original": True, "episode_mode": "single", "short_episodes": 1, "short_series": "1", "short_episodes_max": 1,
                "aspect_ratio": "9:16", "genres": [], "target_ja": "", "assist_auto": True, "cut_seconds": 8, "target_seconds": 60, "length_free": False,
                "flow": 2, "speech_tempo": "brisk"}
    st, r, _ = user.call("POST", "/api/projects", {"slug": slug, "title_ja": "夜勤の写真", "concept_ja": f"原作：夜勤の写真.txt（{len(STORY)} 字）",
                                                  "settings": settings, "original": {"name": "夜勤の写真.txt", "text": STORY, "readings": {}}})
    if not check("project: create from source", st == 200, str(r)[:200]):
        return finish()
    st, r, _ = user.call("POST", f"/api/project/{slug}/autopilot", {"op": "start"})   # 画面は作ったあとにこれを呼ぶ（index.html の「原作から作り始める」）
    check("project: start pipeline", st == 200 and r.get("autopilot_result") in ("start", "queued"), f"{st} {str(r)[:160]}")
    check("project: visible to owner", slug in [p["slug"] for p in user.call("GET", "/api/projects")[1]["projects"]])
    t0, versions, last = time.time(), 0, ""
    while time.time() - t0 < a.wait:
        st, d, _ = user.call("GET", f"/api/project/{slug}")
        if st != 200:
            break
        cuts = d["project"].get("cuts") or []
        versions = sum(len(((c.get("video") or {}).get("versions") or [])) for c in cuts)
        state = f"beats={len(cuts)} videos={versions} assist_busy={d.get('assist_busy')}"
        if state != last:
            print(f"  … {int(time.time() - t0)}s {state}", flush=True)
            last = state
        if cuts and versions >= len(cuts):
            break
        time.sleep(5)
    check("flow: script and beats written", d["project"].get("cuts"), last)
    check("flow: videos generated (mock)", versions > 0, last)
    st, a_state, _ = user.call("GET", f"/api/project/{slug}/assist")
    check("flow: assistant replied", st == 200 and any(m.get("role") == "assistant" for m in (a_state or {}).get("messages", [])))

    # ---- 5. 使用量・額度・成本 ----------------------------------------------------
    st, acc, _ = user.call("GET", "/api/account")
    check("usage: user generations counted", st == 200 and acc["usage"]["used"]["gens"] > 0, str(acc["usage"]["used"]) if st == 200 else str(st))
    st, cost, _ = adm.call("GET", "/api/admin/cost?month=all")
    mine = [c for c in cost.get("clips", []) if c["slug"] == slug] if st == 200 else []
    check("cost: per-clip rows for the project", len(mine) > 0 and len(mine) >= versions, f"{len(mine)} rows / {versions} videos")
    proj = next((p for p in cost.get("projects", []) if p["slug"] == slug), None)
    check("cost: project and episode totals add up", proj and abs(sum(e["total_usd"] for e in proj["episodes"]) - (proj["usage_usd"] + proj["fixed_usd"] + proj["ai_sub_usd"] + proj["ai_api_usd"])) < 0.01, str(proj)[:200])
    st, us, _ = adm.call("GET", "/api/admin/usage")
    check("usage: admin view includes user", st == 200 and uid in us["by_user"])

    # 額度の上限で止まるか
    used = acc["usage"]["used"]["gens"]
    adm.call("POST", "/api/users", {"op": "quota", "id": uid, "gen_month": used})
    st, r, _ = user.call("POST", f"/api/project/{slug}/run", {"step": "assets", "force": True})
    check("quota: generation blocked at the limit", st == 400 and "上限" in str(r), f"{st} {str(r)[:120]}")
    adm.call("POST", "/api/users", {"op": "quota", "id": uid})        # 個別の額度を外す

    # ---- 6. API トークン・v1・MCP --------------------------------------------------
    st, r, _ = user.call("POST", "/api/account/tokens", {"op": "create", "name": "e2e", "scopes": ["read"], "days": 1})
    tok = r.get("token") if st == 200 else None
    check("token: create (read)", bool(tok))
    api = Client(base, tok)
    st, r, _ = api.call("GET", "/api/v1/me")
    check("v1: me with token", st == 200 and r["user"]["id"] == uid and r["scopes"] == ["read"])
    st, r, _ = api.call("GET", f"/api/v1/projects/{slug}/beats")
    clip = next((b["clip_url"] for b in (r or {}).get("beats", []) if b.get("clip_url")), None)
    check("v1: beats with clip url", st == 200 and clip, str(r)[:150])
    if clip:
        st, _, _ = api.call("GET", clip, raw=True)
        check("v1: clip file downloadable", st in (200, 206), str(st))
    check("v1: read token cannot write", api.call("POST", "/api/v1/projects", {"concept": "x", "settings": {"studio": "short"}})[0] == 403)
    check("token: cannot mint tokens", api.call("POST", "/api/account/tokens", {"op": "create", "name": "x"})[0] == 403)
    wtok = user.call("POST", "/api/account/tokens", {"op": "create", "name": "e2e-w", "scopes": ["read", "write"], "days": 1})[1]["token"]
    st, r, _ = Client(base, wtok).call("POST", "/api/v1/projects", {"title": "API から", "original": {"name": "api.txt", "text": STORY}, "start": False})
    check("v1: create from source (no start)", st == 200 and r.get("slug") and "pipeline" not in r, str(r)[:160])
    if st == 200:
        api_slug = r["slug"]
        st, r, _ = Client(base, wtok).call("POST", f"/api/v1/projects/{api_slug}/start")
        check("v1: start pipeline", st == 200 and r.get("pipeline") in ("start", "queued"), f"{st} {str(r)[:160]}")
        Client(base, wtok).call("POST", f"/api/v1/projects/{api_slug}/assist/stop")
        if not a.keep:
            user.call("POST", f"/api/project/{api_slug}/delete", {})
    st, r, _ = api.call("GET", "/api/v1/openapi.json")
    check("v1: openapi", st == 200 and r.get("openapi", "").startswith("3."))
    st, r, _ = api.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    check("mcp: initialize", st == 200 and r["result"]["serverInfo"]["name"] == "motto-studio")
    st, r, _ = api.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_project", "arguments": {"slug": slug}}})
    check("mcp: get_project", st == 200 and r["result"].get("structuredContent", {}).get("slug") == slug, str(r)[:150])
    # 他人の作品は見えない（管理者のトークンでなく、別の一般ユーザーで）
    st, r, _ = adm.call("POST", "/api/users", {"op": "add", "id": uid + "b", "name": "E2E B", "password": pw})
    other = Client(base)
    other.call("POST", "/api/login", {"id": uid + "b", "password": pw})
    check("isolation: other user cannot open the project", other.call("GET", f"/api/v1/projects/{slug}")[0] == 403)
    check("isolation: not in other user's list", slug not in [p["slug"] for p in other.call("GET", "/api/v1/projects")[1]["projects"]])
    st, r, _ = other.call("GET", "/api/assets_all")
    check("isolation: asset library hides others' projects", st == 200 and slug not in {x["slug"] for x in r["assets"]})
    check("isolation: cannot import assets from others", other.call("POST", f"/api/project/{slug}/assets/import_from", {"src": slug, "id": "x"})[0] == 403)
    check("isolation: server folders are admin-only", other.call("GET", "/api/browse")[0] == 403 and other.call("GET", "/api/balance")[0] == 403)
    st, r, _ = other.call("GET", "/api/teams")
    check("isolation: team dialog lists only people you share a team with", st == 200 and [x["id"] for x in r["users"]] == [uid + "b"], str(r.get("users"))[:120])
    st, r, _ = other.call("POST", "/api/projects", {"slug": slug, "title_ja": "x", "concept_ja": "x", "settings": {"studio": "short"}})
    check("isolation: reusing an ID neither reveals nor overwrites", st == 200 and r.get("slug") != slug, str(r)[:120])
    if st == 200:
        other.call("POST", f"/api/project/{r['slug']}/delete", {})

    # ---- 7. 停止したユーザー --------------------------------------------------------
    adm.call("POST", "/api/users", {"op": "disable", "id": uid + "b", "disabled": True})
    check("disable: session ends", other.call("GET", "/api/v1/me")[0] == 401)
    check("disable: login refused", Client(base).call("POST", "/api/login", {"id": uid + "b", "password": pw})[0] == 401)

    # ---- 後片付け -------------------------------------------------------------
    for k in ("auth.signup", "quota.default_gen_month"):
        o = orig.get(k)
        adm.call("POST", "/api/admin/settings", {"key": k, "value": o["value"] if o and o["source"] == "db" else None})
    adm.call("POST", "/api/users", {"op": "delete", "id": uid + "b"})
    if not a.keep:
        user.call("POST", f"/api/project/{slug}/delete", {})
        adm.call("POST", "/api/users", {"op": "delete", "id": uid})
    else:
        print(f"  （残した：ユーザー {uid}・作品 {slug}）")
    return finish()


def finish():
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{n_ok}/{len(RESULTS)} passed")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL {name}: {detail}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
