"""工場：制作リストの物語を、人が押さずに、作品にして・確かめて・点を付けて・直して・公開して・知らせる（v2）。

ユーザーごとに 1 本ずつ進める（同時に 2 本は作らない）。段階（factory_runs.state）：
  creating   物語を 1 つ取り、その人として作品を作って全自動を始める（画面の「原作から作り始める」と同じ API を、その人のログインで呼ぶ）
  producing  サーバーの全自動（脚本 → 素材 → 動画、ビートごとの点検と作り直し）が終わるのを待つ
  scoring    話ごとに点を付ける（scoring.py。作品の点＝いちばん低い話の点）
  fixing     点が合格点に届かない：点を下げたビートを、点検の理由を添えて直す（画面の「ここを直す」と同じ）。直し終わったら scoring へ
  waiting    生成リソースが足りない（AI の枠・動画や画像の先・上限・発行先の一時的な失敗）：人を待たずに、回復したら止まった段階から続ける
  waiting_cap （前の版）公開の上限で待つ。今は上限が無いので、すぐ publishing へ進む
  publishing 設定した発行先（publishers.py）に出して、終わるのを待つ
  published  公開した（ユーザーに知らせる）
  stuck      人の判断が要る（止まった・直しても合格点に届かない・発行先の設定が無い など。理由を添えて知らせる）
費用と上限は、そのユーザーのもの（作品の持ち主＝そのユーザー）。上限が尽きれば始めない（動いている回は waiting で待つ）。
流水線：1 人につき PARALLEL_MAX 本まで同時に。新しい物語は、動いている回がどれも動画の段階に入ってから取る
（脚本を書く回と動画を作る回が重なる）。脚本の審査（硬い点検 → 抜けの点検）に SCRIPT_REVIEW_ROUNDS 回続けて通らない話があれば、物語を returned（戻す）にする。
第 1 話の脚本が審査に通ると、回に script_ok の印（制作リストに入った）。
節目（始めた・完成した・公開した・止まった）は webhook.push で外へ知らせる（設定が無ければ送らない）。
"""
import json
import threading
import time
import traceback

from . import auth as AUTH
from . import library as LIB
from . import notify as NT
from . import project as P
from . import publishers as PUB
from . import webhook as WH

TICK_SEC = 30
PRODUCE_TIMEOUT_SEC = 36 * 3600
STALL_SEC = 3 * 3600                                                 # 制作の進み（話の段階・ビートの数）がこれだけ変わらなければ、人に知らせる
FIX_ITEMS_MAX = 5
PARALLEL_MAX = 2                                                     # 1 人が同時に作る物語の数（脚本の段階と動画の段階で 1 本ずつ重ねられる。動画の後端の枠を 1 人で埋め尽くさないため）
MAX_STARTS_PER_DAY = 30                                              # 1 日に取る物語の数の安全の上限（審査で戻るのが続いて AI の費用を使い続けないように）
SCRIPT_REVIEW_ROUNDS = 6                                             # 脚本の審査に続けて通らなかったら戻す回数。アシストが自分で直し続ける上限（judge.NOVEL_MAX_FAILS）と同じ（3 では直している途中の作品を早く戻しすぎた）
WAIT_RETRY_SEC = 600                                                 # 待っている回を見直す間隔
PUBLISH_RETRIES = 6                                                  # 発行先の一時的な失敗を待って出し直す回数（30 分おき）
_base = {"url": None}
_sessions = {}                                               # ユーザー → 工場が使うログインのセッション（その人として API を呼ぶ）
_lock = threading.Lock()


def _srv():
    from . import server as S
    return S


def _client(uid):
    """その人としてサーバー自身の API を呼ぶ（権限・上限・持ち主・組織は画面と同じに決まる）"""
    from . import mcp as MCP
    sid = _sessions.get(uid)
    if not sid or not AUTH.user_of(sid):
        from . import db as DB
        DB.ex("DELETE FROM sessions WHERE user=? AND ua=?", (uid, "factory"))   # 前のプロセスが作った工場用のセッションを残さない（再起動のたびに増えていた）
        sid = _sessions[uid] = AUTH.new_session(uid, ua="factory")
    return MCP.Client(_base["url"], insecure_local=True, headers={"Cookie": f"{AUTH.COOKIE}={sid}", "X-Forwarded-Host": "", "X-Forwarded-Proto": ""})


def _say(uid, kind, title, body="", slug=None):
    NT.push(uid, kind, title, body, slug=slug)


def _event(event, run, story, **extra):
    """節目を進み具合の Webhook へ（外の看板やチャットに流せるように。送れなくても歩みは止めない）"""
    WH.push(event, dict({"run": run.get("id"), "user": run.get("user"), "story": (story or {}).get("id"), "title": (story or {}).get("title"),
                         "slug": run.get("slug"), "score": run.get("score")}, **extra))


def _blocked(uid):
    """生成リソースが足りなくて待つべき理由（無ければ None）：AI の利用枠・動画や画像の先・上限"""
    try:
        from . import assist as A
        u = A.limit_until()
        if u and u > time.time():
            return f"AI の利用枠の上限（{time.strftime('%m-%d %H:%M', time.localtime(u))} に回復）"
    except Exception:
        pass
    try:
        if not _srv().assist_ready():                                  # AI アシスト（API の送り先）が無い：戻るまで待つ（待たずに進めると、取った物語が人の判断待ちになる）
            return "AI アシストが使えません（管理画面の「AI」で送り先を設定すると自動で続けます）"
    except Exception:
        pass
    ok, why = _ready(uid)
    return None if ok else why


def _wait(run, story, why, retry_after=0, retries=None):
    """人を待たずに待つ：回を waiting にし、生成リソースが戻ったら（retry_after 秒たったら）止まった段階から続ける"""
    det = dict(run["detail"])
    if run["state"] != "waiting":                                    # 作品がもうあるのに creating に戻すと、作品を 2 本作ってしまう
        det.update(resume="producing" if (run["state"] == "creating" and run.get("slug")) else run["state"], waits=int(det.get("waits") or 0) + 1)
    det.update(wait_why=why[:300], wait_until=time.time() + retry_after)
    if retries is not None:
        det[retries] = int(det.get(retries) or 0) + 1
    if run.get("slug") and run["state"] in ("producing", "fixing"):
        try:
            _srv().stop_make_rest(run["slug"])                       # 枠の上限などで動けない生成を止めておく（戻ったら止まった話から始め直す）
        except Exception:
            pass
    return LIB.update_run(run["id"], state="waiting", reason=why[:400], detail=det, log=f"待っています：{why}（回復したら自動で続けます）")


def _waiting(run, story, st):
    det = run["detail"]
    if time.time() < float(det.get("wait_until") or 0):
        return
    why = _blocked(run["user"])
    if why:
        if why != det.get("wait_why"):
            LIB.update_run(run["id"], detail=dict(det, wait_why=why), log=f"まだ待っています：{why}")
        return
    resume = det.get("resume") or "producing"
    det = {k: v for k, v in det.items() if k not in ("stopped_seen", "idle_seen", "progress", "wait_until")}
    det.update(restarts=0, resumed_at=time.time())
    run = LIB.update_run(run["id"], state=resume, reason=None, detail=det, log="生成リソースが戻ったので続けます")
    if resume in ("producing", "fixing") and run.get("slug"):
        eps = _pending_eps(P.load(run["slug"]))
        if eps:
            try:
                _client(run["user"]).call("POST", f"/api/project/{run['slug']}/autopilot", {"op": "start", "eps": eps}, timeout=60)
            except Exception as e:
                LIB.update_run(run["id"], log=f"続きを始められませんでした：{str(e).splitlines()[0][:120]}（あとでもう一度）")
    return run


def _return(run, story, reason):
    """脚本の審査に通らない：物語を戻す（制作リストに入れない）。作品の生成は止め、人に知らせる"""
    if run.get("slug"):
        try:
            _srv().stop_make_rest(run["slug"])
        except Exception:
            pass
    LIB.update_run(run["id"], state="stuck", reason=("審査で戻しました：" + reason)[:400], log="審査で戻しました：" + reason)
    LIB.set_status(story["id"], "returned")
    _event("stuck", run, story, reason=("審査で戻しました：" + reason)[:400])
    _say(run["user"], "factory_stuck", f"「{story['title']}」の脚本を戻しました", reason, run.get("slug"))
    return LIB.get_run(run["id"])


def _stuck(run, story, reason, notify=True, auto=True):
    if auto and run["state"] != "waiting":                           # 生成リソースが足りなくて止まったなら、人に渡さずに待つ（戻れば続ける）
        why = _blocked(run["user"])
        if why:
            return _wait(run, story, f"{reason}（{why}）")
    if run.get("slug"):                                              # 工場があきらめたら作品の生成も止める（止めないと次の物語と 2 本同時に作り、お金を使い続ける）
        try:
            _srv().stop_make_rest(run["slug"])
        except Exception:
            pass
    LIB.update_run(run["id"], state="stuck", reason=reason[:400], log="止まりました：" + reason)
    LIB.set_status(story["id"], "stuck")
    _event("stuck", run, story, reason=reason[:400])
    if notify:
        _say(run["user"], "factory_stuck", f"「{story['title']}」は人の判断が要ります", reason[:300], run.get("slug"))


# --- 段階ごと ---------------------------------------------------------------------------

def _latest_fw(studio):
    """工場の作品に使うフレームワーク＝作り始める欄の既定と同じ版（隠していない元からある版のうち一番新しい版。framework.default_for）。無ければ None（フレームワークなしで作る）"""
    from . import framework as FW
    return FW.default_for(studio)


def _create(run, story, st):
    from .mcp import APIError
    studio = "short"                                                  # 工場の作品は Shot（話ごとに短い動画を作る形）
    aspect = run["detail"].get("aspect") or LIB.aspect_of(story)        # 物語で決めた向き（横 16:9 も同じ流れで作る）
    fw = _latest_fw(studio)
    body = {"title": story["title"], "original": {"name": f"{story['title']}.txt", "text": story["text"]}, "start": True,   # 話数は決めない：原作を読み解いて地図で決める
            "settings": {"studio": studio, "target_seconds": st["target_seconds"], "episode_mode": "multi", "genres": story.get("genres") or [], "budget_usd": FACTORY_BUDGET_USD,
                         "usable_retry": FACTORY_USABLE_RETRY,
                         "aspect_ratio": aspect, "adapt_mode": LIB.adapt_of(story)}}   # 改編の幅（核抽出が既定）
    if fw:
        body["settings"]["framework"] = fw["id"]                     # 最新のフレームワークの流れで作る（画面でフレームワークを選んで作るのと同じ受け口）
    try:
        r = _client(run["user"]).call("POST", "/api/v1/projects", body, timeout=120)
    except APIError as e:
        return _stuck(run, story, f"作品を作れませんでした：{e}", auto=False) if not _blocked(run["user"]) else _wait(run, story, f"作品を作れませんでした：{e}", WAIT_RETRY_SEC)
    except (TimeoutError, OSError) as e:                             # 返事が来なかった：作品ができたか分からないので、作り直さずに止める（もう一度送ると 2 本できる）
        return _stuck(run, story, f"作品を作る返事が来ませんでした（{type(e).__name__}）。作品一覧を確かめてから、制作リストで並べ直してください", auto=False)   # 作り直すと 2 本できるので待たない
    slug = r.get("slug")
    if slug:
        try:                                                           # 作る API が予算を受け取らない版でも、工場の作品の予算を入れる
            def _fset(p2):
                p2["settings"]["budget_usd"] = max(float(p2["settings"].get("budget_usd") or 0), FACTORY_BUDGET_USD)
                p2["settings"]["usable_retry"] = FACTORY_USABLE_RETRY                # 使える版でももう 1 本作るか
            P.update_fresh(slug, _fset)
        except Exception:
            pass
        from . import usage as U
        U.move_project(story["id"], slug)                            # 選題の簡易審査・あらすじの費用を、この作品の脚本の費用へ
    if r.get("pipeline_error"):
        LIB.update_run(run["id"], slug=slug)
        if "アシストが必要" in r["pipeline_error"]:                   # AI アシストが一時的に無い：人に渡さず、戻ったら始め直す
            return _wait(LIB.get_run(run["id"]), story, "AI アシストが使えません（戻ったら自動で始めます）", retry_after=300)
        return _stuck(dict(run, slug=slug), story, f"全自動を始められませんでした：{r['pipeline_error']}")
    LIB.set_status(story["id"], "running", slug=slug)
    run = LIB.update_run(run["id"], slug=slug, state="producing", log=f"作品 {slug} を作り、全自動を始めました（{('流れは ' + fw['title']) if fw else 'フレームワークなし'}）")
    _event("started", run, story)


def _all_done(pj):
    sv = _srv()._short_view(pj) or {}
    eps = sv.get("eps") or []
    phases = [e.get("phase") for e in eps]
    if any(p == "stopped" for p in phases):
        return "stopped", (pj.get("autopilot") or {}).get("reason") or sv.get("note") or "制作が止まりました"
    busy = bool(sv.get("busy")) or bool((pj.get("short_fix") or {}).get("active"))
    if eps and all(p in ("done", "finished") for p in phases) and not busy:
        return "done", ""
    return "running", ""


def _producing(run, story, st):
    pj = P.load(run["slug"])
    state, why = _all_done(pj)
    if state == "stopped":
        return _restart_or_stuck(run, story, pj, why)
    r = _script_review(run, story, pj)
    if r is not None:
        return r
    if _story_gate(run, story, st, pj):                               # 脚本ができた話から、物語の点を先に見る（届かなければ動画にお金を使う前に止める）
        return LIB.get_run(run["id"])
    run = LIB.get_run(run["id"])
    if not run["detail"].get("video") and any(e.get("phase") in ("video", "fixing", "done", "finished") for e in (_srv()._short_view(pj) or {}).get("eps") or []):
        LIB.update_run(run["id"], detail=dict(run["detail"], video=True))   # 動画を作り始めた（1 日に始める数の上限に数える）
        run = LIB.get_run(run["id"])
    _publish_ready_eps(run, story, st)                                 # できて合格した話は、作品の完成を待たずに発行先へ
    run = LIB.get_run(run["id"])
    if _trial_reached(run, st, pj):                                   # 試しの数話ができた：生成を止めて人の判断を待つ
        return _hold_trial(run, story, pj)
    if state == "done":
        return LIB.update_run(run["id"], state="scoring", log="全部の話の動画ができました。点を付けます")
    if _continue_if_idle(run, pj):
        return LIB.get_run(run["id"])
    run = LIB.get_run(run["id"])
    if run["detail"].get("idle_seen") and ((pj.get("autopilot") or {}).get("active")):   # 動き出したら「空いている」の印を消す
        LIB.update_run(run["id"], detail=dict(run["detail"], idle_seen=None))
    started = max(time.mktime(time.strptime(run["started_at"][:19], "%Y-%m-%dT%H:%M:%S")), float(run["detail"].get("resumed_at") or 0))   # 待ったあとは、続けた時から数える
    if time.time() - started > PRODUCE_TIMEOUT_SEC:
        return _stuck(run, story, "36 時間たっても制作が終わりません")
    sig = _progress_sig(pj)                                          # 止まってはいないが進まない（順番待ちが詰まった・確認が戻らない等）を 36 時間待たずに見つける
    prog = run["detail"].get("progress") or {}
    if prog.get("sig") != sig:
        LIB.update_run(run["id"], detail=dict(run["detail"], progress={"sig": sig, "at": time.time()}))
    elif time.time() - prog.get("at", time.time()) > STALL_SEC:
        return _stuck(run, story, f"{STALL_SEC // 3600} 時間、制作が進んでいません（{_progress_text(pj)}）")


def _script_review(run, story, pj):
    """脚本の審査：どれかの話が SCRIPT_REVIEW_ROUNDS 回続けて通らなければ物語を戻す。第 1 話が通ったら制作リストに入れる（回に script_ok）。戻したら回を返す"""
    from . import judge as JG
    slug = run["slug"]
    for e in (_srv()._short_view(pj) or {}).get("eps") or []:
        if e.get("phase") in ("done", "finished"):
            continue
        k = JG.fail_streak(slug, "novel_check", e["id"], window=7 * 86400)
        if k >= SCRIPT_REVIEW_ROUNDS:
            last = next((x for x in reversed(JG.runs(slug)) if x.get("kind") == "novel_check" and x.get("ep") == e["id"]), {})
            gaps = "／".join(str(g) for g in (last.get("gaps") or [])[:3])
            cycles = int((run["detail"].get("script_fix") or {}).get(e["id"]) or 0)
            if cycles < SCRIPT_FIX_CYCLES:                                  # 人に渡す前に、審査の抜けを全部アシストに渡して直させる
                return _schedule_script_fix(run, story, e, k, last, cycles)
            return _return(run, story, f"第 {e.get('n')} 話の脚本が審査に {k} 回続けて通りませんでした（自動の直し {cycles} 回でも通らない。{gaps}）")
    if not run["detail"].get("script_ok"):
        first = (pj.get("episodes") or [{}])[0].get("id")
        if first and not JG.compose_need(pj, first):
            LIB.update_run(run["id"], detail=dict(run["detail"], script_ok=P.now_iso()),
                           log="第 1 話の脚本が審査（プログラムの硬い点検・AI の抜けの点検）に通りました。制作リストに入れ、制作に進みます")
    return None


SCRIPT_FIX_CYCLES = 2                                               # 評審に続けて通らない話を、自動で直させる回数（それでも通らなければ人に渡す）
SCRIPT_FIX_COOLDOWN = 3660                                          # 評審は続けて落ちると 1 時間かけ直せない（cli novel-check）：その後に頼む


def _schedule_script_fix(run, story, ep, k, last, cycles):
    """評審に続けて通らない話：作品の生成を止めて待ち、かけ直せるようになったらアシストに抜けを全部渡して直させる（_script_fixing）"""
    wait = max(0.0, float(last.get("at") or time.time()) + SCRIPT_FIX_COOLDOWN - time.time())
    gaps = [str(g) for g in (last.get("gaps") or [])]
    run = LIB.update_run(run["id"], detail=dict(run["detail"], script_fix_ep=ep["id"], script_fix_n=ep.get("n"), script_fix_gaps=gaps[:8], script_fix_sent=None))
    run = _wait(run, story, f"第 {ep.get('n')} 話の脚本が評審に {k} 回続けて通らないので、評審の抜けをアシストに渡して直させます（自動の直し {cycles + 1} 回目）", retry_after=wait)
    det = dict(run["detail"], resume="script_fix")                    # 待ち終わったら脚本の直しへ
    return LIB.update_run(run["id"], detail=det)


def _script_fixing(run, story, st):
    """脚本の自動の直し：アシストに頼み、終わったら（アシストが止まったら）止めた話から制作を続ける"""
    from . import assist as A
    det = run["detail"]
    slug, ep_id = run["slug"], det.get("script_fix_ep")
    if not slug or not ep_id:
        return LIB.update_run(run["id"], state="producing", log="脚本の直しの記録が無いので、そのまま続けます")
    if not det.get("script_fix_sent"):
        if A.running(slug):                                             # アシストが別の仕事中：空くのを待つ
            return
        gaps = det.get("script_fix_gaps") or []
        text = (f"[Motto Studio Shot] 第 {det.get('script_fix_n')} 話（{ep_id}）の脚本を直してください（質問せずに進める）。評審に続けて通らなかった。評審が挙げた抜け："
                + "".join(f"\n{i}. {g}" for i, g in enumerate(gaps, 1))
                + f"\n先に python -m motto_studio novel-check {slug} --ep {ep_id} で今の抜けを全部読み、上と合わせて直す。抜けた事実は画とセリフで見せ、ナレーションや心の声に頼らない。"
                  "前の話で見せたことは 1〜2 行で思い出させてよいが、同じ説明を何度も繰り返さない。ほかの話の筋とセリフは変えない。通るまで直す。返事は最後に「済み」の 1 行だけ。")
        try:
            _client(run["user"]).call("POST", f"/api/project/{slug}/assist/send", {"text": text}, timeout=60)
        except Exception as e:
            return LIB.update_run(run["id"], log=f"脚本の直しを頼めませんでした：{str(e).splitlines()[0][:120]}（あとでもう一度）")
        return LIB.update_run(run["id"], detail=dict(det, script_fix_sent=time.time()), log=f"第 {det.get('script_fix_n')} 話の脚本の直しをアシストに頼みました（抜け {len(gaps)} 件）")
    if A.running(slug) or time.time() - float(det["script_fix_sent"]) < 60:  # 直している最中
        return
    fixes = dict(det.get("script_fix") or {})
    fixes[ep_id] = int(fixes.get(ep_id) or 0) + 1
    nd = {k: v for k, v in det.items() if not k.startswith("script_fix_")}
    nd.update(script_fix=fixes, restarts=0)
    nd.pop("stopped_seen", None)
    return LIB.update_run(run["id"], state="producing", reason=None, detail=nd, log=f"第 {det.get('script_fix_n')} 話の脚本を直し終えたので、その話から制作を続けます")


def _progress_sig(pj):
    sv = _srv()._short_view(pj) or {}
    return json.dumps([(e.get("id"), e.get("phase"), e.get("count")) for e in sv.get("eps") or []], sort_keys=True, ensure_ascii=False)


def _progress_text(pj):
    sv = _srv()._short_view(pj) or {}
    return "、".join(f"第 {e.get('n')} 話 {e.get('phase')}" for e in sv.get("eps") or [])


def _pending_eps(pj):
    """まだ終わっていない話の id（話の順）"""
    return [e["id"] for e in (_srv()._short_view(pj) or {}).get("eps") or [] if e.get("phase") not in ("done", "finished")]


CONTINUES_MAX = 20                                                  # 一括生成が空いているのに話が残っているとき、続きを頼む回数の上限（1 作品）


def _continue_if_idle(run, pj):
    """一括生成が動いていないのに、まだ終わっていない話がある（頼んだ話だけ終えて止まった等）→ 残りの話を頼む。頼んだら True"""
    ap = pj.get("autopilot") or {}
    sv = _srv()._short_view(pj) or {}
    if ap.get("active") or sv.get("busy") or (pj.get("unattended") or {}).get("active") or (pj.get("short_fix") or {}).get("active"):
        return False
    eps = _pending_eps(pj)
    n = int(run["detail"].get("continues") or 0)
    if not eps or n >= CONTINUES_MAX:
        return False
    seen = run["detail"].get("idle_seen")
    if not seen:                                                     # 次の歩まで 1 回待つ（話の切り替わりの一瞬を「空いている」と見ない）
        LIB.update_run(run["id"], detail=dict(run["detail"], idle_seen=time.time()))
        return False
    if time.time() - seen < 45:
        return False
    try:
        _client(run["user"]).call("POST", f"/api/project/{run['slug']}/autopilot", {"op": "start", "eps": eps}, timeout=60)
    except Exception as e:
        LIB.update_run(run["id"], detail=dict(run["detail"], continues=n + 1, idle_seen=None), log=f"続きを始められませんでした：{str(e).splitlines()[0][:120]}")
        return False
    LIB.update_run(run["id"], detail=dict(run["detail"], continues=n + 1, idle_seen=None), log=f"残りの話（{len(eps)} 話）の制作を続けます")
    return True


FACTORY_USABLE_RETRY = 0                                             # 工場の作品：「使える」の版でも、より良い版を探してもう 1 本作る回数。0＝使える版で確定（使える版のあとにもう 1 本作っても、良いに上がるのはごく一部だった）
FACTORY_BUDGET_USD = 200.0                                          # 工場が作る作品の予算（定価で数える。低すぎると長い作品が途中で止まる）
RESTARTS_MAX = 4                                                    # 止まった所から自動で始め直す回数（人が押さなくても続くように 1 → 4）
RESTART_WAITS = (0, 300, 900, 1800)                                 # 始め直す前に待つ秒（すぐ・5 分・15 分・30 分）。受付の一時的な不調・設定の直しを待つ


def _restart_or_stuck(run, story, pj, why):
    """一括生成が止まったら（脚本の確かめに通らなかった・受付が一時的に断った・動画の失敗が続いた等）、止まった話から自動で始め直す。
    間を空けて RESTARTS_MAX 回まで（人が「続ける」を押す代わり）。それでも止まれば人の判断待ちにして、次の物語へ進む"""
    blocked = _blocked(run["user"])
    if blocked:                                                      # 枠の上限などで止まった：始め直しの回数を使わずに待つ
        return _wait(run, story, f"{why}（{blocked}）")
    restarts = int(run["detail"].get("restarts") or 0)
    eps = _pending_eps(pj)                                           # 止まった話と、その後ろのまだ終わっていない話（止まった話だけ頼むと、後ろの話が始まらないまま待ち続けた）
    if restarts >= RESTARTS_MAX or not eps:
        return _stuck(run, story, why)
    wait = RESTART_WAITS[min(restarts, len(RESTART_WAITS) - 1)]
    since = run["detail"].get("stopped_seen")
    if since is None:
        since = time.time()
        LIB.update_run(run["id"], detail=dict(run["detail"], stopped_seen=since),
                       log=f"制作が止まりました（{why}）。" + (f"{wait // 60} 分待ってから" if wait else "") + f"止まった話から始め直します（{restarts + 1} 回目）")
        run = LIB.get_run(run["id"])
    if time.time() - since < wait:
        return run
    try:
        _client(run["user"]).call("POST", f"/api/project/{run['slug']}/autopilot", {"op": "start", "eps": eps}, timeout=60)
    except Exception as e:                                           # 始め直せない止まり方（一括生成が自分で決まった回数を試し終えた確かめなど）は、止まった理由のまま人に渡す
        LIB.update_run(run["id"], log=f"始め直せませんでした：{str(e).splitlines()[0][:120]}")
        return _stuck(LIB.get_run(run["id"]), story, why)
    det = dict(run["detail"], restarts=restarts + 1)
    det.pop("stopped_seen", None)
    return LIB.update_run(run["id"], detail=det)


SCRIPTED = ("assets", "prompts", "video", "fixing", "done", "finished")


def _story_gate(run, story, st, pj):
    """物語の点を先に付ける（同じ版は 1 回）。動画と視聴が満点でも合格点に届かない物語なら、制作を止めて（画面の「止める」と同じ）人の判断待ちにし、次の物語へ進む。止めたら True。
    原作から作る作品は原作の全文で 1 回（作品を作ってすぐ）、自分で書く作品は脚本を書き終えた話ごと"""
    from . import scoring as SC
    sv = _srv()._short_view(pj) or {}
    cache = run["detail"].get("cache") or {}
    scored = cache.get("story") or {}
    orig = P.is_original(pj)
    todo = []
    if orig:
        ready = P.original_plan_file(pj["slug"]).exists() if P.is_adapted(pj) else True   # 核抽出：改編の大綱が点検を経て地図ができてから、大綱で付ける
        if ready and (pj.get("episodes") or []) and SC.WORK_KEY not in scored and (P.PROJECTS_DIR / pj["slug"] / P.ORIGINAL_FILE).exists():
            todo.append((SC.WORK_KEY, pj["episodes"][0], "改編の構成案" if P.is_adapted(pj) else "原作"))
    else:
        for e in sv.get("eps") or []:
            ep = next((x for x in pj.get("episodes") or [] if x["id"] == e.get("id")), None)
            if ep is not None and e.get("phase") in SCRIPTED:
                todo.append((ep["id"], ep, f"第 {e.get('n')} 話"))
    for key, ep, name in todo:
        before = (scored.get(key) or {}).get("sig")
        sp = SC.story_part(pj, ep, run["slug"], scored)
        if (scored.get(key) or {}).get("sig") == before:
            continue
        ceiling = SC.story_ceiling(sp["points"])
        LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], cache=dict(cache, story=scored)),
                       log=f"{name}の物語の点 {sp['points']} / 40（{'・'.join(f'{k} {v}' for k, v in sp['detail'].items())}）")
        run = LIB.get_run(run["id"])
        if ceiling < st["min_score"]:
            _return(run, story, f"{name}の物語の点が {sp['points']} / 40 で、動画と視聴が満点でも {ceiling:.0f} 点にしかならず、合格点 {st['min_score']} に届きません。"
                   f"動画を作る前に止めました（{sp['reasons'] and next(iter(sp['reasons'].values()), '') or ''}）")
            return True
    return False


def _scoring(run, story, st):
    from . import measure as ME
    from . import scoring as SC
    slug = run["slug"]
    m = ME.ensure(slug)                                              # 客観の物差し（測るサービスがあるときだけ）。採用中でまだ測っていない版を測る
    if m.get("errors") and not run["detail"].get("measure_error"):
        LIB.update_run(run["id"], detail=dict(run["detail"], measure_error=m["errors"][0]), log=f"測れなかったビートがあります（{m['errors'][0]}）。測れた分だけで点を付けます")
        run = LIB.get_run(run["id"])
    if m.get("left") and not m.get("errors"):
        LIB.update_run(run["id"], log=f"口の合い方・声・セリフの長さを測っています（残り {m['left']} ビート）")
        return
    pj = P.load(slug)
    cache = run["detail"].get("cache") or {}
    sc = SC.work_score(pj, slug=slug, cache=cache)
    detail = dict(run["detail"], score=sc, scored_at=P.now_iso(), cache=cache)
    total = sc["total"]
    LIB.set_status(story["id"], "running", score=total)
    line = " / ".join(f"第 {e['n']} 話 {e['total']} 点（物語 {e['story']['points']}・動画 {e['video']['points']}・視聴 {e['watch']['points']}）" for e in sc["episodes"])
    vo = [f"第 {e['n']} 話 ビート {', '.join(str(v['n']) for v in e['video'].get('voice_off') or [])}" for e in sc["episodes"] if e["video"].get("voice_off")]
    if vo and not run["detail"].get("voice_noted"):                  # 声が前後と違うビート：作り直しでなく、後で声をそろえる（今は知らせるだけ）
        LIB.update_run(run["id"], detail=dict(run["detail"], voice_noted=True), log=f"声が前後と違うビート：{'／'.join(vo)}（作り直しでは直りにくいので、後で声をそろえます）")
        run = LIB.get_run(run["id"])
        detail = dict(detail, voice_noted=True)
    from . import shot as SH                                         # 各話の最新の回に点を書き、合格した話はその回に「合格版」の印
    SH.mark_scores(slug, {e["episode"]: e["total"] for e in sc["episodes"]}, st["min_score"])
    if total >= st["min_score"]:
        LIB.update_run(run["id"], score=total, detail=detail, state="publishing" if st["publish"] else "waiting_publish_off", log=f"{total} 点で合格（{line}）")
        _event("completed", LIB.get_run(run["id"]), story, passed=True)
        if not st["publish"]:
            LIB.update_run(run["id"], state="stuck", reason="合格しました（公開しない設定です）")
            LIB.set_status(story["id"], "stuck", score=total)
            _say(run["user"], "factory_ready", f"「{story['title']}」が {total} 点で合格しました",
                 "公開しない設定なので、作品の画面から公開してください。", slug)
        return
    failing = [e for e in sc["episodes"] if e["total"] < st["min_score"]]   # 合格点に届かない話は全部直す。合格した話は触らない
    fsum = round(sum(e["total"] for e in failing) + st["min_score"] * (len(sc["episodes"]) - len(failing)), 1)
    hist = list(detail.get("round_scores") or [])                     # 直しの回ごとの点（各話の点の合計。合格した話は合格点で数える＝合格したら下がらない）
    hist.append(fsum)
    detail["round_scores"] = hist
    grace_ok = total >= st["min_score"] - SCORE_GRACE                   # どの話も合格点まであと SCORE_GRACE 点以内

    def _grace(why):
        LIB.update_run(run["id"], score=total, detail=detail, state="publishing" if st["publish"] else "waiting_publish_off",
                       log=f"{why}。どの話も合格点 {st['min_score']} まであと {SCORE_GRACE} 点以内なので上げます（{line}）")
        _event("completed", LIB.get_run(run["id"]), story, passed=False, grace=True)
        if not st["publish"]:
            LIB.update_run(run["id"], state="stuck", reason="合格点の近くで確定しました（公開しない設定です）")
        return LIB.get_run(run["id"])
    if run["rounds"] >= st["max_rounds"]:
        if grace_ok:
            return _grace(f"{run['rounds']} 回直して {total} 点")
        LIB.update_run(run["id"], score=total, detail=detail, log=f"{total} 点（{line}）")
        return _stuck(dict(run, slug=slug), story, f"{run['rounds']} 回直しても、合格点 {st['min_score']} に届かない話があります（{line}）")
    if run["rounds"] >= 1 and len(hist) >= 2 and fsum <= hist[-2]:     # 前の回の直しで、どの話も点が上がらなかった：続けても上がりにくいので止める（点が 73→72→72 と空回りしたことがある）
        if grace_ok:
            return _grace(f"直しても点が上がらず {total} 点")
        LIB.update_run(run["id"], score=total, detail=detail, log=f"{total} 点（{line}）")
        return _stuck(dict(run, slug=slug), story, f"{run['rounds']} 回目の直しで、合格していない話の点が上がりませんでした。直しを続けても上がりにくいので止めます（合格点 {st['min_score']}。{line}）")
    attempts = detail.get("fix_attempts") or {}
    plan, stuck_eps = [], []
    for e in failing:
        items = SC.fix_items(e["video"]["weak"], attempts, limit=FIX_ITEMS_MAX)
        if items:
            plan.append((e, items))
            for it in items:
                attempts[str(it["n"])] = attempts.get(str(it["n"]), 0) + 1
        else:
            stuck_eps.append(e)
    if not plan:
        if grace_ok:
            return _grace(f"直す所が残っておらず {total} 点")
        LIB.update_run(run["id"], score=total, detail=detail, log=f"{total} 点（{line}）")
        e = stuck_eps[0]
        why = ("動画の直す所が残っていません（直す候補のビートは、どれも 2 回直しました）" if e["video"]["weak"]
               else f"動画には直す所がありません。物語 {e['story']['points']} / 40・視聴 {e['watch']['points']} / 20 が低いので、脚本から見直してください")
        return _stuck(dict(run, slug=slug), story, f"第 {e['n']} 話が {e['total']} 点で合格点 {st['min_score']} に届きません。{why}")
    detail["fix_attempts"] = attempts
    S = _srv()
    user = AUTH.get_user(run["user"])
    AUTH.set_current(user)
    try:
        for i, (e, items) in enumerate(plan):                         # 直しは 1 回に 1 つの話：最初の話を始め、残りは順番待ち（前の直しが終わると続けて始まる）
            if i == 0 and not S._short_fix_busy(P.load(slug)):
                S._short_fix_begin(slug, items, run["user"])
            else:
                S._short_fix_queue(slug, items, run["user"])
    except ValueError as e:
        return _stuck(dict(run, slug=slug), story, f"直しを始められませんでした：{e}")
    what = "・".join(f"第 {e['n']} 話のビート {', '.join(str(i['n']) for i in items)}" for e, items in plan)
    left = f"（第 {'・'.join(str(e['n']) for e in stuck_eps)} 話は直す所が残っていません）" if stuck_eps else ""
    LIB.update_run(run["id"], score=total, detail=detail, rounds=run["rounds"] + 1, state="fixing",
                   log=f"{total} 点（{line}）。{what} を直します（{run['rounds'] + 1} 回目）{left}")


def _fixing(run, story, st):
    pj = P.load(run["slug"])
    if (pj.get("short_fix") or {}).get("active") or (pj.get("short_fix_queue") or []):
        return
    state, why = _all_done(pj)
    if state == "stopped":
        return _restart_or_stuck(run, story, pj, why)
    if state == "done":
        LIB.update_run(run["id"], state="scoring", log="直し終わりました。点を付け直します")


def _target(st):
    """工場の設定の発行先（無ければ既定の local）"""
    return st.get("publisher") or PUB.DEFAULT


def _published(run, story, how=""):
    run = LIB.update_run(run["id"], state="published", published_at=P.now_iso(), log=f"{PUB.label(_target(LIB.settings(run['user'])))} に出し終えました{how}")
    LIB.set_status(story["id"], "published")
    _event("published", run, story)
    return _say(run["user"], "factory_published", f"「{story['title']}」を公開しました（{run.get('score')} 点）", "", run.get("slug"))


def _publishing(run, story, st):
    slug = run["slug"]
    tid = _target(st)
    name = PUB.label(tid)
    pub = PUB.status(slug)
    if run["detail"].get("publish_started"):
        if pub.get("status") == "running":
            return
        if pub.get("status") == "failed":
            return _publish_failed(run, story, f"{name} に出せませんでした：{pub.get('error') or ''}")
        left = PUB.publishable(P.load(slug), tid)                     # 出し終えたかは作品の記録（publish.eps）で決める（進み具合はメモリだけなので、再起動のあとは無い）
        if left:
            if not pub:                                              # このプロセスは出していない（再起動で途切れた）→ 続きから出し直す
                LIB.update_run(run["id"], detail=dict(run["detail"], publish_started=None), log=f"{name} への発行が途切れたので、続き（{len(left)} 話）から出し直します")
                return
            return _publish_failed(run, story, f"{name} に出せませんでした：まだ出していない話が {len(left)} 話あります")
        return _published(run, story)
    if pub.get("status") == "running":                                # 話ごとの発行がまだ続いている：終わるのを待つ
        return
    if PUB.get(tid) is None:
        return _stuck(run, story, auto=False, reason=f"発行先「{tid}」が見つかりません（工場の設定で発行先を選び直してください）")
    if not PUB.configured(tid, P.load(slug)):                         # 発行先の設定（住所や鍵）が無い：人に直してもらう
        return _stuck(run, story, auto=False, reason=f"発行先「{name}」の設定がそろっていないので公開できません")
    waiting = _ensure_rounds(run, story)                              # 話ごとに 1 本へ書き出して「回」に記録（発行先にはこの回を渡す）
    if waiting is None:
        return LIB.get_run(run["id"])
    if waiting:
        if not run["detail"].get("joining"):
            LIB.update_run(run["id"], detail=dict(run["detail"], joining=P.now_iso()), log=f"話を 1 本の動画に書き出しています（第 {'・'.join(map(str, waiting))} 話）")
        return
    pj_now = P.load(slug)
    if PUB.sent(pj_now) and not PUB.publishable(pj_now, tid):        # どの話も、できたときに話ごとに出し終えている
        return _published(run, story, "（話ごとに出し済み）")
    try:
        PUB.start(slug, tid, AUTH.get_user(run["user"]))
    except PUB.PublishError as e:
        return _publish_failed(run, story, f"{name} に出せませんでした：{e}")
    LIB.update_run(run["id"], state="publishing", detail=dict(run["detail"], publish_started=P.now_iso()), log=f"{name} に出しています")


def _publish_failed(run, story, why):
    """発行の失敗：一時的なことが多いので、30 分おきに PUBLISH_RETRIES 回まで出し直す。それでもだめなら人に渡す"""
    if int(run["detail"].get("publish_retries") or 0) < PUBLISH_RETRIES:
        det = dict(run["detail"], publish_started=None)
        run = LIB.update_run(run["id"], detail=det)
        return _wait(run, story, why, retry_after=1800, retries="publish_retries")
    return _stuck(run, story, why, auto=False)


def _ensure_rounds(run, story, eps=None):
    """公開の前に、どの話も 1 本の動画に書き出して「回」として記録する。返り値：書き出し待ちの話の番号の一覧（空なら済み）。書き出しに失敗したら止めて None。
    eps＝話の id の集まり（その話だけ。話ごとに上げるとき）"""
    from . import shot as SH
    S = _srv()
    slug = run["slug"]
    pj = P.load(slug)
    waiting = []
    for ep in pj.get("episodes") or []:
        if eps is not None and ep["id"] not in eps:
            continue
        files, _m, _b = S._join_inputs(pj, ep)
        if not files:
            continue
        out = S._join_target(pj, ep, files)
        if not out.exists():
            st = S._join_state.get((slug, str(out))) or {}
            if st.get("status") == "error":
                _stuck(run, story, f"第 {ep.get('n')} 話を 1 本の動画に書き出せませんでした：{st.get('error') or ''}")
                return None
            S._short_autojoin(slug, ep["id"])
            waiting.append(ep.get("n"))
            continue
        SH.sync_round(pj, out, files, "" if SH.rounds(pj, ep["id"]) else "最初の版", ep=ep["id"])
        pj = P.load(slug)
    return waiting


SCORE_GRACE = 5                                                      # 直しを使い切っても合格点に届かない話：あと何点以内なら上げるか（直しで上がらない差のために止め続けない）
EARLY_FIX_ROUNDS = 2                                                 # 話ごとの早めの直しの最低の回数（工場の設定「最多修改 N 次」が多ければそちら）


def _early_limit(st, r):
    """話ごとの早めの直しを何回までするか：工場の設定の直しの回数＋人が「もう一度直す」を押した分"""
    return max(EARLY_FIX_ROUNDS, int(st.get("max_rounds") or 0)) + int((r or {}).get("extra") or 0)


def _fix_ep_early(run, story, slug, ep, epno, rec, r, st):
    """合格点に届かなかった話を、作品の完成を待たずに直す（点を下げたビートを、点検の理由と決まった直しを添えて作り直す。全体の直しと同じ関数・同じ回数の上限）。
    作っている最中なら直しの順番待ちに入れる（話の切れ目で始まり、全自動はそれが終わるまで待つ）。直し終われば点を付け直し、合格なら上げる"""
    from . import scoring as SC
    if r.get("fixing") or r.get("fix_round", 0) >= _early_limit(st, r) or r.get("nofix"):
        return
    pj = P.load(slug)
    try:
        e = SC.episode_score(pj, ep["id"], slug=slug, cache=LIB.get_run(run["id"])["detail"].get("cache") or {})
    except Exception:
        return
    det = LIB.get_run(run["id"])["detail"]
    attempts = det.get("fix_attempts") or {}
    items = SC.fix_items(e["video"].get("weak") or [], attempts, limit=FIX_ITEMS_MAX)
    if not items:
        r["nofix"] = True
        LIB.update_run(run["id"], detail=dict(det, ep_pub=rec), log=f"第 {epno} 話は動画に直す所が残っていません（物語・視聴の点が低い）。全部の話ができてから見直します")
        return
    for it in items:
        attempts[str(it["n"])] = attempts.get(str(it["n"]), 0) + 1
    S = _srv()
    try:
        if S._short_fix_busy(pj) or (pj.get("autopilot") or {}).get("active"):
            S._short_fix_queue(slug, items, run["user"])
        else:
            S._short_fix_begin(slug, items, run["user"])
    except ValueError as ex:
        LIB.update_run(run["id"], log=f"第 {epno} 話の直しを始められませんでした：{str(ex)[:120]}")
        r["nofix"] = True
        LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], ep_pub=rec))
        return
    r.update(fixing=True, fix_round=r.get("fix_round", 0) + 1)
    LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], ep_pub=rec, fix_attempts=attempts),
                   log=f"第 {epno} 話（{r.get('total')} 点）を早めに直します（{r['fix_round']} 回目）：ビート {', '.join(str(i['n']) for i in items)}")


def _publish_ready_eps(run, story, st):
    """作品の完成を待たずに、動画ができて合格点に届いた話から順に発行先へ出す（見る人を早く待たせないため）。
    話の順に見て、まだできていない話・合格していない話で止める（飛ばして後ろの話を先に上げない）。合格しなかった話は、全部の話ができたあとの点付けと直しに任せる。
    点は話ごとに付けて記録する（ep_pub）。合格しなかった話はすぐ直し（_fix_ep_early）、直し終えたら付け直す。失敗しても制作は止めない"""
    if not st.get("publish"):
        return
    from . import scoring as SC
    from . import measure as ME
    from . import shot as SH
    slug = run["slug"]
    tid = _target(st)
    try:
        pj = P.load(slug)
        pub = PUB.status(slug)
        if not PUB.configured(tid, pj) or pub.get("status") == "running":
            return
        if pub.get("status") == "failed" and time.time() - float(pub.get("at") or 0) < 1800:   # 出せなかった：30 分あけて出し直す（毎歩出し直さない）
            return
        sent = PUB.sent(pj)
        phases = {e.get("id"): e.get("phase") for e in (_srv()._short_view(pj) or {}).get("eps") or []}
        rec = dict(run["detail"].get("ep_pub") or {})
        ready = []
        blocked = None                                                     # 出すのを止めている前の話の番号（後ろの話も点付け・直しは進めるが、出すのは話の順に）
        sf = pj.get("short_fix") or {}
        fixing_now = bool(sf.get("active")) or bool(pj.get("short_fix_queue") or [])   # 直しは 1 話ずつ（同時に 2 つ始めない）
        for idx, ep in enumerate(pj.get("episodes") or [], 1):
            epno = int(ep.get("n") or idx)
            if str(epno) in sent:
                continue
            if phases.get(ep["id"]) not in ("done", "finished"):
                break
            r = rec.get(ep["id"])
            if r and r.get("fixing"):                                          # 早めの直しの途中：その話の直しが終わったら点を付け直す
                busy = (sf.get("active") and sf.get("ep") in (None, ep["id"])) or any(q.get("ep") in (None, ep["id"]) for q in pj.get("short_fix_queue") or [])   # どの話の直しか分からなければ、まだ直しているとみなす
                if busy:
                    blocked = blocked or epno
                    continue
                rec[ep["id"]] = r = {k: v for k, v in r.items() if k in ("fix_round", "extra")}
            if r is None or "total" not in r:
                m = ME.ensure(slug, ep["id"])                                  # 口の合い方などを測ってから点を付ける（全体の点付けと同じ）
                if m.get("left") and not m.get("errors"):
                    blocked = blocked or epno
                    continue
                cache = run["detail"].get("cache") or {}
                e = SC.episode_score(pj, ep["id"], slug=slug, cache=cache)
                r = rec[ep["id"]] = dict({k: v for k, v in (r or {}).items() if k in ("fix_round", "extra")}, total=e["total"], at=P.now_iso())
                r.setdefault("fix_round", 0)
                SH.mark_scores(slug, {ep["id"]: e["total"]}, st["min_score"])
                pts = f"物語 {e['story']['points']}・動画 {e['video']['points']}・視聴 {e['watch']['points']}"
                msg = (f"第 {epno} 話ができました：{e['total']} 点（{pts}）。合格なので公開します" if e["total"] >= st["min_score"] and not blocked
                       else f"第 {epno} 話ができました：{e['total']} 点（{pts}）。合格です。第 {blocked} 話が出てから話の順に公開します" if e["total"] >= st["min_score"]
                       else f"第 {epno} 話ができました：{e['total']} 点（{pts}）。合格点 {st['min_score']} に届かないので、すぐ直します" if r.get("fix_round", 0) < _early_limit(st, r) and not r.get("nofix")
                       else f"第 {epno} 話ができました：{e['total']} 点（{pts}）。早めの直し {_early_limit(st, r)} 回を使っても合格点 {st['min_score']} に届かないので、まだ公開しません（全部の話ができてからの直しに任せます）")
                LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], ep_pub=rec, cache=cache), log=msg)
                pj = P.load(slug)
            if r["total"] < st["min_score"]:
                done_fixing = not r.get("fixing") and (r.get("fix_round", 0) >= _early_limit(st, r) or r.get("nofix"))
                if done_fixing and r["total"] >= st["min_score"] - SCORE_GRACE:   # 直しを使い切って合格点まであと SCORE_GRACE 点以内：上げる
                    if not r.get("grace_noted"):
                        r["grace_noted"] = True
                        LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], ep_pub=rec),
                                       log=f"第 {epno} 話は直しても {r['total']} 点ですが、合格点 {st['min_score']} まであと {SCORE_GRACE} 点以内なので上げます")
                    if not blocked:
                        ready.append((ep["id"], epno))
                    continue
                if not fixing_now and not r.get("fixing"):
                    _fix_ep_early(run, story, slug, ep, epno, rec, r, st)      # 合格しない話は、全部できるのを待たずにすぐ直す。直しは 1 話ずつ
                    fixing_now = bool(r.get("fixing"))
                blocked = blocked or epno
                continue
            if not blocked:
                ready.append((ep["id"], epno))
        if not ready:
            return
        waiting = _ensure_rounds(LIB.get_run(run["id"]), story, eps={i for i, _ in ready})
        if waiting is None or waiting:
            return
        PUB.start(slug, tid, AUTH.get_user(run["user"]), only={n for _, n in ready})
        LIB.update_run(run["id"], log=f"第 {'・'.join(str(n) for _, n in ready)} 話を {PUB.label(tid)} に出しています")
    except PUB.PublishError as e:
        if "新しく出す話がありません" not in str(e):
            LIB.update_run(run["id"], log=f"話ごとの発行ができませんでした（全部の話ができたあとにまとめて出します）：{str(e)[:160]}")
    except Exception as e:
        print(f"[工場] {slug}: 話ごとの公開で例外 {type(e).__name__}: {e}", flush=True)


def _stop_generation(slug, keep_eps=None):
    """生成を止める：一括生成を止め、まだ終わっていない動画の依頼も後端に取り消させる（止めたあとにお金を使わないため）。取り消した本数を返す。
    keep_eps（話の id）のビートは取り消さない（試しで止めても、できた話の直しは続ける）"""
    if not slug:
        return 0
    try:
        sf = P.load(slug).get("short_fix") or {}
        if not (keep_eps and sf.get("active") and sf.get("ep") in keep_eps):   # できた話の直しの最中なら一括生成は止めない（直しも一括生成で作る）
            _srv().stop_make_rest(slug)
    except Exception:
        pass
    cancelled = 0
    try:
        from . import generation as F
        pj = P.load(slug)
        for c in pj.get("cuts") or []:
            if keep_eps and c.get("episode") in keep_eps:
                continue
            for e in (c.get("video") or {}).get("pending") or []:
                rid = str(e.get("request_id") or "")
                if rid and F.cancel(rid):
                    cancelled += 1
    except Exception:
        pass
    return cancelled


def pause_run(run_id, by=None):
    """制作を止める：一括生成を止め、動画の依頼も取り消す。作品と作った物は残す。
    回は paused にして工場は進めない（枠も空く）。「続ける」（resume_run）で止めた所から"""
    run = LIB.get_run(run_id)
    if not run or run["state"] not in LIB.ACTIVE:
        raise ValueError("この制作は動いていません")
    lk = _user_lock(run["user"])
    if not lk.acquire(timeout=90):
        raise ValueError("工場が今ちょうど作業中です。1〜2 分してからもう一度押してください")
    try:
        cancelled = _stop_generation(run.get("slug"))
        det = dict(run["detail"], paused_from=run["state"], paused_at=P.now_iso(), paused_by=by)
        LIB.update_run(run["id"], state="paused", reason="ユーザーが止めました", detail=det,
                       log=f"ユーザーが止めました（作品と作った物は残します。動画の依頼 {cancelled} 本を取り消し）")
        return LIB.get_run(run["id"])
    finally:
        lk.release()


def resume_run(run_id, by=None):
    """止めた制作を続ける：止める前の段に戻し、作品の全自動を止まった話から始め直す（工場の見回りが始め直す）"""
    run = LIB.get_run(run_id)
    if not run or run["state"] != "paused":
        raise ValueError("止めた制作ではありません")
    prev = run["detail"].get("paused_from") or "producing"
    if prev == "waiting":
        prev = "producing"
    det = dict(run["detail"], restarts=0)
    for k in ("stopped_seen", "paused_from", "paused_at", "paused_by", "progress", "idle_seen"):   # 止めていた間は「進んでいない」に数えない（続けた直後に「3 時間進んでいない」で止まった）
        det.pop(k, None)
    LIB.update_run(run["id"], state=prev, reason="", detail=det, log="ユーザーが続けました（止めた所から）")
    LIB.set_status(run["story"], "running")
    kick()
    return LIB.get_run(run["id"])


def pause_all(uid, by=None):
    """一括で止める：工場を切り、動いている制作をすべて「止める」（作品と作った物は残す）。止めた本数と失敗"""
    LIB.save_settings(uid, {"enabled": False})
    done, failed = 0, []
    for r in LIB.active_runs(uid):
        if r["state"] == "trial_hold":                               # 試しで止めている回は、もう止まっている（人の判断を待つまま）
            continue
        try:
            pause_run(r["id"], by=by)
            done += 1
        except ValueError as e:
            failed.append(str(e))
    return {"paused": done, "failed": failed}


def resume_all(uid, by=None):
    """一括で続ける：止めた制作をすべて止めた所から続け、工場を入れる"""
    done = 0
    for r in LIB.paused_runs(uid):
        try:
            resume_run(r["id"], by=by)
            done += 1
        except ValueError:
            pass
    LIB.save_settings(uid, {"enabled": True})
    kick()
    return {"resumed": done}


def _trial_limit(run, st):
    """この回で先に作る話の数（0＝全部）：回に「あと何話まで」があればそれ、試しを外していれば 0、無ければ工場の設定"""
    det = run["detail"]
    if det.get("trial_off"):
        return 0
    return int(det.get("trial_until") or st.get("trial_eps") or 0)


def target_eps(run, total, st=None):
    """この回で今作る予定の話の数（試しなら試しの数まで）"""
    lim = _trial_limit(run, st if st is not None else LIB.settings(run["user"]))
    return min(total, lim) if lim and total else total


def _done_eps(pj):
    return sum(1 for e in (_srv()._short_view(pj) or {}).get("eps") or [] if e.get("phase") in ("done", "finished"))


def _trial_reached(run, st, pj):
    lim = _trial_limit(run, st)
    return bool(lim) and _done_eps(pj) >= lim and bool(_pending_eps(pj))


def _hold_trial(run, story, pj):
    """先の数話ができた：生成を止め（作品と作った物は残す）、できた話の点付け・公開だけ続けて、人の「続ける」を待つ"""
    n = _done_eps(pj)
    done_ids = {e.get("id") for e in (_srv()._short_view(pj) or {}).get("eps") or [] if e.get("phase") in ("done", "finished")}
    cancelled = _stop_generation(run.get("slug"), keep_eps=done_ids)   # 先の話のために出した動画の依頼も取り消す（できた話の直しは残す）
    if cancelled:
        LIB.update_run(run["id"], log=f"先の話の動画の依頼 {cancelled} 本を取り消しました")
        run = LIB.get_run(run["id"])
    if run["detail"].get("stop_at"):                                  # 人が「第 n 話まで」と決めて止めた
        run = LIB.update_run(run["id"], state="trial_hold", reason=f"指定の第 {n} 話まで作りました。続けるかどうかを待っています",
                             detail=dict(run["detail"], trial_done=n, trial_at=P.now_iso()),
                             log=f"指定の第 {n} 話まで作ったので、生成を止めて判断を待ちます（できた話の点付けと公開は続けます）")
        _say(run["user"], "factory_trial", f"「{story['title']}」を指定の第 {n} 話まで作りました", "制作ラインで「続けて全部作る」か「もう数話作る」を選んでください。", run.get("slug"))
        return run
    run = LIB.update_run(run["id"], state="trial_hold", reason=f"試しの {n} 話ができました。続けるかどうかを待っています",
                         detail=dict(run["detail"], trial_done=n, trial_at=P.now_iso()),
                         log=f"試しの {n} 話ができたので、生成を止めて判断を待ちます（できた話の点付けと公開は続けます）")
    _say(run["user"], "factory_trial", f"「{story['title']}」の試しの {n} 話ができました", "反応を見て、制作ラインで「続けて全部作る」か「もう数話作る」を選んでください。", run.get("slug"))
    return run


def _trial_holding(run, story, st):
    """試しの数話で止めている間：できた話の点付け・直し・公開だけ進める"""
    _publish_ready_eps(run, story, st)


def continue_trial(run_id, more=None, by=None):
    """試しで止めた回を続ける：more（話の数）があればあと more 話でまた止める、無ければ最後まで作る"""
    run = LIB.get_run(run_id)
    if not run or run["state"] != "trial_hold":
        raise ValueError("試しで止めている制作ではありません")
    det = {k: v for k, v in run["detail"].items() if k not in ("stopped_seen", "progress", "idle_seen", "stop_at")}
    det["restarts"] = 0
    if more:
        det["trial_until"] = int(det.get("trial_done") or 0) + int(more)
        det.pop("trial_off", None)
        log = f"ユーザーが続けました（あと {int(more)} 話作ってまた止める）"
    else:
        det["trial_off"] = True
        log = "ユーザーが続けました（最後まで作る）"
    LIB.update_run(run["id"], state="producing", reason="", detail=det, log=log)
    kick()
    return LIB.get_run(run["id"])


def fix_again(run_id, by=None):
    """公開を止めている話（いちばん前のまだ出していない、合格点に届かない話）を、もう一度直す。
    直しの回数を 1 回足し、そのビートの直した回数を数え直す。直し終えたら点を付け直し、合格なら上げる（工場の次の 1 歩から）"""
    run = LIB.get_run(run_id)
    if not run or not run.get("slug"):
        raise ValueError("この物語の制作がありません")
    pj = P.load(run["slug"])
    sent = PUB.sent(pj)
    rec = dict(run["detail"].get("ep_pub") or {})
    for idx, ep in enumerate(pj.get("episodes") or [], 1):
        epno = int(ep.get("n") or idx)
        if str(epno) in sent:
            continue
        r = rec.get(ep["id"])
        if not r or "total" not in r:
            raise ValueError(f"第 {epno} 話はまだ点が付いていません")
        if r.get("fixing"):
            raise ValueError(f"第 {epno} 話はいま直しています")
        r = rec[ep["id"]] = dict(r, extra=int(r.get("extra") or 0) + 1)
        r.pop("nofix", None)
        r.pop("grace_noted", None)
        mine = {str(c.get("n")) for c in pj.get("cuts") or [] if c.get("episode") == ep["id"]}
        attempts = {k: v for k, v in (run["detail"].get("fix_attempts") or {}).items() if k not in mine}   # この話のビートは、もう一度直せるように数え直す
        LIB.update_run(run_id, detail=dict(run["detail"], ep_pub=rec, fix_attempts=attempts), log=f"第 {epno} 話（{r['total']} 点）をもう一度直します（{(by or '人')} が頼みました）")
        kick()
        return LIB.get_run(run_id)
    raise ValueError("直す話がありません（どの話も公開してあるか、まだできていません）")


def set_stop_at(run_id, n, by=None):
    """生産中・人が止めた制作に「第 n 話まで作ったら止める」を付ける（0・None＝外して最後まで）。
    止まったあとは試しで止めたときと同じ（できた話の点付け・公開は続け、「続ける」「あと N 話」を待つ）"""
    run = LIB.get_run(run_id)
    if not run or LIB.category(run) not in ("running", "paused"):
        raise ValueError("制作中か、止めている制作だけに付けられます")
    det = {k: v for k, v in run["detail"].items() if k not in ("stopped_seen", "progress", "idle_seen")}
    n = int(n or 0)
    if n < 0 or n > 200:
        raise ValueError("話の数が正しくありません")
    if n:
        det["trial_until"], det["stop_at"] = n, True
        det.pop("trial_off", None)
        log = f"ユーザーが「第 {n} 話まで作ったら止める」にしました"
    else:
        det.pop("trial_until", None)
        det.pop("stop_at", None)
        det["trial_off"] = True
        log = "ユーザーが「止める話」を外しました（最後まで作る）"
    LIB.update_run(run["id"], detail=det, log=log)
    kick()
    return LIB.get_run(run["id"])


STEPS = {"trial_hold": _trial_holding, "script_fix": _script_fixing, "creating": _create, "producing": _producing, "scoring": _scoring, "fixing": _fixing, "publishing": _publishing, "waiting_cap": _publishing, "waiting": _waiting}


def _ready(uid):
    """新しく始めてよいか：(はい／いいえ, 理由)"""
    from . import models as M
    from . import usage as U
    from . import generation as F
    if not M.video_ready()["short"]:
        return False, "使える動画モデルがありません"
    from . import images as IM
    if not IM.gen_state(None)["ok"]:                                 # 素材の画像を作れないと、脚本まで書いたあとで必ず止まる（AI の枠を無駄にしない）
        return False, "画像を作る先がありません"
    try:
        U.check(uid, mode=F.MODE)
    except U.QuotaError as e:
        return False, str(e)
    return True, ""


_user_locks = {}
_locks_guard = threading.Lock()


ATTEMPTS_PER_CAP = 3                                                # 1 日に試す回の数＝1 日の上限 × これ


def _user_lock(uid):
    with _locks_guard:
        return _user_locks.setdefault(uid, threading.Lock())


def step_user(uid, wait=True):
    """その人の工場を 1 歩進める。同じ人の 1 歩は同時に 1 つだけ（裏の見回りと「今すぐ進める」が重なって、1 つの物語に作品が 2 つできないように）。
    wait=False なら、前の 1 歩が終わっていないとき何もしない"""
    lk = _user_lock(uid)
    if not lk.acquire(blocking=wait):
        return None
    try:
        return _step_user(uid)
    finally:
        lk.release()


def _video_open():
    """動画の後端が使えるか（使える動画モデルが 1 つでもあるか）"""
    from . import models as M
    try:
        return bool(M.video_ready()["short"])
    except Exception:
        return False


def _has_slot(runs):
    """次の物語を始められるか：動画の後端が使えて、同時に作る数が PARALLEL_MAX に届いていない"""
    return _video_open() and len(runs) < PARALLEL_MAX


def retry_run(run_id, by=None):
    """人の判断待ち（stuck）の制作を、止まった所からもう一度（作品のある回だけ）。自動の始め直し・脚本の自動の直しの回数も数え直す"""
    run = LIB.get_run(run_id)
    if not run or LIB.category(run) != "attention":
        raise ValueError("人の判断待ちの制作ではありません")
    if not run.get("slug"):
        raise ValueError("まだ作品が無い制作です。原作ライブラリで並べ直してください")
    det = {k: v for k, v in run["detail"].items() if k not in ("stopped_seen", "progress", "idle_seen", "script_fix", "wait_until")}
    det["restarts"] = 0
    LIB.update_run(run["id"], state="producing", reason="", detail=det, log="ユーザーがもう一度試しました（止まった所から）")
    LIB.set_status(run["story"], "running")
    kick()
    return LIB.get_run(run["id"])


def _in_video(run):
    """動画の段階に入った回か（次の物語を取ってよいかの目安）"""
    return run["state"] in ("scoring", "fixing", "publishing", "waiting_cap") or (run["state"] == "producing" and bool(run["detail"].get("video")))


def _step_user(uid):
    st = LIB.settings(uid)
    last = None
    for run in LIB.active_runs(uid):                                  # 動いている回を 1 歩ずつ
        r = _step_run(uid, run, st)
        if r and r["state"] not in LIB.ACTIVE:
            return r                                                 # 終わった（公開した・止まった）回があれば、次の物語は次の見回りで取る
        last = r or last
    runs = [r for r in LIB.active_runs(uid) if r["state"] != "trial_hold"]   # 試しで止めている回は枠に数えない（資源を使っていない）
    if not st["enabled"] or not all(_in_video(r) for r in runs):    # 脚本を書く物語は 1 本ずつ（動いている物語がどれも動画の段階に入ってから次を取る）
        return last or (runs[0] if runs else None)
    if not _has_slot(runs):                                          # PARALLEL_MAX 本作っている（または動画の後端が使えない）
        return last or (runs[0] if runs else None)
    if LIB.count_today(uid, "started_at") >= MAX_STARTS_PER_DAY:
        return last                                                  # 安全の上限（審査で戻るのが続いても AI の費用を使い続けない）
    LIB.release_orphans(uid)                                         # 回の無いまま「作っている」になった物語を戻す（取ってから回を書く前に落ちた等）
    ok, why = _ready(uid)
    if not ok:
        return last
    story = LIB.claim_next(uid)
    if story is None:
        return last
    run = LIB.new_run(uid, story)
    run = LIB.update_run(run["id"], detail=dict(run["detail"], aspect=LIB.aspect_of(story)), log=f"制作リストの「{story['title']}」を取りました")
    return _step_run(uid, run, st)


def _step_run(uid, run, st):
    story = LIB.get(run["story"], text=True)
    if story is None:
        return LIB.update_run(run["id"], state="stuck", reason="物語が消されました", log="物語が消されました")
    if run.get("slug") and run["state"] in LIB.ACTIVE and LIB.project_state(run["slug"]) in ("trash", "purged", "missing", "archived"):
        _stuck(run, story, "作品がゴミ箱に入った（またはアーカイブした）ので止めました（作り直すなら、制作リストでこの物語を並べ直してください）", notify=False, auto=False)   # 本人が入れたので知らせない
        return LIB.get_run(run["id"])
    fn = STEPS.get(run["state"])
    if fn:
        user = AUTH.get_user(uid)
        AUTH.set_current(user)
        from . import usage as U
        with U.bill_to(uid):
            fn(run, story, st)
    return LIB.get_run(run["id"])


def _step_safe(uid):
    try:
        step_user(uid, wait=False)                                   # その人の前の 1 歩（AI の採点など）がまだ終わっていなければ飛ばす
    except Exception as e:                                           # 1 人の失敗でほかの人を止めない
        print(f"[工場] {uid}: {e}\n{traceback.format_exc(limit=3)}", flush=True)


def tick(wait=False):
    """全員を 1 歩ずつ進める。1 人ずつ別の糸で（AI の採点に数分かかる人がいても、ほかの人を待たせない）"""
    with _lock:
        users = set(LIB.enabled_users()) | {r["user"] for r in _active_runs()}
    ths = [threading.Thread(target=_step_safe, args=(u,), daemon=True, name=f"factory-{u}") for u in users]
    for t in ths:
        t.start()
    if wait:
        for t in ths:
            t.join()


def _active_runs():
    from . import db as DB
    return DB.q(f"SELECT user FROM factory_runs WHERE state IN ({','.join('?' * len(LIB.ACTIVE))})", LIB.ACTIVE)


def kick():
    threading.Thread(target=tick, daemon=True, name="factory-kick").start()


_owner = {}


def _own_factory():
    """同じデータ（同じ motto_studio.db）を見るサーバーが 2 つ動いても、工場を進めるのは 1 つだけ（2 つのサーバーが同じ回を進め、
    公開の進み具合を持っていない方が「送り終えた」と記録した）。持てたら True。持ち主のプロセスが終われば次のサーバーが持つ"""
    if _owner.get("fh"):
        return True
    import fcntl
    from . import db as DB
    f = open(str(DB.path()) + ".factory.lock", "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _owner["fh"] = f
    return True


def start(base_url, tick_sec=TICK_SEC):
    """サーバーの起動時に呼ぶ：裏で tick_sec ごとに進める（同じデータを見るほかのサーバーが工場を持っていれば待つ）"""
    _base["url"] = base_url

    def loop():
        while True:
            time.sleep(tick_sec)
            try:
                if _own_factory():
                    tick()
                    from . import collect as COL
                    COL.daily_tick()                                 # 候補：1 日に推す数に足りなければ収集する
            except Exception as e:
                print(f"[工場] {e}", flush=True)
    threading.Thread(target=loop, daemon=True, name="factory").start()
