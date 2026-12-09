"""外部から使う安定した API。/api/v1/…

認証：`Authorization: Bearer dra_…`（アカウント画面で作る API トークン）か、画面のログインの Cookie。
範囲：GET は read、POST は write（管理者の API は admin）。権限は画面と同じ（自分の作品と組織で共有された作品）。
中身は画面と同じ関数を呼ぶ（作品の作成＝Handler._create_project、AI への依頼＝_assist、生成＝_run）。
仕様は GET /api/v1/openapi.json。
"""
import json
import secrets
import time

from .. import assist as A
from .. import auth as AUTH
from .. import generation as F
from .. import jobs as J
from .. import project as P
from .. import publishers as PUB
from .. import usage as U
from . import route

SLUG = r"(?P<slug>[a-z][a-z0-9_]*)"
ORIGINAL_DEFAULTS = {"studio": "short", "episode_mode": "single", "short_episodes": 1, "short_series": "1", "short_episodes_max": 1, "aspect_ratio": "9:16",
                     "genres": [], "target_ja": "", "assist_auto": True, "cut_seconds": 8, "target_seconds": 120, "length_free": False, "flow": 2,
                     "speech_tempo": "brisk"}                            # 画面の「原作から作り始める」と同じ既定（1 話の目安 2 分）


def _srv():
    from .. import server as S
    return S


def _need(h, slug, edit=False):
    """作品があって、使ってよいか。だめなら応答して False"""
    if not (P.PROJECTS_DIR / slug / "project.json").exists():
        h._error("作品がありません", 404)
        return False
    if not h._allowed(slug, edit=edit):
        h._forbid()
        return False
    return True


def _peek(h, slug):
    """管理者が他人の作品を見るだけのときは、読み込みで保存しない（画面の GET と同じ）"""
    S = _srv()
    return P.read_only(AUTH.enabled() and AUTH.is_peeking(S._access_info(slug) or {}, h.user))


def _beat(slug, c):
    v = c.get("video") or {}
    sel = P.selected_version(c, "video") if v.get("versions") else None
    return {"n": c.get("n"), "beat": c.get("beat"), "seconds": c.get("seconds"), "action_ja": c.get("action_ja"),
            "prompt_en": c.get("prompt_en"), "prompt_ja": c.get("prompt_ja"), "video_status": v.get("status"), "video_error": v.get("error"),
            "versions": len(v.get("versions") or []),
            "clip_url": f"/api/file?path={slug}/{sel['path']}" if sel and sel.get("path") else None}


def _summary(pj):
    st = pj.get("settings") or {}
    cuts = pj.get("cuts") or []
    done = sum(1 for c in cuts if (c.get("video") or {}).get("versions") and P.selected_version(c, "video"))
    return {"slug": pj["slug"], "title": pj.get("title_ja"), "concept": pj.get("concept_ja"), "logline": pj.get("logline_ja"),
            "synopsis": pj.get("synopsis_ja"), "owner": pj.get("owner"), "team": pj.get("team"),
            "created_at": pj.get("created_at"), "updated_at": pj.get("updated_at"),
            "settings": {k: st.get(k) for k in ("studio", "video_model", "aspect_ratio", "target_seconds", "language", "resolution", "budget_usd")},
            "episodes": [{"id": e.get("id"), "n": e.get("n"), "title": e.get("title_ja"), "scenes": len(e.get("scenes") or [])} for e in pj.get("episodes") or []],
            "assets": {k: len(v) for k, v in (pj.get("assets") or {}).items()},
            "beats": {"total": len(cuts), "with_video": done},
            "spent_usd": F.spent_usd(pj)}


# --- エンドポイント -------------------------------------------------------------

@route("GET", r"/api/v1/me")
def me(h, q):
    out = {"user": h.user, "auth": AUTH.enabled(), "scopes": getattr(h, "token_scopes", None)}
    if h.user:
        out["usage"] = U.status(h.user["id"], F.MODE)
    return h._json(out)


@route("GET", r"/api/v1/projects")
def list_projects(h, q):
    rows = [pr for pr in P.list_projects() if AUTH.can_view(pr, h.user)]
    rows = [pr for pr in rows if bool(pr.get("deleted")) == (q.get("trash") == "1")]   # ゴミ箱の作品は ?trash=1 のときだけ
    if q.get("archived") != "1":
        rows = [pr for pr in rows if not pr.get("archived")]
    keep = ("slug", "title_ja", "owner", "team", "updated_at", "created_at", "archived", "deleted", "studio")
    return h._json({"projects": [{("title" if k == "title_ja" else k): pr.get(k) for k in keep} for pr in rows]})


@route("POST", r"/api/v1/projects")
def create_project(h, q):
    d = h._read_json()
    slug = (d.get("slug") or "").strip() or f"p{time.strftime('%y%m%d')}_{secrets.token_hex(3)}"   # 省略したら自動で付ける
    orig = d.get("original")
    settings = dict(d.get("settings") or {})
    if orig and (orig.get("text") or "").strip():                       # 原作の本文を渡したら「原作から作る」Shot にする（画面の「原作から作り始める」と同じ設定）
        settings = dict(ORIGINAL_DEFAULTS, **settings, from_original=True)
    start = d.get("start", bool(orig))                                  # 原作から作るときは既定で全自動を始める（画面は作ったあとに /autopilot を呼ぶ）

    def after(s):
        if not start:
            return {}
        try:
            return {"pipeline": _srv().start_pipeline(s)}
        except ValueError as e:
            return {"pipeline": None, "pipeline_error": str(e)}
    return h._create_project({"slug": slug, "title_ja": d.get("title") or d.get("title_ja") or "",
                              "concept_ja": d.get("concept") or d.get("concept_ja") or (f"原作：{orig.get('name') or 'source.txt'}（{len(orig.get('text') or '')} 字）" if orig else ""),
                              "settings": settings or None, "original": orig}, after=after)


@route("POST", rf"/api/v1/projects/{SLUG}/start")
def start(h, q, slug):
    """全自動（脚本 → 素材 → 動画）を始める。画面の「作り始める」「もう一度進める」と同じ"""
    if not _need(h, slug, edit=True):
        return
    h._read_json()
    try:
        r = _srv().start_pipeline(slug)
    except ValueError as e:
        return h._error(str(e), 409)
    return h._json({"ok": True, "pipeline": r})


@route("GET", rf"/api/v1/projects/{SLUG}")
def get_project(h, q, slug):
    if not _need(h, slug):
        return
    with _peek(h, slug):
        return h._json(_summary(P.load(slug)))


@route("GET", rf"/api/v1/projects/{SLUG}/beats")
def get_beats(h, q, slug):
    if not _need(h, slug):
        return
    with _peek(h, slug):
        pj = P.load(slug)
    return h._json({"slug": slug, "beats": [_beat(slug, c) for c in pj.get("cuts") or []]})


@route("GET", rf"/api/v1/projects/{SLUG}/assist")
def get_assist(h, q, slug):
    if not _need(h, slug):
        return
    try:
        tail = max(1, min(200, int(q.get("tail") or 20)))
    except ValueError:
        tail = 20
    st = A.state(slug, tail=tail)
    return h._json({"busy": st["busy"], "run": st["run"], "limit": st.get("limit"), "messages": st["messages"]})


@route("POST", rf"/api/v1/projects/{SLUG}/assist")
def post_assist(h, q, slug):
    if not _need(h, slug, edit=True):
        return
    d = h._read_json()
    if not (d.get("text") or "").strip():
        return h._error("text が空です")
    if A.running(slug):
        return h._error("AI アシストが応答中です。GET で終わるのを待つか、/assist/stop で止めてください", 409)
    return h._assist(slug, "/assist/send", {"text": d["text"], "label": d.get("label")})


@route("POST", rf"/api/v1/projects/{SLUG}/assist/stop")
def stop_assist(h, q, slug):
    if not _need(h, slug, edit=True):
        return
    h._read_json()
    return h._assist(slug, "/assist/stop", {})


@route("POST", rf"/api/v1/projects/{SLUG}/generate")
def generate(h, q, slug):
    if not _need(h, slug, edit=True):
        return
    d = h._read_json()
    if d.get("step") not in ("assets", "boards", "video"):
        return h._error("step は assets・boards・video のどれかです")
    return h._run(slug, {k: d[k] for k in ("step", "cuts", "ids", "force", "confirm", "count") if k in d})


def _origin(h):
    """この サーバーの外から見た住所（リンクを返すため。前段のプロキシの X-Forwarded-Proto・Host を使う）"""
    proto = (h.headers.get("X-Forwarded-Proto") or ("https" if _srv().TLS_ON else "http")).split(",")[0].strip()
    host = (h.headers.get("X-Forwarded-Host") or h.headers.get("Host") or "").split(",")[0].strip()
    return f"{proto}://{host}" if host else ""


PHASE_EN = {"script": "writing the script", "assets": "making reference images", "prompts": "writing video prompts", "video": "generating videos",
            "fixing": "applying fixes", "done": "videos ready", "finished": "finished", "stopped": "stopped (needs attention)"}


@route("GET", rf"/api/v1/projects/{SLUG}/status")
def status(h, q, slug):
    """作品全体の進み具合（Shot）：段階・残り時間・話ごとの段階とビートの数・直しの状態・発行の記録"""
    if not _need(h, slug):
        return
    S = _srv()
    with _peek(h, slug):
        pj = P.load(slug)
        if not P.is_short(pj):
            return h._json({"slug": slug, "kind": "studio", "note": "Only Shot projects report a production status. Use get_project / get_beats."})
        for e in pj.get("episodes") or []:                               # できているのに回が無い（画面を開いていない）：ここで記録する
            try:
                if S.record_round(slug, e["id"]):
                    pj = P.load(slug)
            except Exception:
                pass
        sv = S._short_view(pj) or {}
    eps = []
    for e in sv.get("eps") or []:
        c = e.get("count") or {}
        done = (c.get("ok") or 0) + (c.get("unreviewed") or 0)
        eps.append({"id": e.get("id"), "n": e.get("n"), "title": e.get("title_ja"), "phase": e.get("phase"), "phase_en": PHASE_EN.get(e.get("phase"), e.get("phase")),
                    "waiting_turn": bool(e.get("waiting")), "script_pending": bool(e.get("planned")),
                    "beats_total": e.get("beats_total") or 0, "beats_done": done, "beats_failed": c.get("gave_up") or 0, "seconds": e.get("secs")})
    all_done = bool(eps) and all(e["phase"] in ("done", "finished") for e in eps)
    fix = pj.get("short_fix") or {}
    busy = bool(sv.get("busy")) or A.running(slug)
    nxt = ("wait" if busy else "review_videos" if all_done else "check_stopped" if any(e["phase"] == "stopped" for e in eps) else "wait")
    return h._json({"slug": slug, "title": pj.get("title_ja"), "phase": sv.get("phase"), "phase_en": PHASE_EN.get(sv.get("phase"), sv.get("phase")),
                    "all_episodes_done": all_done, "busy": busy, "eta_minutes": sv.get("eta_min") or 0, "note": sv.get("note"),
                    "episodes": eps, "fix": {"active": bool(fix.get("active")), "done": sum(1 for x in fix.get("items") or [] if x.get("done")), "total": len(fix.get("items") or [])},
                    "publish": _publish_summary(pj),
                    "spent_usd": F.spent_usd(pj), "page_url": f"{_origin(h)}/?slug={slug}", "suggested_next": nxt})


@route("GET", rf"/api/v1/projects/{SLUG}/videos")
def videos(h, q, slug):
    """話ごとの最新の完成動画（回）。url はブラウザでログインしていれば開ける。API トークンでも取れる（Authorization を付けて GET）"""
    if not _need(h, slug):
        return
    from .. import shot as SH
    with _peek(h, slug):
        pj = P.load(slug)
    if not P.is_short(pj):
        return h._error("Shot の作品だけです", 409)
    base, origin = P.PROJECTS_DIR / slug, _origin(h)
    from .. import server as S
    for e in pj.get("episodes") or []:                                  # できているのに回が無い（画面を開いていない）：ここで記録する
        try:
            if S.record_round(slug, e["id"]):
                pj = P.load(slug)
        except Exception:
            pass
    out = []
    for i, e in enumerate(pj.get("episodes") or [], 1):
        rs = [r for r in SH.rounds(pj, e["id"]) if r.get("file") and (base / r["file"]).exists()]
        r = max(rs, key=lambda x: x["n"]) if rs else None
        item = {"episode_id": e["id"], "n": e.get("n") or i, "title": e.get("title_ja"), "ready": bool(r), "versions": len(rs)}
        if r:
            rel = SH.base_rel(pj, r) if (base / SH.base_rel(pj, r)).exists() else r["file"]
            srel = SH.sub_rel(pj, r)
            sub_ok = (base / srel).exists() and SH.sub_fresh(pj, r, rel)
            acc = next((x for x in rs if x.get("accepted")), None)        # 工場の点検で合格した回
            item.update(version=r["n"], made_at=r.get("at"), note=r.get("note"), score=r.get("score"), accepted=bool(r.get("accepted")),
                        accepted_version=acc["n"] if acc else None,
                        url=f"{origin}/api/file?path={slug}/{rel}",            # 字幕なし（BGM があれば入り）。Authorization: Bearer で GET してダウンロードできる
                        subtitled_url=f"{origin}/api/file?path={slug}/{srel}" if sub_ok else None,
                        subtitled_hint=None if sub_ok else f"Not burned yet: POST /api/project/{slug}/short_subtitle with {{\"n\": {r['n']}}} (api_request), then call get_videos again.")
        out.append(item)
    return h._json({"slug": slug, "page_url": f"{origin}/?slug={slug}", "episodes": out})


@route("POST", rf"/api/v1/projects/{SLUG}/fix")
def fix(h, q, slug):
    """完成した動画の直し：{items: [{beat, text?, presets?}]}（1 回に 1 つの話のビートだけ）。作っている最中なら順番待ちに入る"""
    if not _need(h, slug, edit=True):
        return
    S = _srv()
    d = h._read_json()
    items = [{"n": it.get("beat", it.get("n")), "text": it.get("text") or "", "presets": it.get("presets") or []} for it in (d.get("items") or []) if isinstance(it, dict)]
    pj = P.load(slug)
    if not P.is_short(pj):
        return h._error("Motto Studio Shot の作品だけです", 409)
    try:
        if S._short_fix_busy(pj):
            S._short_fix_queue(slug, items, AUTH.current_id())
            return h._json({"ok": True, "queued": True, "note": "Production is still running; the fix is queued and runs right after the current episode."})
        S._short_fix_begin(slug, items, AUTH.current_id())
    except ValueError as e:
        return h._error(str(e), 409)
    return h._json({"ok": True, "queued": False, "note": "Fixing started. A new version of the episode appears when done; check status."})


def _publish_summary(pj):
    sm = PUB.summary(pj)
    job = sm.pop("job") or {}
    return dict(sm, publishing=job.get("status") == "running", last_error=job.get("error") if job.get("status") == "failed" else None)


def _owner_target(pj):
    """作品の持ち主が工場で選んだ発行先（無ければ既定）"""
    from .. import library as LIB
    try:
        return LIB.settings(pj.get("owner"))["publisher"] if pj.get("owner") else PUB.DEFAULT
    except Exception:
        return PUB.DEFAULT


@route("GET", r"/api/v1/publishers")
def publishers(h, q):
    """選べる発行先（id・名前・設定がそろっているか）"""
    if not h.user:
        return h._error("ログインが必要です", 401)
    return h._json({"publishers": PUB.listing(), "default": PUB.DEFAULT})


@route("POST", rf"/api/v1/projects/{SLUG}/publish")
def publish(h, q, slug):
    """発行先に公開：まだ出していない話をまとめて出す（{target?, episodes?}。target が無ければ持ち主の工場の発行先）。進み具合は status の publish"""
    if not _need(h, slug, edit=True):
        return
    S = _srv()
    d = h._read_json() or {}
    for e in P.load(slug).get("episodes") or []:                        # できているのに回が無い話も公開できるように
        try:
            S.record_round(slug, e["id"])
        except Exception:
            pass
    pj = P.load(slug)
    target = str(d.get("target") or _owner_target(pj))
    only = None
    if d.get("episodes"):
        try:
            only = {int(x) for x in d["episodes"]}
        except (TypeError, ValueError):
            return h._error("episodes は話の番号の配列です")
    try:
        st = PUB.start(slug, target, h.user, only=only)
    except PUB.PublishError as e:
        return h._json({"error": str(e), "target": target}, 409)
    return h._json({"ok": True, "target": st["target"], "episodes": st["total"], "note": f"Publishing to {st['target']}. Check status for progress."})


LOGIN_LINKS = {}                                                     # 1 回だけ使えるログインのリンク：code → (ユーザー id, 期限)
LOGIN_LINK_SEC = 120


@route("POST", r"/api/v1/login_link")
def login_link(h, q):
    """ブラウザを操作できるエージェント（ブラウザ拡張の AI など）が、画面をそのまま使うための入口：
    この人としてログインした状態で画面を開くリンク（1 回だけ・120 秒）を返す。リンクは人に渡さないこと"""
    if not h.user:
        return h._error("ログインが必要です", 401)
    import secrets as _sec
    now = time.time()
    for c in [c for c, (_u, exp) in LOGIN_LINKS.items() if exp < now]:
        LOGIN_LINKS.pop(c, None)
    code = _sec.token_urlsafe(24)
    LOGIN_LINKS[code] = (h.user["id"], now + LOGIN_LINK_SEC)
    path = str((h._read_json() or {}).get("next") or "/")
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    return h._json({"url": f"{_origin(h)}/login/link?c={code}&next={_q(path)}", "expires_in": LOGIN_LINK_SEC,
                    "note": "Open this once in a browser. It signs the browser in as this user. Do not share it."})


def _q(s):
    import urllib.parse
    return urllib.parse.quote(s, safe="/?=&")


@route("GET", r"/login/link")
def login_link_use(h, q):
    """1 回だけのリンクで入る：セッションを作って画面へ"""
    code = q.get("c") or ""
    got = LOGIN_LINKS.pop(code, None)
    nxt = q.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    if not got or got[1] < time.time():
        h.send_response(302)
        h.send_header("Location", "/login")
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    sid = AUTH.new_session(got[0], ua="login-link")
    h.send_response(302)
    h.send_header(*h._cookie_header(sid))
    h.send_header("Location", nxt)
    h.send_header("Content-Length", "0")
    h.end_headers()


@route("GET", r"/api/v1/catalog")
def api_catalog(h, q):
    """画面が使う API の一覧（path・説明・画面が送る本文の例）。query で絞る"""
    from .. import api_catalog as C
    items = C.find(q.get("q") or "", q.get("area") or None)
    if not (h.user or {}).get("admin"):
        items = [e for e in items if not e["admin"]]
    return h._json({"count": len(items), "endpoints": items})


@route("GET", r"/api/v1/jobs/(?P<jid>[0-9a-f]+)")
def get_job(h, q, jid):
    job = J.get(jid)
    if job is None:
        return h._error("ジョブがありません", 404)
    if not h._allowed(job.slug):
        return h._forbid()
    return h._json(job.to_dict(tail=int(q.get("tail") or 20)))


@route("GET", r"/api/v1/usage")
def usage(h, q):
    if not h.user:
        return h._error("ログインなしで動いているので使用量はありません", 400)
    uid = h.user["id"]
    return h._json({"status": U.status(uid, F.MODE), "by_task": U.by_task(F.MODE, user=uid), "recent": U.recent(uid, 30, F.MODE)})


@route("GET", r"/api/v1/openapi.json")
def openapi(h, q):
    return h._json(spec())


# --- OpenAPI ------------------------------------------------------------------

def _op(summary, desc="", body=None, params=None, write=False):
    o = {"summary": summary, "security": [{"bearer": []}], "responses": {"200": {"description": "OK"}, "401": {"description": "未ログイン・トークンが無効"},
                                                                          "403": {"description": "権限・範囲が足りない"}, "404": {"description": "無い"}}}
    if desc:
        o["description"] = desc
    if params:
        o["parameters"] = params
    if body:
        o["requestBody"] = {"required": True, "content": {"application/json": {"schema": body}}}
    o["x-scope"] = "write" if write else "read"
    return o


def spec():
    slug = {"name": "slug", "in": "path", "required": True, "schema": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$"}}
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}   # noqa: E731
    s = {"type": "string"}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Motto Studio API", "version": "1", "description": "縦型ショートドラマの制作。トークンはアカウント画面で作る（Authorization: Bearer dra_…）。GET は read、POST は write の範囲が要る。"},
        "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/v1/me": {"get": _op("自分（ユーザー・範囲・今月の使用量）")},
            "/api/v1/projects": {
                "get": _op("見られる作品の一覧", params=[{"name": "archived", "in": "query", "schema": {"type": "string", "enum": ["1"]}}]),
                "post": _op("作品を作る", "original（{name, text}）を渡すと原作から作る Shot になり、既定で全自動を始める（start: false で始めない）。settings.studio は short（Shot）など。Shot 以外は管理者だけ。",
                            obj({"title": s, "concept": s, "slug": s, "settings": {"type": "object"}, "original": obj({"name": s, "text": s}, ["text"]),
                                 "start": {"type": "boolean"}}), write=True)},
            "/api/v1/projects/{slug}": {"get": _op("作品の要約", params=[slug])},
            "/api/v1/projects/{slug}/start": {"post": _op("全自動（脚本 → 素材 → 動画）を始める", params=[slug], write=True)},
            "/api/v1/projects/{slug}/beats": {"get": _op("ビートの一覧（生成プロンプト・動画の状態・採用中のクリップ）", params=[slug])},
            "/api/v1/projects/{slug}/assist": {
                "get": _op("AI アシストの状態と会話", params=[slug, {"name": "tail", "in": "query", "schema": {"type": "integer"}}]),
                "post": _op("AI アシストに依頼する（非同期。GET で busy が false になるまで待つ）", params=[slug], body=obj({"text": s, "label": s}, ["text"]), write=True)},
            "/api/v1/projects/{slug}/assist/stop": {"post": _op("AI アシストを止める", params=[slug], write=True)},
            "/api/v1/projects/{slug}/generate": {"post": _op(
                "生成を始める（上限を消費する）", "動画は予算を超えると 409 と見積（confirm）を返す。確かめたら confirm: true で送り直す。",
                obj({"step": {"type": "string", "enum": ["assets", "boards", "video"]}, "cuts": {"type": "array", "items": {"type": "integer"}},
                     "ids": {"type": "array", "items": s}, "force": {"type": "boolean"}, "confirm": {"type": "boolean"}}, ["step"]), params=[slug], write=True)},
            "/api/v1/jobs/{id}": {"get": _op("生成ジョブの状態", params=[{"name": "id", "in": "path", "required": True, "schema": s}])},
            "/api/v1/usage": {"get": _op("今月の使用量・上限・種類別")},
            "/api/v1/projects/{slug}/status": {"get": _op("制作の進み具合（Shot）：段階・残り時間・話ごとの段階・直し・発行の記録・次にすること（suggested_next）", params=[slug])},
            "/api/v1/projects/{slug}/videos": {"get": _op("話ごとの最新の完成動画とリンク", params=[slug])},
            "/api/v1/projects/{slug}/fix": {"post": _op("完成した動画を直す（1 つの話のビートだけ。作っている最中なら順番待ち）", params=[slug], write=True,
                body=obj({"items": {"type": "array", "items": obj({"beat": {"type": "integer"}, "text": s, "presets": {"type": "array", "items": s}}, ["beat"])}}, ["items"]))},
            "/api/v1/projects/{slug}/next": {"post": _op("続きの話を作る（count 1〜15。2 話以上は 1 つの章として）。そのあとは自動で動画まで", params=[slug], write=True,
                body=obj({"count": {"type": "integer", "minimum": 1, "maximum": 15}, "wishes": s}))},
            "/api/v1/projects/{slug}/publish": {"post": _op("発行先に公開する（まだ出していない話をまとめて）。target が無ければ持ち主の工場の発行先", params=[slug], write=True,
                body=obj({"target": s, "episodes": {"type": "array", "items": {"type": "integer"}}}))},
            "/api/v1/publishers": {"get": _op("選べる発行先（id・名前・設定がそろっているか）")},
        },
    }


def spec_json():
    return json.dumps(spec(), ensure_ascii=False, indent=2)
