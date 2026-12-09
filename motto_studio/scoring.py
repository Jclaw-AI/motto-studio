"""完成した 1 話の点（0〜100）。工場が「公開してよいか」「直すか」を決めるのに使う。

内訳：
  物語 40 点：judge.score_outline の観点（心・予想・納得・先。各 0〜5）の合計を 40 点に。欠格（はい／いいえの問い）に当たれば −8
  動画 40 点：その話のビートの採用中の版ごとに、点検の結果で 1（合格）／0.8（点検前）／0.3（作り直しが要る）／0（動画が無い・あきらめた）の平均
  視聴 20 点：judge.watch_score（脚本と点検の結果を読んだ視聴者が、最後まで見て次も見たくなるか 0〜5）× 4
物語と視聴の点は AI の判断なので揺れる（AI に点数を付けさせると不安定）。それぞれ judge.SCORE_RUNS 回聞いて平均する。動画の点は機械の点検の結果なので安定。
weak：動画の点を下げたビート（直す候補。理由つき）
"""
import hashlib
import re

from . import judge as JG
from . import project as P

STORY_MAX, VIDEO_MAX, WATCH_MAX = 40, 40, 20
FLAG_PENALTY = 8


def _beats(pj, ep_id):
    return sorted([c for c in pj.get("cuts") or [] if c.get("episode") == ep_id and not c.get("orphan")], key=lambda c: c.get("n") or 0)


OBJ_CAP = 0.5            # 客観の物差しで「直す」と出たビートの点の上限（AI の確認が OK でも）
VOICE_CAP = 0.8          # 声が前後と違うビートの点の上限（作り直しでは直りにくいので直す候補には入れず、後で声をそろえる）


def video_part(pj, ep_id):
    from . import measure as ME
    beats, weak, total = _beats(pj, ep_id), [], 0.0
    msum = ME.summary(pj, beats)                                      # 測るサービスの結果（無ければ何も変わらない）
    voice_off = []
    for c in beats:
        v = c.get("video") or {}
        sel = P.selected_version(c, "video") if v.get("versions") else None
        vd = (sel or {}).get("verdict") or {}
        if not sel:
            s, why = 0.0, "動画がありません"
        elif v.get("status") == "gave_up":
            s, why = 0.0, vd.get("reason") or "作り直しの上限まで試しても直りませんでした"
        elif vd.get("result") == "ok":
            s, why = 1.0, ""
        elif vd.get("result") == "retry":
            s, why = 0.3, vd.get("reason") or "点検で作り直しが要ると判断されました"
        elif not vd:
            s, why = 0.8, ""
        else:
            s, why = 0.5, vd.get("reason") or ""
        found = msum["findings"].get(c["n"]) or []
        fixable = [f for f in found if f["fix"]]
        if fixable:                                                   # 口の合い方・セリフの長さ：作り直しで直す（理由は物差しの言葉で。AI の理由より先に）
            s = min(s, OBJ_CAP)
            why = "／".join([f["reason"] for f in fixable] + ([why] if why else []))
        if any(f["metric"] == "voice" for f in found):
            s = min(s, VOICE_CAP)
            voice_off.append({"n": c["n"], "reason": "／".join(f["reason"] for f in found if f["metric"] == "voice")})
        total += s
        if s < 1.0 and why:
            weak.append({"n": c["n"], "score": s, "reason": why, "metrics": [f["metric"] for f in fixable]})
    avg = total / len(beats) if beats else 0.0
    return {"points": round(avg * VIDEO_MAX, 1), "beats": len(beats), "weak": sorted(weak, key=lambda w: w["score"]),
            "voice_off": voice_off, "measure": {k: msum[k] for k in ("measured", "beats", "lipsync")}}


def _episode_text(pj, ep):
    head = f"題名：{ep.get('title_ja') or ''}\nあらすじ：{ep.get('summary_ja') or ''}\n"
    try:
        body = P.screenplay_text(pj, ep)
    except Exception:
        body = ""
    return (head + body)[:14000]


def _story_from_points(points, flags, reasons, source, runs=None):
    n = max(1, len(points))
    pts = sum(points.values()) / (5 * n) * STORY_MAX - (FLAG_PENALTY if any(flags.values()) else 0)
    out = {"points": round(max(0.0, pts), 1), "detail": points, "flags": [k for k, v in flags.items() if v], "reasons": reasons, "source": source}
    if runs:
        out["runs"] = runs                                           # 何回聞いた平均か（{n, totals}）
    return out


def _picked(slug, ep_id):
    """全自動が大筋の案を点で選んだときの、選んだ案の点（同じ観点の点。無ければ None）"""
    for r in reversed(JG.runs(slug) if slug else []):
        if r.get("kind") == "pick" and r.get("ep") == ep_id and r.get("detail"):
            labs = list((r.get("scores") or {}).keys())
            best = r.get("best")
            if best in labs and labs.index(best) < len(r["detail"]):
                d = r["detail"][labs.index(best)]
                return _story_from_points(d.get("points") or {}, d.get("flags") or {}, d.get("reasons") or {}, "pick")
    return None


def _runs(r):
    return {"n": r.get("runs", 1), "totals": r.get("totals") or [r.get("total")]}


WORK_KEY = "_work"                       # 記録の中で「作品全体の物語の点」を置く名前（話の id と重ならない）


def _original_story(pj, slug, cache):
    from . import outline as OL
    o = OL.load(pj["slug"]) if P.is_adapted(pj) else None
    if o:                                                            # 核抽出の改編：原作でなく改編の大綱（核・人物・見せ場・全話のあらすじ）で付ける
        text = OL.score_text(o, pj.get("title_ja") or "")
        sig = "outline:" + hashlib.sha1(text.encode()).hexdigest()[:16]
    else:
        text = f"題名：{pj.get('title_ja') or ''}\n\n" + P.original_text(pj["slug"])[:14000]
        sig = hashlib.sha1(P.original_text(pj["slug"]).encode()).hexdigest()[:16]
    if cache is not None and (cache.get(WORK_KEY) or {}).get("sig") == sig:
        return dict(cache[WORK_KEY]["story"], cached=True)
    r = JG.score_outline_avg(text, genres=(pj.get("settings") or {}).get("genres"), slug=slug)
    st = _story_from_points(r["points"], r["flags"], r["reasons"], "outline" if o else "original", _runs(r))
    if cache is not None:
        cache[WORK_KEY] = {"sig": sig, "story": st}
    return st


def story_part(pj, ep, slug=None, cache=None):
    """物語の点。脚本の版（JG.script_sig）が同じなら前の点を使う（動画だけ直したあとに、AI の採点の揺れで合否が変わらないように）"""
    if P.is_original(pj):                                            # 原作から作る作品：原作どおりなら原作を、核抽出なら改編の大綱を 1 回だけ採点して、どの話にも同じ点を使う。
        return _original_story(pj, slug, cache)                      # 話ごとに採点すると、見せ場の手前で割った話が「途中で終わる」と低く出た
    sig = JG.script_sig(pj, ep["id"])
    if cache is not None and (cache.get(ep["id"]) or {}).get("sig") == sig:
        return dict(cache[ep["id"]]["story"], cached=True)
    st = _picked(slug, ep["id"])
    if st is None:
        r = JG.score_outline_avg(_episode_text(pj, ep), genres=(pj.get("settings") or {}).get("genres"), slug=slug)
        st = _story_from_points(r["points"], r["flags"], r["reasons"], "script", _runs(r))
    if cache is not None:
        cache[ep["id"]] = {"sig": sig, "story": st}
    return st


def video_sig(pj, ep_id):
    """その話の採用中の動画の組み合わせの指紋（変わらなければ視聴の点を聞き直さない）"""
    keys = []
    for c in _beats(pj, ep_id):
        sel = P.selected_version(c, "video") if (c.get("video") or {}).get("versions") else None
        keys.append(f"{c['n']}:{(sel or {}).get('path')}:{((sel or {}).get('verdict') or {}).get('result')}")
    return hashlib.sha1("|".join(keys).encode()).hexdigest()[:16]


def watch_part(pj, ep, video, slug=None, cache=None):
    sig = video_sig(pj, ep["id"]) + ":" + (JG.script_sig(pj, ep["id"]) or "")
    if cache is not None and (cache.get(ep["id"]) or {}).get("sig") == sig:
        return dict(cache[ep["id"]]["watch"], cached=True)
    checks = "\n".join(f"ビート {w['n']}：{w['reason']}" for w in video["weak"][:10])
    r = JG.watch_score(_episode_text(pj, ep), checks, slug=slug, runs=JG.SCORE_RUNS)
    out = {"points": round(r["point"] * (WATCH_MAX // 5), 1), "reason": r["reason"], "runs": r.get("points") or [r["point"]]}
    if cache is not None:
        cache[ep["id"]] = {"sig": sig, "watch": out}
    return out


def episode_score(pj, ep_id, slug=None, cache=None):
    """cache＝{"story": {話: …}, "watch": {話: …}}（工場の記録に残して、同じ版を聞き直さない）"""
    ep = next((e for e in pj.get("episodes") or [] if e["id"] == ep_id), None)
    if ep is None:
        raise KeyError(f"話 {ep_id} がありません")
    cache = cache if cache is not None else {}
    video = video_part(pj, ep_id)
    story = story_part(pj, ep, slug, cache.setdefault("story", {}))
    watch = watch_part(pj, ep, video, slug, cache.setdefault("watch", {}))
    total = int(round(story["points"] + video["points"] + watch["points"]))
    return {"episode": ep_id, "n": ep.get("n"), "total": total, "story": story, "video": video, "watch": watch}


def work_score(pj, slug=None, cache=None):
    """作品の点＝いちばん低い話の点（どの話も合格点を超えたら公開する）"""
    eps = [episode_score(pj, e["id"], slug, cache) for e in pj.get("episodes") or []]
    return {"total": min((e["total"] for e in eps), default=0), "episodes": eps}


def story_ceiling(story_points):
    """物語の点がこれなら、動画と視聴が満点でも届く最高点"""
    return story_points + VIDEO_MAX + WATCH_MAX


# 点検の理由 → 「ここを直す」のよくある直し（prompts.FIX_PRESETS のキー）。理由の文に合わせて決まった直しを添える（同じ文を送り直すだけにしない）
PRESET_RULES = [
    (r"余計な人|人が多い|別の人|知らない人|extra", "no_extra"),
    (r"同じ人.*2|分身|二人.*同じ|duplicate", "no_dup"),
    (r"カメラ目線|目線|レンズ", "no_lens"),
    (r"笑顔|笑って|笑う|smil", "no_smile"),
    (r"引き|遠い|小さ|wide", "closer"),
    (r"位置|立ち位置|最初から", "in_place"),
    (r"動き|立ち上が|歩き|身振り", "no_move"),
]


def presets_for(reason):
    return [k for rx, k in PRESET_RULES if re.search(rx, reason or "", re.I)]


def fix_items(weak, attempts, limit=5, per_beat=2):
    """直す候補（悪い順）から、まだ per_beat 回直していないビートを limit まで。決まった直しを添える。返り値 [{n, text, presets}]"""
    out = []
    for w in weak:
        if attempts.get(str(w["n"]), 0) >= per_beat:
            continue
        out.append({"n": w["n"], "text": w["reason"], "presets": presets_for(w["reason"])})
        if len(out) >= limit:
            break
    return out
