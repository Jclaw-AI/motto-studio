"""制作リスト（物語の置き場）と工場の設定・記録（物語を置き、工場が自動で選び、作り、確かめ、点を付け、直し、80 点を超えたら公開し、知らせる。人が押さなくても進む）。

物語（stories）：持ち主・組織・題名・作者・本文・状態。組織の人は同じ組織の物語を見られ、工場もそれを使える（共有しない物語は本人だけ）。
  状態：new（まだ）／running（工場が作っている）／published（公開した）／stuck（人の判断が要る）／skipped（使わない）
工場の設定（factory）：ユーザーごと。enabled・1 日に公開する上限・話数・1 話の長さ・合格点・直す回数の上限・公開するか・発行先（publishers.py）。
工場の記録（factory_runs）：1 つの物語を 1 つの作品にする 1 回。state は factory.py の段階。
本文は使う権利のあるもの（自分で書いた・権利を持つ・著作権の切れた）だけ。登録するときに本人が確かめる。
"""
import json
import secrets

from . import db as DB
from . import project as P

STATUSES = ("candidate", "new", "running", "published", "stuck", "skipped", "returned", "withdrawn")
# candidate＝候補（工場は使わない。人が「加える」と new）／returned＝脚本の審査に通らず戻した／withdrawn＝人が制作リストから下げた
MIN_CHARS = 200
DEFAULTS = {"enabled": False, "daily_cap": 3, "episodes": 1, "target_seconds": 120, "min_score": 80, "max_rounds": 3, "publish": False, "trial_eps": 0}
# publish は既定で切る：人が発行先を選んで入れるまで、勝手にどこかへ出さないため
LIMITS = {"daily_cap": (1, 20), "episodes": (1, 15), "target_seconds": (30, 300), "min_score": (50, 100), "max_rounds": (0, 6), "trial_eps": (0, 50)}
SUMMARY_COLS = "id, owner, org, title, author, chars, genres, note, status, slug, score, source, fit, fit_note, intro_ja, intro_zh, triage, skip_reason, studio, aspect, adapt, created_at, updated_at"


def _row(r, text=False):
    if r is None:
        return None
    d = {k: r[k] for k in ("id", "owner", "org", "title", "author", "chars", "note", "status", "slug", "score", "source", "fit", "fit_note", "intro_ja", "intro_zh", "skip_reason", "studio", "aspect", "adapt", "created_at", "updated_at")}
    try:
        d["triage"] = json.loads(r["triage"]) if r["triage"] else None
    except (ValueError, TypeError):
        d["triage"] = None
    d["genres"] = [g for g in (r["genres"] or "").split(",") if g]
    if text:
        d["text"] = r["text"]
    return d


def _org(uid):
    from . import auth as AUTH
    return AUTH.home_org(uid)


# --- 物語 -------------------------------------------------------------------------

def new_id():
    return "st_" + secrets.token_hex(5)


def add(owner, title, text, author="", genres=(), note="", share=True, source=None, fit=None, fit_note=None, status="new", sid=None, intro_ja=None, intro_zh=None, triage=None):
    title = (title or "").strip()[:100]
    text = (text or "").strip()
    if not title:
        raise ValueError("題名を入れてください")
    if len(text) < MIN_CHARS:
        raise ValueError(f"本文は {MIN_CHARS} 字以上にしてください")
    if len(text) > P.ORIGINAL_MAX_CHARS:
        raise ValueError(f"本文が長すぎます（{P.ORIGINAL_MAX_CHARS:,} 字まで）")
    sid = sid or new_id()
    now = P.now_iso()
    gs = ",".join(dict.fromkeys(g.strip()[:20] for g in (genres or []) if g and g.strip()))[:200]
    DB.ex("INSERT INTO stories(id,owner,org,title,author,text,chars,genres,note,status,source,fit,fit_note,intro_ja,intro_zh,triage,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (sid, owner, _org(owner) if share else None, title, (author or "").strip()[:60], text, len(text), gs, (note or "").strip()[:300],
           status if status in STATUSES else "new", source, fit, (fit_note or "")[:300] or None, (intro_ja or "")[:600] or None, (intro_zh or "")[:600] or None,
           json.dumps(triage, ensure_ascii=False) if triage else None, now, now))
    return get(sid)


def get(sid, text=False):
    return _row(DB.q1(f"SELECT {SUMMARY_COLS}{', text' if text else ''} FROM stories WHERE id=?", (sid,)), text)


def can_see(story, user):
    if not story or not user:
        return False
    if user.get("admin") or story["owner"] == user["id"]:
        return True
    return bool(story["org"]) and story["org"] == _org(user["id"])


def can_edit(story, user):
    return bool(story and user and (user.get("admin") or story["owner"] == user["id"]))


def visible(user):
    """見られる物語（本文なし。新しい順）"""
    if user.get("admin"):
        rows = DB.q(f"SELECT {SUMMARY_COLS} FROM stories ORDER BY created_at DESC")
    else:
        org = _org(user["id"])
        rows = DB.q(f"SELECT {SUMMARY_COLS} FROM stories WHERE owner=? OR (org IS NOT NULL AND org=?) ORDER BY created_at DESC", (user["id"], org or "\0"))
    return [_row(r) for r in rows]


def edit(sid, **f):
    keep = {k: v for k, v in f.items() if k in ("title", "author", "note") and v is not None}
    if "genres" in f and f["genres"] is not None:
        keep["genres"] = ",".join(g.strip()[:20] for g in f["genres"] if g and g.strip())[:200]
    if not keep:
        return get(sid)
    if "title" in keep and not str(keep["title"]).strip():
        raise ValueError("題名を入れてください")
    DB.ex(f"UPDATE stories SET {', '.join(k + '=?' for k in keep)}, updated_at=? WHERE id=?", (*keep.values(), P.now_iso(), sid))
    return get(sid)


def set_triage(sid, t, intro_ja=None, intro_zh=None, fit_note=None):
    """簡易審査をやり直した結果を書く（前に収集した物語に理由を足すときなど）"""
    DB.ex("UPDATE stories SET triage=?, fit=?, fit_note=COALESCE(?, fit_note), intro_ja=COALESCE(?, intro_ja), intro_zh=COALESCE(?, intro_zh), updated_at=? WHERE id=?",
          (json.dumps(t, ensure_ascii=False), t.get("fit"), fit_note, intro_ja or None, intro_zh or None, P.now_iso(), sid))


def set_skip_reason(sid, reason):
    DB.ex("UPDATE stories SET skip_reason=?, updated_at=? WHERE id=?", ((reason or "").strip()[:300] or None, P.now_iso(), sid))


def set_status(sid, status, slug=None, score=None):
    if status not in STATUSES:
        raise ValueError("状態が正しくありません")
    DB.ex("UPDATE stories SET status=?, slug=COALESCE(?, slug), score=COALESCE(?, score), updated_at=? WHERE id=?", (status, slug, score, P.now_iso(), sid))


def requeue(sid):
    """並べ直す：前の作品・点は外す（新しい回で作り直す。前の値が残ると古い点と作品が出ていた）"""
    DB.ex("UPDATE stories SET status='new', slug=NULL, score=NULL, updated_at=? WHERE id=?", (P.now_iso(), sid))


def release_orphans(uid):
    """「作っている」なのに動いている回が無い自分の物語を「止まった」に戻す（消す・並べ直すができなくなっていた）"""
    act = {r["story"] for r in DB.q(f"SELECT story FROM factory_runs WHERE user=? AND state IN ({','.join('?' * len(ACTIVE))})", (uid, *ACTIVE))}
    for r in DB.q("SELECT id FROM stories WHERE owner=? AND status='running'", (uid,)):
        if r["id"] not in act:
            DB.ex("UPDATE stories SET status='stuck', updated_at=? WHERE id=? AND status='running'", (P.now_iso(), r["id"]))


def delete(sid):
    s = get(sid)
    if s and s["status"] == "running":
        raise ValueError("工場が作っている物語は消せません（止めてから消してください）")
    DB.ex("DELETE FROM stories WHERE id=?", (sid,))


ASPECTS = ("9:16", "16:9")                                              # 物語ごとに決められる画面の向き（None＝縦 9:16）


def aspect_of(story):
    return (story or {}).get("aspect") if (story or {}).get("aspect") in ASPECTS else "9:16"


def set_aspect(sid, aspect):
    """物語の画面の向き（9:16 縦・16:9 横）を決める。作り始めた物語は変えられない"""
    s = get(sid)
    if not s:
        raise ValueError("物語がありません")
    if s["status"] not in ("candidate", "new", "withdrawn", "returned", "stuck", "skipped"):
        raise ValueError("作っている物語の向きは変えられません")
    v = aspect if aspect in ASPECTS else None
    DB.ex("UPDATE stories SET aspect=?, updated_at=? WHERE id=?", (v, P.now_iso(), sid))
    return get(sid)


ADAPTS = ("core", "faithful")                                          # 物語ごとの原作の改編の幅（None＝core：核を抜き出して改編する）


def adapt_of(story):
    return (story or {}).get("adapt") if (story or {}).get("adapt") in ADAPTS else "core"


def set_adapt(sid, adapt):
    """物語の改編の幅（core 核抽出・faithful 原作どおり）を決める。作り始めた物語は変えられない"""
    s = get(sid)
    if not s:
        raise ValueError("物語がありません")
    if s["status"] not in ("candidate", "new", "withdrawn", "returned", "stuck", "skipped"):
        raise ValueError("作っている物語の改編の幅は変えられません")
    v = adapt if adapt in ADAPTS else None
    DB.ex("UPDATE stories SET adapt=?, updated_at=? WHERE id=?", (v, P.now_iso(), sid))
    return get(sid)


def claim_next(uid):
    """工場が次に使う物語を 1 つ取る（自分の物語 → 組織で共有された物語。それぞれ、人が選んだ物語（簡易審査の点が無い）の古い順 → 収集した物語の改編に向く順）。取った物語は running。無ければ None"""
    org = _org(uid)
    for sql, args in (("SELECT id FROM stories WHERE status='new' AND owner=? ORDER BY fit IS NOT NULL, fit DESC, created_at LIMIT 5", (uid,)),
                      ("SELECT id FROM stories WHERE status='new' AND org IS NOT NULL AND org=? ORDER BY fit IS NOT NULL, fit DESC, created_at LIMIT 5", (org or "\0",))):
        for r in DB.q(sql, args):
            with DB.tx() as c:                                         # 同じ物語を 2 人が取らないように、状態を見ながら書く
                cur = c.execute("UPDATE stories SET status='running', updated_at=? WHERE id=? AND status='new'", (P.now_iso(), r["id"]))
                if cur.rowcount == 1:
                    return get(r["id"], text=True)
    return None


# --- 工場の設定 -----------------------------------------------------------------------

def _publisher_key(uid):
    return f"factory_publisher:{uid}"


def settings(uid):
    r = DB.q1("SELECT * FROM factory WHERE user=?", (uid,))
    st = dict(DEFAULTS) if not r else {k: (bool(r[k]) if isinstance(DEFAULTS[k], bool) else r[k]) for k in DEFAULTS}
    from . import publishers as PUB
    st["publisher"] = DB.meta_get(_publisher_key(uid)) or PUB.DEFAULT      # 発行先は表の列を増やさずに meta に置く（表の形は変えない）
    return st


def save_settings(uid, d):
    cur = settings(uid)
    for k, v in (d or {}).items():
        if k == "publisher" and v is not None:
            from . import publishers as PUB
            if PUB.get(v) is None:
                raise ValueError(f"発行先「{v}」はありません（{'・'.join(PUB.ids())} から選んでください）")
            cur["publisher"] = str(v)
            DB.meta_set(_publisher_key(uid), cur["publisher"])
            continue
        if k not in DEFAULTS or v is None:
            continue
        if isinstance(DEFAULTS[k], bool):
            cur[k] = bool(v)
            continue
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} は数字で入れてください")
        lo, hi = LIMITS[k]
        if not lo <= v <= hi:
            raise ValueError(f"{k} は {lo}〜{hi} です")
        cur[k] = v
    DB.ex("INSERT INTO factory(user,enabled,daily_cap,episodes,target_seconds,min_score,max_rounds,publish,trial_eps,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
          "ON CONFLICT(user) DO UPDATE SET enabled=excluded.enabled, daily_cap=excluded.daily_cap, episodes=excluded.episodes, target_seconds=excluded.target_seconds, "
          "min_score=excluded.min_score, max_rounds=excluded.max_rounds, publish=excluded.publish, trial_eps=excluded.trial_eps, updated_at=excluded.updated_at",
          (uid, int(cur["enabled"]), cur["daily_cap"], cur["episodes"], cur["target_seconds"], cur["min_score"], cur["max_rounds"], int(cur["publish"]), int(cur["trial_eps"]), P.now_iso()))
    return cur


def enabled_users():
    return [r["user"] for r in DB.q("SELECT user FROM factory WHERE enabled=1")]


# --- 工場の記録 -----------------------------------------------------------------------

ACTIVE = ("creating", "producing", "scoring", "fixing", "publishing", "waiting_cap", "waiting", "script_fix", "trial_hold")


def _run(r):
    if r is None:
        return None
    d = dict(r)
    d["detail"] = json.loads(r["detail"] or "{}")
    d["log"] = json.loads(r["log"] or "[]")
    return d


def new_run(uid, story):
    rid = "run_" + secrets.token_hex(5)
    now = P.now_iso()
    DB.ex("INSERT INTO factory_runs(id,user,story,state,rounds,detail,log,started_at,updated_at) VALUES(?,?,?,?,0,'{}','[]',?,?)",
          (rid, uid, story["id"], "creating", now, now))
    return get_run(rid)


def get_run(rid):
    return _run(DB.q1("SELECT * FROM factory_runs WHERE id=?", (rid,)))


def update_run(rid, log=None, **f):
    """記録を書き換える（log は 1 行足す）"""
    run = get_run(rid)
    if run is None:
        return None
    if "detail" in f:
        f["detail"] = json.dumps(f["detail"], ensure_ascii=False)
    if log:
        lines = (run["log"] + [{"at": P.now_iso(), "text": str(log)[:400]}])[-60:]
        f["log"] = json.dumps(lines, ensure_ascii=False)
    f["updated_at"] = P.now_iso()
    DB.ex(f"UPDATE factory_runs SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), rid))
    return get_run(rid)


def active_run(uid):
    return _run(DB.q1(f"SELECT * FROM factory_runs WHERE user=? AND state IN ({','.join('?' * len(ACTIVE))}) ORDER BY started_at DESC LIMIT 1", (uid, *ACTIVE)))


def active_runs(uid):
    """動いている回の全部（古い順）。工場は 1 人につき factory.PARALLEL_MAX 本まで同時に作る"""
    return [_run(r) for r in DB.q(f"SELECT * FROM factory_runs WHERE user=? AND state IN ({','.join('?' * len(ACTIVE))}) ORDER BY started_at", (uid, *ACTIVE))]


def paused_runs(uid):
    """止めた回（ユーザーが「止める」を押した。工場は進めない。「続ける」で戻す）"""
    return [_run(r) for r in DB.q("SELECT * FROM factory_runs WHERE user=? AND state='paused' ORDER BY updated_at DESC", (uid,))]


def paused_run_of_story(sid):
    r = DB.q1("SELECT * FROM factory_runs WHERE story=? AND state='paused' ORDER BY updated_at DESC LIMIT 1", (sid,))
    return _run(r)


def run_of_story(sid):
    """その物語の動いている回（無ければ None）"""
    return _run(DB.q1(f"SELECT * FROM factory_runs WHERE story=? AND state IN ({','.join('?' * len(ACTIVE))}) ORDER BY started_at DESC LIMIT 1", (sid, *ACTIVE)))


# 工場の制作の分け方（全部できた・人が止めた・試作で止めた・制作中 が分かるように）。画面・総覧・コマンドが同じ関数を使う
CATEGORIES = ("running", "trial", "paused", "attention", "done", "withdrawn")


def category(run):
    """制作の分け方：running（生産中。資源待ち・脚本の自動の直しを含む）・trial（試しの数話で止めた）・paused（人が止めた）・
    attention（人の判断が要る）・done（作り終えた：公開した、または公開しない設定で合格）・withdrawn（人が下げた）"""
    st = run.get("state")
    if st in ACTIVE and st != "trial_hold":
        return "running"
    if st == "trial_hold":
        return "trial"
    if st == "paused":
        return "paused"
    if st == "published":
        return "done"
    if st == "withdrawn":
        return "withdrawn"
    reason = run.get("reason") or ""
    if reason.startswith("合格") or "公開しない設定" in reason:          # 公開しない設定で合格
        return "done"
    return "attention"


def runs_for(uid, limit=30):
    return [_run(r) for r in DB.q("SELECT * FROM factory_runs WHERE user=? ORDER BY started_at DESC LIMIT ?", (uid, int(limit)))]


def project_state(slug):
    """記録の作品の今：None（ふつう）｜"archived"｜"trash"（ゴミ箱）｜"purged"（画像・動画を消した）｜"missing"（フォルダが無い）"""
    if not slug:
        return None
    f = P.PROJECTS_DIR / slug / "project.json"
    try:
        mt = f.stat().st_mtime_ns
    except OSError:
        return "missing"
    hit = _STATE_CACHE.get(slug)
    if hit and hit[0] == mt:                                             # project.json が変わっていなければ前の答え（原作ライブラリを開くたびに 70 本余りを全部読んで 2 秒かかっていた）
        return hit[1]
    try:
        pj = P.load(slug)
    except Exception:
        return "missing"
    st = P.deleted_state(pj) or ("archived" if pj.get("archived") else None)
    try:
        mt = f.stat().st_mtime_ns                                        # 読むときに形式の補完で保存することがあるので、読んだあとの時刻でおぼえる
    except OSError:
        pass
    _STATE_CACHE[slug] = (mt, st)
    return st


_STATE_CACHE = {}                                                        # slug → (project.json の更新時刻, project_state の答え)


def set_run_archived(rid, uid, on):
    """工場の記録をアーカイブにする／戻す（一覧から隠すだけ。数・費用・統計はそのまま数える）。動いている回はできない"""
    run = get_run(rid)
    if not run or run["user"] != uid:
        raise KeyError("その記録はありません")
    if run["state"] in ACTIVE:
        raise ValueError("動いている回はアーカイブにできません（止めてから）")
    det = dict(run["detail"])
    if on:
        det["archived"] = P.now_iso()
    else:
        det.pop("archived", None)
    update_run(rid, detail=det)
    return get_run(rid)


def count_started_today(uid):
    """今日始めた回のうち、上限に数えるもの：まだ動いている回と、動画まで進んだ回（脚本の段階で止めた物語は数えない。動画のお金を使っていないので次へ進める）"""
    day = P.now_iso()[:10]
    return sum(1 for r in DB.q("SELECT state, detail FROM factory_runs WHERE user=? AND substr(started_at,1,10)=?", (uid, day))
               if r["state"] in ACTIVE or (json.loads(r["detail"] or "{}") or {}).get("video"))


def count_today(uid, field):
    """今日（サーバーの日付）に始めた・公開した回の数。field は started_at か published_at"""
    day = P.now_iso()[:10]
    return int(DB.q1(f"SELECT COUNT(*) n FROM factory_runs WHERE user=? AND substr({field},1,10)=?", (uid, day))["n"])


def has_source(source):
    return bool(DB.q("SELECT 1 FROM stories WHERE source=? LIMIT 1", (source,)))
