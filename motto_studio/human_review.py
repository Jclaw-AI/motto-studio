"""人の審査（工程の一番最後に置く、人が見る前提の段）。
drama-skills の「完成した映像の確認と作り直しの振り分け」（short-drama-review/references/generated-media.md）を人がする段：書き出した 1 本を人が音つきで見て、
ビートごとに 6 つに分け、作り直すかを人が決める。FW の framework.json の review.human が true の作品だけ（書かない FW は今と同じ動き）。
画面（server の /human_review）とコマンド（python -m motto_studio human-review …）は、ここの関数を呼ぶ"""
import threading

from . import project as P
from . import framework as FW

KINDS = {                                                             # 6 つの分け方（原本の 6 段の順。重さの軽い順）
    "keep": "そのまま使う",                                           # 普通の速さで見て目立たない
    "trim": "切って避ける",                                           # 崩れが使う動きの外にあり、切れば伝わる
    "post_fix": "後で直す",                                           # 色・音の手直しで済む（本体に道具は無いので記録だけ）
    "suggest_regen": "作り直しを勧める",                              # 分かるが目立ち直しきれない（作り手が「このまま使う」と決めてよい）
    "must_regen": "必ず作り直す",                                     # 大事な動き・セリフ・物が映らない、人物の取り違え
    "edit_restore": "つなぎで戻す",                                   # 素材には映っているのに、つなぎ・字幕で失った（記録だけ）
}
REGEN = ("suggest_regen", "must_regen")                               # 作り直しを頼める分け方
EXIT_AFTER = 2                                                        # 人が頼んだ作り直しがこの回数で直らなければ 3 つの出口を出す（原本：同じ入力で 1〜2 回 → 出口を作り手に選ばせる）
EXITS = {"use": "今の版を使う", "neighbor": "隣のビートで見せる", "drop": "削る"}


def on(pj):
    """この作品で人の審査を使うか"""
    return FW.human_review_on(pj)


def _ep(pj, ep_id):
    ep = next((e for e in pj.get("episodes") or [] if e["id"] == ep_id), None)
    if ep is None:
        raise ValueError("その話がありません")
    return ep


def _cut(pj, n):
    try:
        return P.get_cut(pj, int(n))
    except Exception:
        raise ValueError(f"ビート {n} がありません")


def _cur_ver(c):
    """採用中の版の番号（1 始まり）。版が無ければ None"""
    vers = c["video"].get("versions") or []
    if not vers:
        return None
    k = c["video"].get("selected")
    return (int(k) if k is not None and 0 <= int(k) < len(vers) else len(vers) - 1) + 1


def _regen_busy(pj, n):
    """このビートを今作り直しているか（一括生成の最中で、このビートがまだ決まっていない）"""
    u = pj.get("unattended") or {}
    st = (u.get("cuts") or {}).get(str(n)) or {}
    return bool(u.get("active")) and st.get("status") not in (None, "ok", "gave_up", "unreviewed")


def view(pj, ep_id):
    """画面用：話の人の審査の状態と、ビートごとの判定（今の版に付いた判定だけを「判定済み」とする）"""
    ep = _ep(pj, ep_id)
    beats = []
    for c in [x for x in pj.get("cuts") or [] if x.get("episode") == ep_id]:
        cv = _cur_ver(c)
        lk = c.get("human_review") or {}
        vv = (c["video"].get("versions") or [None])[cv - 1] if cv else None
        vd = (vv or {}).get("verdict") or {}
        judged = bool(lk.get("kind")) and lk.get("ver") == cv
        regens = int(lk.get("regens") or 0)
        beats.append({
            "n": c["n"], "label": P.beat_label(pj, c["n"]), "ver": cv, "versions": len(c["video"].get("versions") or []),
            "kind": lk.get("kind") if judged else None, "time": lk.get("time") if judged else None, "note": lk.get("note") if judged else "",
            "prev": None if judged or not lk.get("kind") else {"ver": lk.get("ver"), "kind": lk.get("kind"), "note": lk.get("note") or ""},   # 前の版に付けた判定（作り直したあとに見比べる）
            "auto": (vd.get("reason") or "").removeprefix("審査：") if (vd.get("human") or vd.get("result") == "retry") else "",   # 自動の審査が人に回した理由（参考。頭の「審査：」は画面の見出しと重なるので外す）
            "regens": regens, "asked": bool(lk.get("asked")) and lk.get("ver") == cv,
            "busy": _regen_busy(pj, c["n"]),
            "exits": judged and lk.get("kind") in REGEN and regens >= EXIT_AFTER,   # 2 回作り直しても直らない → 3 つの出口
            "exit": lk.get("exit") or None, "skip": bool(c.get("skip_export")),
        })
    lk = ep.get("human_review") or {}
    todo = [b["n"] for b in beats if not b["kind"] and not b["skip"]]
    ask = [b["n"] for b in beats if b["kind"] in REGEN and not b["asked"] and not b["busy"] and not b["exits"] and not b["skip"]]
    return {"on": True, "status": lk.get("status") or "waiting", "kinds": KINDS, "exits": EXITS, "beats": beats,
            "todo": todo, "ask": ask, "busy": any(b["busy"] for b in beats),
            "can_finish": not todo and not any(b["busy"] for b in beats) and not any(b["kind"] in REGEN and not b["skip"] and b["exit"] != "use" for b in beats)}


def put(slug, n, kind, t=None, note="", user=None):
    """ビート n の今の版に判定を残す（kind は KINDS のどれか。None なら判定を消す）"""
    if kind is not None and kind not in KINDS:
        raise ValueError("判定は " + "・".join(KINDS.values()) + " のどれかです")
    try:
        t = None if t in (None, "") else round(float(t), 2)
    except (TypeError, ValueError):
        raise ValueError("秒は数で書いてください")
    note = str(note or "").strip()[:400]
    if kind in REGEN and not note:
        raise ValueError("作り直すときは、どの秒に何が起きているかをメモに書いてください（作り直しの指示になります）")
    box = {}
    def _f(pj):
        c = _cut(pj, n)
        cv = _cur_ver(c)
        if cv is None:
            raise ValueError(f"{P.beat_label(pj, c['n'])} には動画がありません")
        old = c.get("human_review") or {}
        keep = {k: old[k] for k in ("regens",) if k in old}             # 頼んだ作り直しの回数は版が変わっても続ける
        c["human_review"] = dict(keep, ver=cv, kind=kind, time=t, note=note, by=user, at=P.now_iso()) if kind else keep
        box["label"] = P.beat_label(pj, c["n"]) + f" v{cv}"
    P.update_fresh(slug, _f)
    P.log_activity(slug, "人の審査", f"{box['label']}：{KINDS.get(kind, '判定を消した')}" + (f"（{t} 秒）" if t is not None else "") + (f"　{note}" if note else ""), user=user, source="人の審査")


def regen(slug, ep_id, uid=None):
    """「作り直しを頼む」：作り直しに分けたビートを、メモを指示にして 1 本ずつ作り直す（自動の作り直しは 0 回＝できた版をまた人が見る）。頼んだビートの番号を返す"""
    from . import server as SV
    pj = P.load(slug)
    v = view(pj, ep_id)
    if not v["ask"]:
        raise ValueError("作り直しを頼むビートがありません（作り直しに分けて、まだ頼んでいないビートだけ頼めます）")
    if (pj.get("unattended") or {}).get("active") or (pj.get("short_fix") or {}).get("active"):
        raise ValueError("いま動画を作っています。終わってから頼んでください")
    by_n = {b["n"]: b for b in v["beats"]}
    items = [{"n": n, "text": f"人の審査で「{KINDS[by_n[n]['kind']]}」" + (f"（{by_n[n]['time']} 秒）" if by_n[n]["time"] is not None else "") + f"：{by_n[n]['note']}"} for n in v["ask"]]
    SV._short_fix_begin(slug, items, uid)
    def _f(p2):
        for n in v["ask"]:
            c = _cut(p2, n)
            lk = c.setdefault("human_review", {})
            lk.update(asked=True, regens=int(lk.get("regens") or 0) + 1)
        _ep(p2, ep_id)["human_review"] = dict(_ep(p2, ep_id).get("human_review") or {}, status="regen")
    P.update_fresh(slug, _f)
    P.log_activity(slug, "人の審査", "作り直しを頼んだ：" + "、".join(P.beat_label(pj, n) for n in v["ask"]), user=None, source="人の審査")
    return v["ask"]


def trim(slug, n, a, b, user=None):
    """「切って避ける」：今の版の a〜b 秒を残した新しい版を作って採用し、判定を「切って避ける」で残す。新しい版の番号を返す"""
    from . import video as V
    pj = P.load(slug)
    c = _cut(pj, n)
    cv = _cur_ver(c)
    if cv is None:
        raise ValueError(f"{P.beat_label(pj, c['n'])} には動画がありません")
    k = V.trim_range(pj, c["n"], cv, a, b)
    def _f(p2):
        cc = _cut(p2, n)
        old = cc.get("human_review") or {}
        cc["human_review"] = dict(regens=int(old.get("regens") or 0), ver=k, kind="trim", time=None,
                          note=f"v{cv} の {float(a):.2f}〜{float(b):.2f} 秒を残した" + (f"（{old.get('note')}）" if old.get("note") else ""), by=user, at=P.now_iso())
    P.update_fresh(slug, _f)
    return k


def choose_exit(slug, n, how, user=None):
    """3 つの出口（2 回作り直しても直らないとき）：use＝今の版を使う／neighbor＝隣のビートで見せる（画面のアシストに直しの相談を送る）／drop＝削る（書き出しで飛ばす）。
    undrop で削るのをやめる"""
    if how not in EXITS and how != "undrop":
        raise ValueError("出口は " + "・".join(EXITS.values()) + " のどれかです")
    box = {}
    def _f(pj):
        c = _cut(pj, n)
        lk = c.setdefault("human_review", {})
        box.update(label=P.beat_label(pj, c["n"]), note=lk.get("note") or "", ver=_cur_ver(c))
        if how == "undrop":
            c.pop("skip_export", None)
            lk.pop("exit", None)
            return
        lk["exit"] = how
        if how == "drop":
            c["skip_export"] = True
        else:
            c.pop("skip_export", None)
    P.update_fresh(slug, _f)
    if how == "neighbor":
        from . import assist as A
        A.send(slug, f"人の審査で、{box['label']} は作り直しを {EXIT_AFTER} 回頼んでも直りませんでした（判定のメモ：{box['note'] or 'なし'}）。"
                     "このビートで見せたかった情報を、隣のビートで見せる直し方を考えてください。どのビートの脚本の行と生成プロンプトをどう変えるかの案を先に見せ、私の OK をもらってから直してください。",
               context="人の審査の出口「隣のビートで見せる」", label="人の審査：隣のビートで見せる", user=user)
    P.log_activity(slug, "人の審査", f"{box['label']}：出口「{'削るのをやめた' if how == 'undrop' else EXITS[how]}」", user=user, source="人の審査")


def finish(slug, ep_id, user=None):
    """「審査を終える」：全ビートを判定し、作り直しが残っていなければ話の審査を済みにし、全自動が人の審査で待っていれば次の話へ進める"""
    from . import server as SV
    pj = P.load(slug)
    v = view(pj, ep_id)
    if v["todo"]:
        raise ValueError(f"まだ判定していないビートが {len(v['todo'])} つあります（" + "、".join(P.beat_label(pj, n) for n in v["todo"][:5]) + "）")
    if v["busy"]:
        raise ValueError("いま作り直しています。できた版を見てから終えてください")
    if not v["can_finish"]:
        raise ValueError("作り直しに分けたビートが残っています。作り直しを頼むか、判定を変えるか、出口を選んでください")
    box = {"go": False}
    def _f(p2):
        ep = _ep(p2, ep_id)
        ep["human_review"] = dict(ep.get("human_review") or {}, status="done", done_at=P.now_iso(), by=user)
        ap = p2.get("autopilot") or {}
        eps = list(ap.get("eps") or [])
        i = int(ap.get("i") or 0)
        if ap.get("stage") == "human_review" and i < len(eps) and eps[i] == ep_id:   # 全自動がこの話の人の審査で待っていた → 次の話へ
            ap.update(active=True, i=i + 1, stage="prompts", sends=0, script_sends=0, sent_at=None, assets_tries=0)
            SV._ap_log(ap, f"{P.ep_name(p2, ep['n'])}の人の審査が済んだ。次へ")
            box["go"] = True
    P.update_fresh(slug, _f)
    P.log_activity(slug, "人の審査", f"{P.ep_name(pj, _ep(pj, ep_id)['n'])}の審査を終えた", user=user, source="人の審査")
    if box["go"]:
        threading.Thread(target=SV._autopilot_step, args=(slug,), daemon=True).start()
    return box["go"]
