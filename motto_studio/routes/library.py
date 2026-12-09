"""制作リストと工場の API
GET  /api/library                 → {stories, factory, runs, today, ready}
GET  /api/library/{id}            → 物語（本文つき）
POST /api/library {op: add|edit|delete|requeue|skip|pick|withdraw|collect|daily, …}
  pick＝候補から制作リストへ加える（工場が脚本を書き始める）／withdraw＝制作リストから下げる（作っていれば止める）／requeue＝戻した・下げた物語をもう一度
  daily（管理者）＝候補に 1 日に推す数と収集の条件 {per_day, origin, kana, min_chars, max_chars}   collect（管理者）＝青空文庫から日本で著作権の切れた小説を収集（{n, origin: jp|all, kana: new|any, min_chars, max_chars}）
  publish＝物語の作品のまだ出していない話を発行先へ出す（{id, target?}。target が無ければ工場の設定の発行先）
POST /api/factory {enabled?, daily_cap?, episodes?, target_seconds?, min_score?, max_rounds?, publish?, publisher?}   工場の設定（自分の分）
GET  /api/factory/publishers      → {publishers: [{id, label, default, configured}], current}   選べる発行先
POST /api/factory/run_now         → すぐ 1 歩進める
POST /api/factory/stop {run}      → 今の回を止める（物語は stuck に。作品はそのまま残る）
"""
from .. import collect as COL
from .. import factory as FAC
from .. import library as LIB
from .. import publishers as PUB
from . import route


def _me(h):
    if not h.user:
        h._error("ログインが必要です", 401)
        return None
    return h.user


def _ready(uid=None):
    from .. import models as M
    from .. import images as IM
    tid = LIB.settings(uid)["publisher"] if uid else PUB.DEFAULT
    return {"video": bool(M.video_ready()["short"]), "image": bool(IM.gen_state(None)["ok"]),
            "publisher": {"id": tid, "label": PUB.label(tid), "configured": PUB.configured(tid, None)}}   # 工場の発行先の設定がそろっているか


def _progress(r):
    """制作の進み：できた話・全部の話・公開した話・向き（作品が無ければ空）"""
    if not r.get("slug") or r.get("project_state") in ("trash", "purged", "missing"):
        return {"eps_done": None, "eps_total": None, "eps_sent": None, "aspect": (r.get("detail") or {}).get("aspect")}
    try:
        from .. import project as P
        pj, eps = _view(r["slug"])
        return {"eps_done": sum(1 for e in eps if e.get("phase") in ("done", "finished")), "eps_total": len(eps), "eps_target": FAC.target_eps(r, len(eps)),
                "eps_sent": len(PUB.sent(pj)), "aspect": P.aspect_of(pj), "pub_hold": _pub_hold(r, pj), "adapt": _adapt(pj)}
    except Exception:
        return {"eps_done": None, "eps_total": None, "eps_sent": None, "aspect": None}


_VIEW = {}                                                               # slug → (project.json の更新時刻, (軽い作品, 話の段階))


def _view(slug):
    """原作ライブラリの札に要る作品の中身だけ（設定・話の id と番号・公開した話・話ごとの段階）。project.json が変わっていなければ前の物
    （原作ライブラリを開くたびと 15 秒ごとの描き直しで 40 本を読み直し、1 回 2 秒近くかかっていた）"""
    from .. import project as P
    from .. import server as S
    mt = P.project_path(slug).stat().st_mtime_ns
    hit = _VIEW.get(slug)
    if hit and hit[0] == mt:
        return hit[1]
    pj = P.load(slug)
    eps = [{"phase": e.get("phase")} for e in (S._short_view(pj) or {}).get("eps") or []]
    slim = {"slug": slug, "settings": pj.get("settings") or {}, "publish": {"eps": PUB.sent(pj)},
            "episodes": [{"id": e.get("id"), "n": e.get("n")} for e in pj.get("episodes") or []]}
    _VIEW[slug] = (P.project_path(slug).stat().st_mtime_ns, (slim, eps))   # 読むときに形式の補完で保存することがあるので、読んだあとの時刻でおぼえる
    return slim, eps


_ADAPT_CACHE = {}


def _adapt(pj):
    """原作の改編の札：核抽出なら大綱の 3 つの決め（削った線・合わせた人物・大きな見せ場の話）と点検の結果。原作どおりなら mode だけ"""
    from .. import project as P
    from .. import outline as OL
    if not P.is_original(pj):
        return None
    if not P.is_adapted(pj):
        return {"mode": "faithful"}
    f = OL.path(pj["slug"])
    try:
        mt = f.stat().st_mtime
    except OSError:
        return {"mode": "core", "outline": None}
    hit = _ADAPT_CACHE.get(pj["slug"])
    if not hit or hit[0] != mt:
        o = OL.load(pj["slug"])
        hit = (mt, dict(OL.decisions(o) or {}, fails=OL.check(o, P.original_text(pj["slug"]))[:10] if o else ["大綱が JSON として読めません"]))
        _ADAPT_CACHE[pj["slug"]] = hit
    return {"mode": "core", "outline": hit[1]}


def _pub_hold(r, pj):
    """公開されていない理由（工場の札の印）：
    公開しない設定（off）／いちばん前のまだ出していない話が合格していない（話の順に出すので、後ろの話も待つ）"""
    st = LIB.settings(r["user"])
    if not st.get("publish"):
        return {"why": "off"}
    sent = PUB.sent(pj)
    rec = (r.get("detail") or {}).get("ep_pub") or {}
    for idx, ep in enumerate(pj.get("episodes") or [], 1):
        try:
            epno = int(ep.get("n") or idx)
        except (TypeError, ValueError):
            epno = idx
        if str(epno) in sent:
            continue
        x = rec.get(ep.get("id")) or {}
        if "total" in x and x["total"] < st["min_score"] - FAC.SCORE_GRACE:
            return {"why": "score", "ep": epno, "score": x["total"], "min": st["min_score"], "fixing": bool(x.get("fixing")),
                    "rounds": int(x.get("fix_round") or 0), "limit": FAC._early_limit(st, x), "nofix": bool(x.get("nofix"))}
        return None
    return None


def _state(user):
    uid = user["id"]
    runs = LIB.runs_for(uid, 300)
    for r in runs:                                                       # 作品がゴミ箱・アーカイブに入っていれば、記録に印を付ける（記録は消さない）
        r["project_state"] = LIB.project_state(r.get("slug"))
        r["archived"] = bool((r.get("detail") or {}).get("archived"))
    stories = LIB.visible(user)
    for st in stories:                                                    # 8 つの問いの答え（全部で 1 MB）は一覧に載せず、開いたときに取る（数だけ残す）
        tr = st.get("triage")
        if isinstance(tr, dict) and tr.get("checks"):
            st["triage"] = dict({k: v for k, v in tr.items() if k != "checks"}, checks_n=[sum(1 for c in tr["checks"] if c.get("yes")), len(tr["checks"])])
    for st in stories:                                                    # 物語の作品がゴミ箱・アーカイブなら印（開くの道は出さない）
        st["project_state"] = LIB.project_state(st.get("slug")) if st.get("slug") else None
    seen = set()
    for r in runs:                                                       # 工場の札の分け方と進み。進みは物語ごとの最新の回だけ（作品を読むので 80 本まで）
        r["category"] = LIB.category(r)
        r["latest"] = r["story"] not in seen
        if r["latest"] and len(seen) < 80:
            r.update(_progress(r))
        seen.add(r["story"])
    return {"stories": stories, "factory": LIB.settings(uid), "runs": runs, "publishers": PUB.listing(),
            "active": LIB.active_run(uid), "actives": LIB.active_runs(uid), "paused": LIB.paused_runs(uid), "today": {"started": LIB.count_started_today(uid), "published": LIB.count_today(uid, "published_at")},
            "ready": _ready(uid), "collect": dict(COL.status(), daily=COL.daily_settings(), today=COL.today_added()) if user.get("admin") else None}


@route("GET", r"/api/library")
def get_library(h, q):
    user = _me(h)
    if user:
        return h._json(_state(user))


@route("GET", r"/api/library/(?P<sid>st_[0-9a-f]+)")
def get_story(h, q, sid):
    user = _me(h)
    if not user:
        return
    s = LIB.get(sid, text=q.get("lite") != "1")                         # lite=1：本文なし（一覧で 8 つの問いを開いたとき）
    if not LIB.can_see(s, user):
        return h._error("その物語はありません", 404)
    return h._json(s)


@route("POST", r"/api/library")
def post_library(h, q):
    user = _me(h)
    if not user:
        return
    d = h._read_json()
    op = d.get("op")
    if op == "collect":
        if not user.get("admin"):
            return h._error("収集は管理者だけが使えます", 403)
        def num(k, lo, hi, dv):
            try:
                return max(lo, min(hi, int(d.get(k) or dv)))
            except (TypeError, ValueError):
                return dv
        lo = num("min_chars", 500, 500_000, 3000)
        if not COL.start(user["id"], n=num("n", 1, 50, 5), origin="all" if d.get("origin") == "all" else "jp",
                         kana="any" if d.get("kana") == "any" else "new", min_chars=lo, max_chars=max(lo, num("max_chars", 1000, 2_000_000, 60000)),
                         share=d.get("share", True)):
            return h._error("収集はもう動いています")
        return h._json(_state(user))
    if op in ("pause_all", "resume_all"):                               # 一括で止める・続める（自分の工場）
        r = (FAC.pause_all if op == "pause_all" else FAC.resume_all)(user["id"], by=user["id"])
        return h._json(dict(_state(user), bulk=r))
    if op == "daily_on":
        if not user.get("admin"):
            return h._error("収集は管理者だけが使えます", 403)
        COL.set_daily_on(bool(d.get("on")), by=user["id"])
        return h._json(_state(user))
    if op == "daily":
        if not user.get("admin"):
            return h._error("収集は管理者だけが使えます", 403)
        try:
            COL.save_daily(int(d.get("per_day") or 0), user["id"], {k: d.get(k) for k in ("n", "origin", "kana", "min_chars", "max_chars") if d.get(k) is not None}, by=user["id"])
        except (TypeError, ValueError) as e:
            return h._error(str(e))
        return h._json(_state(user))
    if op == "add":
        if not d.get("rights"):
            return h._error("使う権利のある物語だけを登録できます（確かめた印を付けてください）")
        LIB.add(user["id"], d.get("title"), d.get("text"), d.get("author") or "", d.get("genres") or [], d.get("note") or "", share=d.get("share", True))
        FAC.kick()
        return h._json(_state(user))
    s = LIB.get(d.get("id") or "")
    if not LIB.can_see(s, user):
        return h._error("その物語はありません", 404)
    if not LIB.can_edit(s, user):
        return h._error("この物語を変えられるのは、登録した人と管理者だけです", 403)
    if op == "edit":
        LIB.edit(s["id"], title=d.get("title"), author=d.get("author"), note=d.get("note"), genres=d.get("genres"))
    elif op == "delete":
        LIB.delete(s["id"])
    elif op == "requeue":
        if s["status"] == "running":
            return h._error("工場が作っている最中です")
        if s["status"] == "published" and not d.get("again"):
            return h._error("この物語はもう公開しました。もう一度作ると同じ話が 2 本公開されます", 409)
        LIB.requeue(s["id"])
        FAC.kick()
    elif op == "pick":
        if s["status"] != "candidate":
            return h._error("候補にある物語だけを加えられます")
        try:                                                           # 加えるときに向き・改編の幅も決める
            if "aspect" in d:
                LIB.set_aspect(s["id"], d.get("aspect"))
            if "adapt" in d:
                LIB.set_adapt(s["id"], d.get("adapt"))
        except ValueError as e:
            return h._error(str(e), 409)
        LIB.set_status(s["id"], "new")
        FAC.kick()
    elif op == "to_pool":
        if s["status"] != "skipped":
            return h._error("使わない物語だけを候補に戻せます")
        LIB.set_status(s["id"], "candidate")
        LIB.set_skip_reason(s["id"], "")
    elif op == "retry":                                                # 人の判断待ちの制作を止まった所からもう一度
        run = next((r for r in LIB.runs_for(s["owner"], 300) if r["story"] == s["id"]), None)
        if not run:
            return h._error("この物語の制作がありません")
        try:
            FAC.retry_run(run["id"], by=user["id"])
        except ValueError as e:
            return h._error(str(e), 409)
    elif op in ("aspect", "adapt"):                                    # 物語の向き（9:16・16:9）・改編の幅（core・faithful）
        try:
            {"aspect": LIB.set_aspect, "adapt": LIB.set_adapt}[op](s["id"], d.get(op))
        except ValueError as e:
            return h._error(str(e), 409)
    elif op == "trial_continue":                                       # 試しで止めた制作を続ける（more＝あと何話。無ければ最後まで）
        run = LIB.run_of_story(s["id"])
        if not run:
            return h._error("この物語の制作がありません")
        try:
            FAC.continue_trial(run["id"], more=int(d.get("more") or 0) or None, by=user["id"])
        except ValueError as e:
            return h._error(str(e), 409)
    elif op == "stop_at":                                              # 第 n 話まで作ったら止める（0＝外す）
        run = LIB.run_of_story(s["id"]) or LIB.paused_run_of_story(s["id"])
        if not run:
            return h._error("この物語の制作がありません")
        try:
            FAC.set_stop_at(run["id"], d.get("n"), by=user["id"])
        except (ValueError, TypeError) as e:
            return h._error(str(e), 409)
    elif op == "publish":                                              # 物語の作品を手で発行先へ出す（工場の公開を切っていても出せるように）
        if not s.get("slug"):
            return h._error("この物語の作品がまだありません")
        from .. import auth as AUTH
        from .. import project as P
        if not AUTH.can_edit(P.load(s["slug"]), user):
            return h._error("この作品を公開できるのは持ち主と管理者だけです", 403)
        try:
            PUB.start(s["slug"], d.get("target") or LIB.settings(user["id"])["publisher"], user)
        except PUB.PublishError as e:
            return h._error(str(e), 409)
    elif op == "fix_again":                                            # 公開を止めている話をもう一度直す
        run = LIB.run_of_story(s["id"]) or LIB.paused_run_of_story(s["id"])
        if not run:
            return h._error("この物語の制作がありません")
        try:
            FAC.fix_again(run["id"], by=user["id"])
        except ValueError as e:
            return h._error(str(e), 409)
    elif op in ("pause", "resume"):                                       # 制作を止める・続ける（作品はそのまま）
        run = LIB.run_of_story(s["id"]) if op == "pause" else LIB.paused_run_of_story(s["id"])
        if not run:
            return h._error("この物語の制作がありません")
        try:
            (FAC.pause_run if op == "pause" else FAC.resume_run)(run["id"], by=user["id"])
        except ValueError as e:
            return h._error(str(e), 409)
    elif op == "withdraw":
        run = LIB.run_of_story(s["id"])
        if run:
            lk = FAC._user_lock(run["user"])                         # 工場の 1 歩と重ねない
            if not lk.acquire(timeout=90):
                return h._error("工場が今ちょうど作業中です。1〜2 分してからもう一度押してください", 409)
            try:
                if run.get("slug"):
                    from .. import server as S
                    try:
                        S.stop_make_rest(run["slug"])
                    except Exception:
                        pass
                LIB.update_run(run["id"], state="withdrawn", reason="制作リストから取り下げました", log="ユーザーが制作リストから取り下げました")
            finally:
                lk.release()
        LIB.set_status(s["id"], "withdrawn")
    elif op == "skip":
        if s["status"] == "running":
            return h._error("工場が作っている最中です")
        LIB.set_status(s["id"], "skipped")
        LIB.set_skip_reason(s["id"], d.get("reason") or "")             # 人が使わないにした理由（あとで見返せるように）
    else:
        return h._error("不明な操作です")
    return h._json(_state(user))


@route("POST", r"/api/factory")
def post_factory(h, q):
    user = _me(h)
    if not user:
        return
    try:
        LIB.save_settings(user["id"], h._read_json())
    except ValueError as e:
        return h._error(str(e))
    FAC.kick()
    return h._json(_state(user))


@route("GET", r"/api/factory/publishers")
def get_publishers(h, q):
    """選べる発行先と、いま工場が使う発行先"""
    user = _me(h)
    if not user:
        return
    return h._json({"publishers": PUB.listing(), "current": LIB.settings(user["id"])["publisher"]})


@route("POST", r"/api/factory/run_now")
def run_now(h, q):
    user = _me(h)
    if not user:
        return
    import threading
    threading.Thread(target=FAC.step_user, args=(user["id"],), kwargs={"wait": False}, daemon=True, name="factory-run-now").start()   # 1 歩は数分かかることがあるので裏で進め、すぐ返す（前の 1 歩が動いていれば何もしない）
    return h._json(_state(user))


@route("POST", r"/api/factory/stop")
def stop_run(h, q):
    user = _me(h)
    if not user:
        return
    lk = FAC._user_lock(user["id"])                                  # 工場の 1 歩（点付けなど数分かかる）と重ねない。重なると、その 1 歩が止めた状態を上書きしていた
    if not lk.acquire(timeout=90):
        return h._error("工場が今ちょうど作業中です。1〜2 分してからもう一度押してください", 409)
    try:
        run = LIB.active_run(user["id"])
        if not run:
            return h._error("動いている回はありません")
        if run.get("slug"):                                          # 作品の生成も止める（印を付けるだけでは裏で作り続けてお金を使っていた）
            from .. import server as S
            try:
                S.stop_make_rest(run["slug"])
            except Exception:
                pass
        LIB.update_run(run["id"], state="stuck", reason="止めました", log="ユーザーが止めました")
        LIB.set_status(run["story"], "stuck")
    finally:
        lk.release()
    return h._json(_state(user))


@route("POST", r"/api/factory/run")
def post_run(h, q):
    """工場の記録 1 つ：{op: archive|unarchive, id}"""
    user = _me(h)
    if not user:
        return
    d = h._read_json()
    if d.get("op") not in ("archive", "unarchive"):
        return h._error("op は archive か unarchive です")
    try:
        LIB.set_run_archived(str(d.get("id") or ""), user["id"], d["op"] == "archive")
    except KeyError as e:
        return h._error(str(e.args[0]), 404)
    except ValueError as e:
        return h._error(str(e), 409)
    return h._json(_state(user))
