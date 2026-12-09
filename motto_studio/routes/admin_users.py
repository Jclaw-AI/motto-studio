"""管理者のユーザー管理（主線の /api/users を移し、v2 で停止・上限・招待・使用量を足した）
GET  /api/users                  主線の画面用（費用の合計つき）
POST /api/users  {"op": add|delete|passwd|admin|disable|quota|profile, ...}
GET  /api/admin/users            v2 の管理画面用（上限・今月の使用量つき）
GET  /api/admin/invites          招待コードの一覧
POST /api/admin/invites  {"op": "create", "max_uses", "days", "note", "team"} | {"op": "delete", "code"}
GET  /api/admin/usage[?month=YYYY-MM]   ユーザー別・種類別・最近の行
"""
import re

from .. import auth as AUTH
from .. import generation as F
from .. import usage as U
from . import route


def _admin_only(h):
    if not AUTH.enabled():                                             # v2：認証なし（自分の PC だけ）のときは、最初のユーザーを画面から作れるように通す
        return False
    if not (h.user and h.user.get("admin")):
        h._error("管理者だけが使えます", 403)
        return True
    return False


def _listing():
    return {"users": AUTH.list_users(), "spent": F.spent_by_user()}


def _v2_listing():
    month = U.by_user(F.MODE)
    users = []
    for u in AUTH.list_users():
        users.append(dict(u, quota=U.quota_of(u["id"]), month=month.get(u["id"], {"usd": 0, "gens": 0, "tokens": 0, "count": 0})))
    return {"users": users, "mode": F.MODE, "month": U.month_start()[:7], "signup": AUTH.signup_mode()}


def _num(v):
    if v is None or v == "":
        return None
    return float(v)


@route("GET", r"/api/users", admin=True)
def list_users(h, q):
    if _admin_only(h):
        return
    return h._json(_listing())


@route("POST", r"/api/users", admin=True)
def change_users(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    op, uid = d.get("op"), d.get("id")
    me = (h.user or {}).get("id")
    if not AUTH.enabled() and op != "add":
        return h._error("先にユーザーを追加してください", 400)
    if op == "add":
        first = not AUTH.enabled()                                     # 最初の 1 人は必ず管理者（管理者のいない状態でログインが有効にならないように）
        made = AUTH.add_user(uid, d.get("name"), d.get("password"), admin=first or bool(d.get("admin")), email=d.get("email"))
        h._created_user = made["id"]                               # 自動で決めた ID を画面に返す
    elif op == "delete":
        if uid == me:
            return h._error("自分自身は削除できません", 400)
        AUTH.delete_user(uid)
    elif op == "passwd":
        AUTH.set_password(uid, d.get("password"))
    elif op == "admin":
        AUTH.set_admin(uid, bool(d.get("admin")))
    elif op == "disable":
        if uid == me:
            return h._error("自分自身は止められません", 400)
        AUTH.set_disabled(uid, bool(d.get("disabled")))
    elif op == "org":                                           # 所属の組織を決める（その組織のメンバーにもなる）。org="" で外す
        AUTH.set_org(uid, (d.get("org") or "").strip() or None)
    elif op == "quota":
        usd, gen = _num(d.get("usd_month")), _num(d.get("gen_month"))
        U.set_quota(uid, usd, None if gen is None else int(gen), by=me)
    elif op == "profile":
        AUTH.update_profile(uid, name=d.get("name"), email=d.get("email"), lang=d.get("lang"))
    else:
        return h._error("不明な操作です")
    return h._json(dict(ok=True, **_listing(), v2=_v2_listing(), created=getattr(h, "_created_user", None)))


@route("GET", r"/api/admin/users", admin=True)
def admin_users(h, q):
    if _admin_only(h):
        return
    return h._json(_v2_listing())


@route("GET", r"/api/admin/invites", admin=True)
def list_invites(h, q):
    if _admin_only(h):
        return
    return h._json({"invites": AUTH.list_invites(), "signup": AUTH.signup_mode(), "teams": [{"id": t["id"], "name": t["name"]} for t in AUTH.list_teams()]})


@route("POST", r"/api/admin/invites", admin=True)
def change_invites(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    if d.get("op") == "create":
        inv = AUTH.create_invite((h.user or {}).get("id"), d.get("max_uses") or 1, d.get("days") if d.get("days") is not None else 14, d.get("note") or "", d.get("team") or None)
        return h._json({"ok": True, "invite": inv, "invites": AUTH.list_invites()})
    if d.get("op") == "delete":
        AUTH.delete_invite(d.get("code"))
        return h._json({"ok": True, "invites": AUTH.list_invites()})
    return h._error("不明な操作です")


@route("GET", r"/api/admin/usage", admin=True)
def usage(h, q):
    if _admin_only(h):
        return
    month = q.get("month") or ""
    if month and not re.match(r"^\d{4}-\d{2}$", month):
        return h._error("month は YYYY-MM です")
    since = f"{month}-01T00:00:00" if month else U.month_start()
    user, project = (q.get("user") or "").strip() or None, (q.get("project") or "").strip() or None
    rep = U.report(F.MODE, since, user=user, project=project, limit=5000 if q.get("format") == "csv" else 300)
    names = AUTH.user_names()
    if q.get("format") == "csv":                                 # 明細を CSV で（表計算で開けるよう BOM 付き）
        import csv
        import io
        buf = io.StringIO()
        wr = csv.writer(buf)
        wr.writerow(["at", "user", "user_name", "project", "task", "provider", "model", "usd", "input_tokens", "output_tokens"])
        for r in rep["rows"]:
            wr.writerow([r["at"], r["user"] or "", names.get(r["user"]) or "", r["project"] or "", r["task"], r["provider"] or "", r["model"] or "", r["usd"], r["input_tokens"], r["output_tokens"]])
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        h.send_response(200)
        h.send_header("Content-Type", "text/csv; charset=utf-8")
        h.send_header("Content-Disposition", f'attachment; filename="motto-usage-{since[:7]}.csv"')
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
        return
    cur = since[:7] == U.month_start()[:7]
    for u in rep["users"]:                                       # 今月なら、その人の上限（上限）も付ける
        u["quota"] = U.quota_of(u["user"]) if (cur and u["user"]) else None
    titles, pstates = {}, {}
    for p in rep["projects"]:
        if p["project"]:
            from .. import project as P
            pstates[p["project"]] = P.state_by_slug(p["project"])        # アーカイブ・ゴミ箱・削除済みでも数える（印だけ付ける）
            try:
                titles[p["project"]] = (P.load(p["project"]).get("title_ja") or "")[:40]
            except Exception:
                pass
    org_names = {t["id"]: t["name"] for t in AUTH.list_teams()}
    return h._json(dict(rep, mode=F.MODE, names=names, titles=titles, pstates=pstates, org_names=org_names, filter={"user": user, "project": project}, current=cur,
                        by_user=U.by_user(F.MODE, since), by_task=U.by_task(F.MODE, since), recent=rep["rows"][:100]))


@route("GET", r"/api/admin/tokens", admin=True)
def admin_tokens(h, q):
    if _admin_only(h):
        return
    from .. import tokens as TK
    return h._json({"tokens": TK.list_for(None), "names": AUTH.user_names()})


@route("POST", r"/api/admin/tokens", admin=True)
def admin_revoke_token(h, q):
    if _admin_only(h):
        return
    from .. import tokens as TK
    d = h._read_json()
    if d.get("op") != "revoke":
        return h._error("不明な操作です")
    TK.revoke(d.get("id"))
    return h._json({"ok": True, "tokens": TK.list_for(None), "names": AUTH.user_names()})


def _priced(PR):
    """動画モデルのどれかに単価が入っているか（単価は既定 0。管理者が自分の契約の値を入れる）"""
    from .. import models as M
    try:
        return any(PR.video_per_sec(m, r) for m in M.VIDEO_MODELS.values() for r in (m.resolutions or ()))
    except Exception:
        return False


@route("GET", r"/api/admin/checklist", admin=True)
def checklist(h, q):
    """v2：管理画面のはじめの点検（まだ設定していないこと）。key は画面の文のキー、tab は直す場所"""
    if _admin_only(h):
        return
    from .. import assist as A
    from .. import config as C
    from .. import infra as INF
    from .. import llm as L
    from .. import pricing as PR
    gen_ok = bool(INF.available_video_models())
    api_ok = any(a.get("enabled") for a in L.list_accounts())
    users = AUTH.list_users()
    items = [
        {"key": "chk.gen", "ok": gen_ok or F.MODE != "real", "tab": "infra"},
        {"key": "chk.ai", "ok": api_ok or A.MODE != "real", "tab": "ai"},
        {"key": "chk.signup", "ok": AUTH.signup_mode() != "off" or len(users) > 1, "tab": "settings"},
        {"key": "chk.quota", "ok": C.get("quota.default_usd_month") >= 0 or C.get("quota.default_gen_month") >= 0, "tab": "settings"},
        {"key": "chk.cost", "ok": _priced(PR), "tab": "settings"},
        {"key": "chk.users", "ok": len(users) > 1, "tab": "users"},
    ]
    return h._json({"items": items, "done": sum(1 for i in items if i["ok"]), "total": len(items)})
