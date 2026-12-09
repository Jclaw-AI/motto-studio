"""本人のアカウント
GET  /api/account  → {me, usage, by_task, recent, teams}
POST /api/account  {"op": "profile", "name", "email", "lang"} | {"op": "passwd", "old", "new"}
"""
from .. import auth as AUTH
from .. import generation as F
from .. import usage as U
from . import route


def _need_login(h):
    if not h.user:
        h._error("ログインが必要です（認証なしで動いているときはアカウントがありません）", 400)
        return True
    return False


@route("GET", r"/api/account")
def get_account(h, q):
    if _need_login(h):
        return
    uid = h.user["id"]
    teams = [{"id": t["id"], "name": t["name"], "members": len(t.get("members", [])), "can_manage": AUTH.can_manage_team(t, h.user)}
             for t in AUTH.list_teams(h.user)]
    return h._json({"me": h.user, "usage": U.status(uid, F.MODE), "by_task": U.by_task(F.MODE, user=uid),
                    "recent": U.recent(uid, 30, F.MODE), "teams": teams, "mode": F.MODE})


@route("POST", r"/api/account")
def post_account(h, q):
    if _need_login(h) or _no_token_session(h):                       # パスワード・資料の変更は画面のログインだけ
        return
    d = h._read_json()
    uid, op = h.user["id"], d.get("op")
    if op == "profile":
        me = AUTH.update_profile(uid, name=d.get("name"), email=d.get("email"), lang=d.get("lang"))
        return h._json({"ok": True, "me": me})
    if op == "passwd":
        try:
            AUTH.change_own_password(uid, d.get("old"), d.get("new"))
        except PermissionError as e:
            return h._error(str(e), 403)
        sid = AUTH.login(uid, d.get("new"), ip=h._client_ip(), ua=h.headers.get("User-Agent", ""))   # ほかの端末は切れ、この画面はそのまま使える
        return h._json({"ok": True}, headers=[h._cookie_header(sid)])
    return h._error("不明な操作です")


# --- API トークン ------------------------------------------------

def _no_token_session(h):
    """トークンで入った依頼からはトークンを作らせない（漏れたトークンで新しいトークンを増やせないように）"""
    if getattr(h, "token_scopes", None) is not None:
        h._error("トークンの管理は画面からログインして行ってください", 403)
        return True
    return False


@route("GET", r"/api/account/tokens")
def list_tokens(h, q):
    if _need_login(h):
        return
    from .. import tokens as TK
    return h._json({"tokens": TK.list_for(h.user["id"]), "scopes": [s for s in TK.SCOPES if s != "admin" or h.user.get("admin")]})


@route("POST", r"/api/account/tokens")
def change_tokens(h, q):
    if _need_login(h) or _no_token_session(h):
        return
    from .. import tokens as TK
    d = h._read_json()
    uid = h.user["id"]
    if d.get("op") == "create":
        try:
            token, row = TK.create(uid, d.get("name"), d.get("scopes") or ["read"], d.get("days") if d.get("days") is not None else 90)
        except PermissionError as e:
            return h._error(str(e), 403)
        return h._json({"ok": True, "token": token, "row": row, "tokens": TK.list_for(uid)})
    if d.get("op") == "revoke":
        TK.revoke(d.get("id"), user=uid)
        return h._json({"ok": True, "tokens": TK.list_for(uid)})
    return h._error("不明な操作です")


# --- 自分の作品の費用（使用量の台帳 usage から作品ごとに数える） ---------------------
_cost_cache = {"at": 0.0, "mode": None, "report": None}


def _build_report():
    """作品ごと・話ごとの費用（定価＝使った量 × 価格表の単価）。動画は本数と秒数も"""
    import json
    from .. import config as C
    from .. import db as DB
    from .. import project as P
    from .. import usage as UG
    proj = {}
    for r in DB.q(f"SELECT project, task, meta, {UG.LIST_USD} usd FROM usage WHERE mode=? AND project IS NOT NULL", (F.MODE,)):
        p = proj.setdefault(r["project"], {"clips": 0, "seconds": 0.0, "total": 0.0, "eps": {}})
        usd = float(r["usd"] or 0)
        try:
            meta = json.loads(r["meta"] or "{}") or {}
        except ValueError:
            meta = {}
        ep = meta.get("ep")
        e = p["eps"].setdefault(ep, {"clips": 0, "seconds": 0.0, "total": 0.0}) if ep else None
        p["total"] += usd
        if e is not None:
            e["total"] += usd
        if r["task"] == "gen.video":
            sec = float(meta.get("seconds") or 0)
            p["clips"] += 1
            p["seconds"] += sec
            if e is not None:
                e["clips"] += 1
                e["seconds"] += sec
    titles = {pr["slug"]: pr.get("title_ja") or pr["slug"] for pr in P.list_projects()}
    projects = []
    for slug, p in proj.items():
        eps = [{"id": k, "n": None, "title": k, "clips": e["clips"], "seconds": round(e["seconds"], 1), "total_usd": round(e["total"], 4),
                "per_minute_usd": round(e["total"] / (e["seconds"] / 60), 4) if e["seconds"] else None} for k, e in p["eps"].items()]
        projects.append({"slug": slug, "title": titles.get(slug, slug), "clips": p["clips"], "seconds": round(p["seconds"], 1),
                         "total_usd": round(p["total"], 4), "episodes": eps,
                         "per_minute_usd": round(p["total"] / (p["seconds"] / 60), 4) if p["seconds"] else None})
    projects.sort(key=lambda x: -x["total_usd"])
    return {"projects": projects, "fx": {"JPY": float(C.get("cost.jpy_per_usd")), "CNY": float(C.get("cost.cny_per_usd"))}}


def _cost_report():
    """費用の報告（60 秒おぼえる。画面を開くたびに台帳を全部読まないため）"""
    import time
    if _cost_cache["report"] is None or _cost_cache["mode"] != F.MODE or time.time() - _cost_cache["at"] > 60:
        _cost_cache.update(at=time.time(), mode=F.MODE, report=_build_report())
    return _cost_cache["report"]


def my_costs(user):
    """その人が持ち主の作品の直接の費用：作品ごと（話ごとの内訳つき）と合計。認証なしのときは全部"""
    from .. import project as P
    rep = _cost_report()
    owners = {pr["slug"]: pr.get("owner") for pr in P.list_projects()}
    uid = (user or {}).get("id")
    mine = [p for p in rep["projects"] if not AUTH.enabled() or owners.get(p["slug"]) == uid]
    total = round(sum(p["total_usd"] for p in mine), 4)
    clips = sum(p["clips"] for p in mine)
    secs = round(sum(p["seconds"] for p in mine), 1)
    return {"projects": mine, "total_usd": total, "clips": clips, "seconds": secs,
            "per_clip_usd": round(total / clips, 4) if clips else None, "per_minute_usd": round(total / (secs / 60), 4) if secs else None,
            "fx": rep["fx"], "mode": F.MODE}


@route("GET", r"/api/account/costs")
def get_costs(h, q):
    if AUTH.enabled() and not h.user:
        return h._error("ログインが必要です", 401)
    return h._json(my_costs(h.user))
