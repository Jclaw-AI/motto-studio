"""上の帯（ヘッダー）に出す今の状態。ヘッダーは状態の知らせだけ（サービス・進み具合・ログイン・言語）にし、ほかは左のナビへ置く。
どの画面（作品画面・制作リスト・使用量・アカウント・管理画面）も同じこの 1 つを読む。
GET /api/status → {mode, dev, auth, me, quota, factory, feedback_open, resources}"""
from .. import assist as A
from .. import auth as AUTH
from .. import generation as F
from .. import factory as FAC
from .. import library as LIB
from .. import publishers as PUB
from . import route


def _factory(uid):
    """自分の工場が今作っている 1 本：{title, slug, state, ep, phase, eta_min}。無ければ None"""
    run = LIB.active_run(uid) if uid else None
    if not run:
        return None
    from .. import project as P
    from .. import server as S
    out = {"id": run["id"], "slug": run.get("slug"), "state": run["state"], "title": "", "ep": None, "eps": 0, "phase": None, "eta_min": None}
    st = LIB.get(run["story"]) if run.get("story") else None
    out["title"] = (st or {}).get("title") or ""
    try:
        pj = P.load(run["slug"]) if run.get("slug") else None
        sv = S._short_view(pj) if pj else None
    except Exception:
        sv = None
    if sv:
        eps = sv.get("eps") or []
        cur = next((e for e in eps if e.get("phase") not in ("done", "finished")), None)
        out.update(eps=len(eps), ep=(cur or {}).get("n"), phase=(cur or sv).get("phase"), eta_min=sv.get("eta_min") or None)
    return out


MANUAL_DAYS = 7                  # 総覧に出す、工場の外で作っている作品：この日数のうちに変えたもの（管理者の総覧で全員の分が見えるように。日付の札で 7 日まで絞れる）
MANUAL_MAX = 60


def _ep_play(pj, ep_id):
    """総覧の話の札の試写（話の札にマウスを載せると動画を再生する）：
    いちばん新しい 1 本につないだ動画（exports/<話>_joined_*.mp4）。まだ無ければ、その話の最初の採用中のビートの動画。返り値 {url, joined, at} か None"""
    import os
    from .. import project as P
    d = P.PROJECTS_DIR / pj["slug"]
    try:
        xs = sorted((d / "exports").glob(f"{ep_id}_joined_*.mp4"), key=os.path.getmtime)
    except OSError:
        xs = []
    if xs:
        f = xs[-1]
        return {"url": f"/api/file?path={pj['slug']}/exports/{f.name}", "joined": True, "at": int(os.path.getmtime(f))}
    for c in sorted([c for c in pj.get("cuts") or [] if c.get("episode") == ep_id], key=lambda c: c.get("n") or 0):
        v = P.selected_version(c, "video") if (c.get("video") or {}).get("versions") else None
        if v and v.get("path") and (d / v["path"]).exists():
            return {"url": f"/api/file?path={pj['slug']}/{v['path']}", "joined": False, "at": int(os.path.getmtime(d / v["path"]))}
    return None


def _manual_cards(skip, users, per_proj, proj_total):
    """工場の回に入っていない作品（作品画面で人が作っているもの）のうち、MANUAL_DAYS 日以内に変えた短い作品を、工場の回と同じ形の札にする（全員）"""
    import os
    import time
    from .. import project as P
    from .. import server as S
    now, out = time.time(), []
    cands = []
    for d in P.PROJECTS_DIR.iterdir():
        f = d / "project.json"
        if d.name in skip or not f.is_file():
            continue
        try:
            mt = os.path.getmtime(f)
        except OSError:
            continue
        if now - mt <= MANUAL_DAYS * 86400:
            cands.append((mt, d.name))
    for mt, slug in sorted(cands, reverse=True)[:MANUAL_MAX]:
        try:
            pj = P.load(slug)
            sv = S._short_view(pj)
        except Exception:
            continue
        if not sv:
            continue
        cuts = pj.get("cuts") or []
        eps = [e.get("phase") for e in sv.get("eps") or []]
        sent = PUB.sent(pj)
        eps_info = []
        for i, e in enumerate(sv.get("eps") or [], 1):
            n = e.get("n") or i
            eps_info.append({"n": n, "phase": e.get("phase"), "score": None, "sent": str(n) in sent, "fixing": False, "rounds": 0, "limit": 0,
                             "play": _ep_play(pj, e.get("id")) if e.get("id") else None})
        try:
            cs = P.cover_candidates(pj)
        except Exception:
            cs = []
        owner = pj.get("owner") or ""
        out.append({"id": "pj_" + slug, "category": "manual", "cover": cs[0] if cs else None, "user": owner,
                    "user_name": (users.get(owner) or {}).get("name") or owner or "—", "slug": slug,
                    "title": pj.get("title_ja") or "", "studio": (pj.get("settings") or {}).get("studio") or "",
                    "state": "manual", "reason": "", "score": None, "eps_total": len(eps), "eps_done": sum(1 for p in eps if p in ("done", "finished")),
                    "phases": eps, "eps_info": eps_info, "eps_sent": len(sent), "pub_hold": None, "min_score": None, "aspect": P.aspect_of(pj),
                    "eps_target": len(eps), "clips": sum(len((c.get("video") or {}).get("versions") or []) for c in cuts),
                    "beats_done": sum(1 for c in cuts if (c.get("video") or {}).get("selected") is not None), "beats": len(cuts),
                    "failed": sum(1 for c in cuts if (c.get("video") or {}).get("status") in ("failed", "gave_up")),
                    "started_at": pj.get("created_at"), "updated_at": None, "published_at": None,
                    "idle_min": int((now - mt) / 60), "alert": None, "last": "",
                    "usd_today": round(per_proj.get(slug, 0.0), 2), "usd_total": round(proj_total.get(slug, 0.0), 2)})
    return out


_TTL = {}                                                                 # 上の帯の重い中身（全作品の順番待ち・生成リソース）を数秒おぼえる（15 秒ごとに全画面から呼ばれる）


def _ttl(key, sec, fn):
    import time
    hit = _TTL.get(key)
    if hit and time.time() - hit[0] < sec:
        return hit[1]
    v = fn()
    _TTL[key] = (time.time(), v)
    return v


_RES = {"at": 0.0, "val": None}
RES_GROUPS = (("llm", ("ai",)), ("video", ("video", "measure")), ("image", ("image",)))   # 上の帯の「生成リソース」：言語モデル・動画・画像を 1 つにまとめる


def resources_summary(admin):
    """足した生成リソースの今（監視と同じ物を 30 秒おぼえる）：{state, bad, groups: [{key, state, ok, total, items: [{name, state, detail?}]}]}。
    管理者でなければ住所などの中身（detail）は出さない"""
    from .admin_monitor import cached
    mon = cached()
    _RES.update(at=mon.get("at") or 0, val=mon.get("services") or [])
    rank = {"down": 3, "unset": 2, "warn": 2, "unknown": 1, "busy": 0, "ok": 0, "off": -1}
    groups, worst, bad = [], -1, 0
    for key, gs in RES_GROUPS:
        xs = [x for x in _RES["val"] if x["group"] in gs]
        items = [{"name": x["name"], "state": x["state"], "group": x["group"], **({"detail": x.get("detail") or ""} if admin else {})} for x in xs]
        live = [x for x in xs if x["state"] != "off"]
        ok = sum(1 for x in live if x["state"] in ("ok", "busy"))
        g = max([rank.get(x["state"], 1) for x in live] or [-1])
        st = "none" if not live else "ng" if ok == 0 else "warn" if g >= 2 else "ok"
        bad += sum(1 for x in live if rank.get(x["state"], 1) >= 2)
        worst = max(worst, {"none": -1, "ok": 0, "warn": 2, "ng": 3}[st])
        groups.append({"key": key, "state": st, "ok": ok, "total": len(live), "items": items})
    alerts = mon.get("alerts") or []
    if any(a.get("level") == "error" for a in alerts):
        worst = max(worst, 3)
    elif alerts:
        worst = max(worst, 2)
    return {"state": {-1: "none", 0: "ok", 1: "ok", 2: "warn", 3: "ng"}[worst], "bad": bad, "groups": groups, "at": mon.get("at"),
            "alerts": [{"level": a["level"], "code": a["code"], "args": a.get("args") or []} for a in alerts] if admin else [],   # 監視と同じ預警（中身に住所が入るので管理者だけ）
            "alert_count": len(alerts)}


def status_dict(h):
    from .. import server as S
    me = h.user
    key = F.key_status()
    admin = bool(me and me.get("admin")) or not AUTH.enabled()
    fb = None
    if admin:
        from .. import feedback as FB
        fb = (FB.counts() or {}).get("open")
    return {"mode": key.get("mode"), "dev": bool(key.get("dev")), "auth": AUTH.enabled(), "me": me,
            "quota": S.quota_for(me) if me else None, "factory": _factory((me or {}).get("id")),
            "feedback_open": fb, "resources": _ttl(("res", admin), 5, lambda: resources_summary(admin)) if admin else None}   # 生成リソースの状態は管理者だけ（作る人には要らない）


@route("GET", r"/api/status")
def status(h, q):
    return h._json(status_dict(h))


@route("GET", r"/api/busy", admin=True)
def busy(h, q):
    """いま止めると途中の作業が切れるか（試験場の見張り tools/dev_watch.py が、立て直す前に聞く）：動いているジョブ（生成・書き出し）とアシスト"""
    from .. import jobs as J
    with J._lock:
        jobs = sum(1 for j in J._jobs.values() if j.status == "running")
    with A._lock:
        runs = sum(1 for r in A._runs.values() if r.status == "running")
    return h._json({"busy": bool(jobs or runs), "jobs": jobs, "assist": runs})


# ---- 総覧（全体の状態・指標・流れ・吞吐） ----

def _video_models():
    """画面に出す動画生成モデルの一覧（server.video_model_table と同じ形）。壊れていても総覧は出す"""
    from .. import server as S
    try:
        return S.video_model_table()
    except Exception:
        return []


def _problems(st):
    """「一切正常」でないときの理由（重い順）"""
    out = []
    q = st.get("quota") or {}
    if q.get("quota") and q.get("left") and ((q["quota"].get("usd_month") is not None and q["left"].get("usd", 1) <= 0) or (q["quota"].get("gen_month") is not None and q["left"].get("gens", 1) <= 0)):
        out.append({"lv": "warn", "key": "ov.p.quota"})
    return out


@route("GET", r"/api/overview")
def overview(h, q):
    import datetime
    import json as _json
    from .. import db as DB
    me = h.user
    uid = (me or {}).get("id")
    admin = bool(me and me.get("admin")) or not AUTH.enabled()
    st = status_dict(h)
    mode = F.MODE
    now = datetime.datetime.now()
    day0 = (now - datetime.timedelta(days=11)).strftime("%Y-%m-%d")
    who, args = ("", []) if admin else (" AND COALESCE(payer,user)=?", [uid])
    day14 = (now - datetime.timedelta(days=13)).strftime("%Y-%m-%d")
    from .. import usage as UG
    rows = DB.q(f"SELECT at, task, {UG.LIST_USD} usd, meta, provider FROM usage WHERE mode=? AND at>=?{who}", [mode, min(day0, day14)] + args)
    days = [(now - datetime.timedelta(days=11 - i)).strftime("%Y-%m-%d") for i in range(12)]
    cost_by_day = {d: 0.0 for d in days}
    vids_by_day = {d: 0 for d in days}
    hours = [(now - datetime.timedelta(hours=23 - i)).strftime("%Y-%m-%dT%H") for i in range(24)]
    sec_by_hour = {x: 0.0 for x in hours}
    by_kind = {"video": 0.0, "image": 0.0, "ai": 0.0}
    today = now.strftime("%Y-%m-%d")
    # 生成の吞吐：時間ごと（24 時間）・日ごと（14 日）の 動画の秒数・本数を、作った送り先（provider）ごとに
    days14 = [(now - datetime.timedelta(days=13 - i)).strftime("%Y-%m-%d") for i in range(14)]
    th = {x: {"sec": 0.0, "clips": 0, "by": {}} for x in hours}
    td = {x: {"sec": 0.0, "clips": 0, "usd": 0.0, "by": {}} for x in days14}
    for r in rows:
        if (r["task"] or "") != "gen.video":
            d14 = str(r["at"])[:10]
            if d14 in td:
                td[d14]["usd"] += float(r["usd"] or 0)
            continue
        try:
            sec = float((_json.loads(r["meta"] or "{}") or {}).get("seconds") or 0)
        except (ValueError, TypeError):
            sec = 0.0
        res = r["provider"] or "cloud"
        for bucket in (th.get(str(r["at"])[:13]), td.get(str(r["at"])[:10])):
            if bucket is not None:
                bucket["sec"] += sec
                bucket["clips"] += 1
                bucket["by"][res] = round(bucket["by"].get(res, 0.0) + sec, 1)
        if str(r["at"])[:10] in td:
            td[str(r["at"])[:10]]["usd"] += float(r["usd"] or 0)
    for r in rows:
        d = str(r["at"])[:10]
        if d in cost_by_day:
            cost_by_day[d] += float(r["usd"] or 0)
        t = r["task"] or ""
        if t == "gen.video":
            if d in vids_by_day:
                vids_by_day[d] += 1
            hk = str(r["at"])[:13]
            if hk in sec_by_hour:
                try:
                    sec_by_hour[hk] += float((_json.loads(r["meta"] or "{}") or {}).get("seconds") or 0)
                except (ValueError, TypeError):
                    pass
        if d == today:
            k = "video" if t == "gen.video" else "image" if t in ("gen.image", "gen.asset", "gen.storyboard", "gen.thumb") else "ai" if t.startswith("ai.") else None
            if k:
                by_kind[k] += float(r["usd"] or 0)
    month = DB.q1(f"SELECT COALESCE(SUM({UG.LIST_USD}),0) s FROM usage WHERE mode=? AND at>=?{who}", [mode, now.strftime("%Y-%m-01")] + args)["s"]
    # 工場と制作リスト
    lib = {"new": 0, "running": 0, "stuck": 0, "published": 0}
    if uid:
        for r in DB.q("SELECT status, COUNT(*) n FROM stories WHERE owner=? GROUP BY status", (uid,)):
            if r["status"] in lib:
                lib[r["status"]] = int(r["n"])
    scores = [float(r["score"]) for r in DB.q("SELECT score FROM factory_runs WHERE user=? AND score IS NOT NULL AND started_at>=? ORDER BY started_at DESC LIMIT 20",
                                              (uid or "", (now - datetime.timedelta(days=30)).strftime("%Y-%m-%d")))]
    fset = LIB.settings(uid) if uid else None
    runs_today = {"published": LIB.count_today(uid, "published_at") if uid else 0,
                  "stuck": int(DB.q1("SELECT COUNT(*) n FROM factory_runs WHERE user=? AND state='stuck' AND substr(updated_at,1,10)=?", (uid or "", today))["n"]),
                  "started": LIB.count_started_today(uid) if uid else 0}
    last = DB.q1("SELECT score FROM factory_runs WHERE user=? AND score IS NOT NULL ORDER BY updated_at DESC LIMIT 1", (uid or "",))
    # 動画モデルの 1 秒の単価
    from .. import models as M
    from .. import pricing as PR
    price = {}
    for key, m in M.VIDEO_MODELS.items():
        try:
            price[key] = PR.video_per_sec(m, next(iter(m.price_per_sec or {r: 0 for r in m.resolutions})))
        except Exception:
            price[key] = None
    probs = _problems(st)
    if admin:                                                         # 監視の預警も同じ一覧に（上の帯・監視と同じ答えにする）
        from .admin_monitor import cached
        for a in cached().get("alerts") or []:
            probs.append({"lv": "ng" if a["level"] == "error" else "warn", "key": "alert." + a["code"], "args": a.get("args") or []})
    services = None
    if admin:                                                         # 足した生成リソースをすべて（監視と同じ物）
        try:
            from .admin_monitor import cached
            services = cached()["services"]
        except Exception:
            services = None
    return h._json({**st, "problems": probs, "machines": None, "price": price, "video_models": _video_models(), "services": services,
                    "days": [{"d": d[5:], "usd": round(cost_by_day[d], 4), "videos": vids_by_day[d]} for d in days],
                    "hours": [{"h": x[11:13], "sec": round(sec_by_hour[x], 1), "clips": th[x]["clips"], "by": th[x]["by"]} for x in hours],
                    "days14": [{"d": x[5:], "sec": round(td[x]["sec"], 1), "clips": td[x]["clips"], "usd": round(td[x]["usd"], 4), "by": td[x]["by"]} for x in days14],
                    "today": {"usd": round(sum(by_kind.values()), 4), "by_kind": {k: round(v, 4) for k, v in by_kind.items()}, "videos": vids_by_day[today]},
                    "month_usd": round(float(month or 0), 4), "library": lib, "factory_settings": fset, "runs_today": runs_today,
                    "avg_score": round(sum(scores) / len(scores), 1) if scores else None, "last_score": last["score"] if last else None,
                    "scope": "all" if admin else "mine"})


STALL_MIN = 45                                                        # 動いている回で、作品がこの分数変わらなければ「止まっているかも」


@route("GET", r"/api/overview/board", admin=True)
def overview_board(h, q):
    """総覧の「総覧」（管理者。今日何本・何本作っている・進み具合・止まり・資源・費用・人を全員の分まとめて見る）。
    全員の工場の回（動いている回と、今日始めた・止まった・公開した回）・人ごとの費用と動き・作品ごとの費用"""
    import datetime
    import os
    import time
    from .. import db as DB
    from .. import project as P
    from .. import server as S
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    month0 = now.strftime("%Y-%m-01")
    mode = F.MODE
    users = {u["id"]: u for u in AUTH.list_users()}
    # 費用：人ごと（今日・今月・種類）と作品ごと（今日・全部）
    per_user, per_proj = {}, {}
    kind_of = lambda t: "video" if t == "gen.video" else "image" if t in ("gen.image", "gen.asset", "gen.storyboard", "gen.thumb") else "ai"   # noqa: E731
    from .. import usage as UG
    for r in DB.q(f"SELECT COALESCE(payer,user) u, project, task, substr(at,1,10) d, SUM({UG.LIST_USD}) s, COUNT(*) n FROM usage WHERE mode=? AND at>=? GROUP BY u, project, task, d",
                  (mode, min(month0, today))):
        u = per_user.setdefault(r["u"] or "", {"today": 0.0, "month": 0.0, "videos_today": 0, "by_kind": {"video": 0.0, "image": 0.0, "ai": 0.0}, "projects_today": set()})
        s = float(r["s"] or 0)
        u["month"] += s
        if r["d"] == today:
            u["today"] += s
            u["by_kind"][kind_of(r["task"] or "")] += s
            if r["task"] == "gen.video":
                u["videos_today"] += int(r["n"])
            if r["project"]:
                u["projects_today"].add(r["project"])
            if r["project"]:
                per_proj[r["project"]] = per_proj.get(r["project"], 0.0) + s
    proj_total = {r["project"]: float(r["s"] or 0) for r in DB.q(f"SELECT project, SUM({UG.LIST_USD}) s FROM usage WHERE mode=? AND project IS NOT NULL GROUP BY project", (mode,))}
    # 工場の回：動いている回と、今日始めた・今日止まった・今日公開した回（全員）
    act = LIB.ACTIVE
    sett = {}                                                       # 人ごとの工場の設定（試しの数）
    rows = DB.q(f"SELECT * FROM factory_runs WHERE state IN ({','.join('?' * len(act))}) OR state='paused' OR substr(started_at,1,10)=? OR substr(updated_at,1,10)=? OR substr(published_at,1,10)=? ORDER BY started_at",
                (*act, today, today, today))                          # 人が止めた回も出す（止めている作品が見えなかった）
    runs = []
    newest = {}
    for r in rows:                                                      # 物語ごとのいちばん新しい回（並べ直した物語の、前の止まった回は出さない）
        if (r["started_at"] or "") >= newest.get(r["story"], ("", ""))[0]:
            newest[r["story"]] = (r["started_at"] or "", r["id"])
    for r in rows:
        r = LIB._run(r)
        story = LIB.get(r["story"]) or {}
        if r["state"] not in act and r["state"] != "paused" and (not story or (r.get("detail") or {}).get("archived") or newest.get(r["story"], ("", r["id"]))[1] != r["id"]):
            continue                                                    # 原作ライブラリで消した物語・しまった記録の止まった回は出さない（消したのに総覧に残っていた）
        slug = r.get("slug")
        pj, sv = {}, {}
        if slug:
            try:
                pj = P.load(slug)
                sv = S._short_view(pj) or {}
            except Exception:
                pj = {}
        eps = [e.get("phase") for e in sv.get("eps") or []]
        cuts = pj.get("cuts") or []
        ust = sett.setdefault(r["user"], LIB.settings(r["user"]))
        sent = PUB.sent(pj)
        rec = (r.get("detail") or {}).get("ep_pub") or {}
        eps_info = []                                                   # 話ごとの点・公開先に出したか・直しているか（総覧で一目で見る）
        for i, e in enumerate(sv.get("eps") or [], 1):
            x = rec.get(e.get("id")) or {}
            n = e.get("n") or i
            eps_info.append({"n": n, "phase": e.get("phase"), "score": x.get("total"), "sent": str(n) in sent, "fixing": bool(x.get("fixing")),
                             "rounds": int(x.get("fix_round") or 0), "limit": FAC._early_limit(ust, x),
                             "play": _ep_play(pj, e.get("id")) if e.get("id") else None})
        try:
            from .library import _pub_hold
            hold = _pub_hold(r, pj) if pj else None
        except Exception:
            hold = None
        mtime = None
        if slug:
            try:
                mtime = os.path.getmtime(P.PROJECTS_DIR / slug / "project.json")
            except OSError:
                mtime = None
        idle_min = int((time.time() - mtime) / 60) if mtime else None
        alert = None
        if LIB.category(r) == "attention":                              # 人の判断が要るものだけ（下げた・公開しない設定で合格は出さない）
            alert = "stuck"
        elif r["state"] == "waiting":
            alert = "waiting"
        elif r["state"] in act and LIB.category(r) == "running" and idle_min is not None and idle_min >= STALL_MIN:   # 試しで止めた（trial_hold）は止めて待っているので「無進展」にしない
            alert = "stalled"
        log = r.get("log") or []
        cover = None
        if pj:
            try:
                cs = P.cover_candidates(pj)
                cover = cs[0] if cs else None
            except Exception:
                cover = None
        runs.append({"id": r["id"], "category": LIB.category(r), "story": r["story"], "story_status": story.get("status"), "cover": cover, "user": r["user"], "user_name": (users.get(r["user"]) or {}).get("name") or r["user"], "slug": slug,
                     "title": pj.get("title_ja") or story.get("title") or "", "studio": (pj.get("settings") or {}).get("studio") or "",
                     "state": r["state"], "reason": r.get("reason") or "", "score": r.get("score"),
                     "eps_total": len(eps), "eps_done": sum(1 for p in eps if p in ("done", "finished")), "phases": eps,
                     "eps_info": eps_info, "eps_sent": len(sent), "pub_hold": hold, "min_score": ust.get("min_score"), "aspect": P.aspect_of(pj) if pj else None,
                     "eps_target": FAC.target_eps(r, len(eps), ust),   # 試しの作品は試しの数まで
                     "clips": sum(len((c.get("video") or {}).get("versions") or []) for c in cuts),
                     "beats_done": sum(1 for c in cuts if (c.get("video") or {}).get("selected") is not None),
                     "beats": len(cuts), "failed": sum(1 for c in cuts if (c.get("video") or {}).get("status") in ("failed", "gave_up")),
                     "started_at": r.get("started_at"), "updated_at": r.get("updated_at"), "published_at": r.get("published_at"),
                     "idle_min": idle_min, "alert": alert, "last": (log[-1] if log else {}).get("text", "")[:200],
                     "usd_today": round(per_proj.get(slug, 0.0), 2) if slug else 0, "usd_total": round(proj_total.get(slug, 0.0), 2) if slug else 0})
    started_today = [x for x in runs if (x["started_at"] or "")[:10] == today]
    fac_slugs = {r["slug"] for r in DB.q("SELECT DISTINCT slug FROM factory_runs WHERE slug IS NOT NULL")}   # 工場で作った作品（下げた・終わった回も）は工場の札だけに出す
    manual = _manual_cards(fac_slugs, users, per_proj, proj_total)
    summary = {"started_today": len(started_today), "active": sum(1 for x in runs if x["state"] in act),
               "producing": sum(1 for x in runs if x["state"] in ("producing", "scoring", "fixing", "creating")),
               "waiting": sum(1 for x in runs if x["state"] == "waiting"),
               "stuck_today": sum(1 for x in runs if x["category"] == "attention"),
               "published_today": sum(1 for x in runs if (x["published_at"] or "")[:10] == today),
               "alerts": sum(1 for x in runs if x["alert"] in ("stuck", "stalled")),
               "eps_done": sum(min(x["eps_done"], x["eps_target"]) for x in runs if x["state"] in act), "eps_total": sum(x["eps_target"] for x in runs if x["state"] in act),   # 今作る予定の話（試しは試しの数）
               "queued": int(DB.q1("SELECT COUNT(*) n FROM stories WHERE status='new'")["n"]),
               "usd_today": round(sum(u["today"] for u in per_user.values()), 2), "usd_month": round(sum(u["month"] for u in per_user.values()), 2),
               "videos_today": sum(u["videos_today"] for u in per_user.values())}
    # 人：全員の 最後に使った時刻・今日の費用・今日の動画・動いている回・今日さわった作品
    last_seen = {r["user"]: float(r["l"] or 0) for r in DB.q("SELECT user, MAX(last) l FROM sessions WHERE ua!='factory' GROUP BY user")}
    people = []
    for uid, u in users.items():
        pu = per_user.get(uid) or {"today": 0.0, "month": 0.0, "videos_today": 0, "by_kind": {}, "projects_today": set()}
        ls = last_seen.get(uid)
        try:
            fs = LIB.settings(uid)
        except Exception:
            fs = {}
        people.append({"id": uid, "name": u.get("name") or uid, "admin": bool(u.get("admin")), "last_seen": ls,
                       "online": bool(ls and time.time() - ls < 600), "usd_today": round(pu["today"], 2), "usd_month": round(pu["month"], 2),
                       "by_kind": {k: round(v, 2) for k, v in (pu.get("by_kind") or {}).items()}, "videos_today": pu["videos_today"],
                       "projects_today": len(pu["projects_today"]), "runs_active": sum(1 for x in runs if x["user"] == uid and x["state"] in act),
                       "factory_on": bool(fs.get("enabled"))})
    people.sort(key=lambda p: (-p["usd_today"], -(p["last_seen"] or 0)))
    return h._json({"summary": summary, "runs": runs + manual, "people": people, "stall_min": STALL_MIN})


@route("GET", r"/api/overview/metrics", admin=True)
def overview_metrics(h, q):
    """総覧の「指標」：近 7 日の産量・失敗の理由（作品つき）・時間帯"""
    import datetime
    from .. import db as DB
    from .. import ov_metrics as OM

    def loader():
        d0 = (datetime.datetime.now() - datetime.timedelta(days=6)).strftime("%Y-%m-%d")
        rows = [(r["at"], r["provider"]) for r in DB.q("SELECT at, provider FROM usage WHERE mode=? AND task='gen.video' AND at>=?", [F.MODE, d0])]
        return {"video_rows": rows}
    return h._json(OM.cached(loader))
