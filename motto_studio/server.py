"""ローカル HTTP サーバー：画面（static/index.html）の配信と JSON API。標準ライブラリのみ"""
import base64
import binascii
import hashlib
import json
import urllib.parse
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from email.parser import BytesParser
from email.policy import default as email_default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import project as P
from . import framework as FW
from . import human_review as HR
from . import models as M
from . import ffmpeg_utils as FF
from . import dub as DUB
from . import measure as ME
from . import longform as LF
from . import rulepack as RP
from . import film as FS
from . import shot as SH
from . import music as MU
from . import bgm_library as BL
from . import transitions as TR
from . import outline as OL
from . import review as RV
from . import prompts as PR
from . import generation as F
from . import failures as FL
from . import jobs as J
from . import notify as NT
from . import feedback as FB
from . import usertags as UT
from . import images, video
from . import thumbnail as TH
from . import work_info as WI
from . import camera as CAM
from . import routes as ROUTES
from . import usage as U
from . import tokens as TK
from . import assist as A
from . import presets
from . import auth as AUTH

STATIC = P.ROOT / "static"
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
_edit_lock = P.EDIT_LOCK           # project.json の読み書きを直列化する（生成スレッドと共有）


# ----------------------------------------------------------------------
# 作品の状態をまとめて返す（画面はこれを 2 秒ごとに取る）
# ----------------------------------------------------------------------

_access_cache = {}                        # slug → (mtime, {owner, team})。動画の Range 要求が多いので毎回 JSON を読まない


def _need_asset(pj, ref):
    """素材を (種類, 素材) で返す。無ければ分かる文で断る（None のまま分解して TypeError にしない）"""
    found = P.find_asset(pj, str(ref or ""))
    if not found:
        raise ValueError(f"素材「{str(ref or '').lstrip('@')}」がありません")
    return found


def _access_info(slug):
    path = P.project_path(slug)
    try:
        mt = path.stat().st_mtime
    except OSError:
        return None
    c = _access_cache.get(slug)
    if c and c[0] == mt:
        return c[1]
    try:
        with open(path, encoding="utf-8") as fh:                  # 持ち主と組織だけ見る。P.load は形式の補完で保存することがあるので使わない（見るだけの判定の前に書かない）
            pj = json.load(fh)
        info = {"owner": pj.get("owner"), "team": pj.get("team"), "org": pj.get("org"), **({"shares": pj["shares"]} if isinstance(pj.get("shares"), list) else {})}
    except Exception:
        info = {"owner": None, "team": None}                       # 壊れた作品は管理者だけが見られる
    _access_cache[slug] = (mt, info)
    return info


OPEN_STUDIOS = ("short",)                         # 管理者でなくても作れる作品の種類（Shot だけ。ほかは管理者だけ）


def _admin_ok(user):
    """管理者か（ログイン無しの手元の起動では誰でも）"""
    return (not AUTH.enabled()) or bool(user and user.get("admin"))


def _split_by_model(pj, cuts):
    """生成するビートを動画モデルごとに分ける：{モデルのキー: [ビート]}（ビートで別のモデルを指定していればそのモデル）"""
    out = {}
    for n in cuts:
        out.setdefault(M.cut_model(pj, P.get_cut(pj, n)).key, []).append(n)
    return out


def _refs_plan(pj, model):
    """ビートごとに「実際に送る参照」「上限で省く参照」「最初の 1 コマを送るか」（画面の参照チップ用。ffmpeg は走らせない）"""
    out = {}
    for c in pj.get("cuts", []):
        try:
            ub = c.get("mode", "storyboard") == "storyboard" and P.selected_version(c, "board") is not None
            sent, dropped, cont = PR.plan_refs(pj, c, model.max_refs, uses_board=ub, extract=False)
            out[str(c["n"])] = {"sent": [a["id"] for k, a, _ in sent if k != "continuity"], "dropped": [a["id"] for _, a, _ in dropped], "continuity": cont}
        except Exception:
            pass
    return out


_derived_cache = {}                       # slug → (project.json の stat の印, 派生値)。検証・参照計画・次にやること は project.json が変わらなければ計算し直さない
_derived_lock = threading.Lock()


def _file_stamp(slug):
    """project.json の変更の印（mtime_ns とサイズ）。無ければ None"""
    try:
        st = P.project_path(slug).stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return None


def _derived(slug, pj):
    """project.json だけで決まる重い派生値（2 MB の作品で約 200 ms）。ファイルの印が同じならキャッシュを返す"""
    stamp = _file_stamp(slug)
    with _derived_lock:
        hit = _derived_cache.get(slug)
    if hit and hit[0] == stamp:
        return hit[1]
    model = M.video_model(pj)
    allowed = M.allowed_seconds(model)
    bo = bool(model.i2v_endpoint)
    errors, warnings, gen_errors = P.validate_both(pj, model_max_refs=model.max_refs, allowed_seconds=allowed, board_only_model=bo, japanese_prompt_ok=model.japanese_prompt_ok)   # 普通と生成直前の点検を 1 回で
    warnings = list(warnings)
    warnings, acked = P.split_acked(pj, warnings)                       # 承知済みの警告は別に返す
    val = {
        "summary": P.summary(pj),
        "validate": {"errors": errors, "warnings": warnings, "generation_errors": gen_errors, "acked": acked},
        "refs_plan": _refs_plan(pj, model),
        "gen_hint": {c["n"]: P.gen_hint(c) for c in pj.get("cuts", [])},   # 生成ボタンを光らせるか
        "next_step": P.next_step(pj, gen_errors),                     # 「次にやること」
        "estimate": M.estimate_project(pj),
        "constraints": M.constraints_ja(pj),
        "spent_usd": F.spent_usd(pj),
        "spent": F.spent_detail(pj),                                  # 見積と実額の内訳
    }
    with _derived_lock:
        _derived_cache[slug] = (stamp, val)
        if len(_derived_cache) > 64:
            _derived_cache.pop(next(iter(_derived_cache)))
    return val


def view_sig(slug):
    """作品の状態 API の「変わったか」の印。画面は 2 秒ごとに ?sig= を付けて取りに来て、同じなら中身を送らない。
    project.json の印 ＋ ジョブ ＋ アシスト ＋ 見ている人 ＋ 順番待ちの要約。時間で必ず変わる値（経過秒）は入れない"""
    parts = [_file_stamp(slug) or "-"]
    job = J.latest_for(slug)
    parts.append(f"{job.id}:{job.status}:{job.done}:{job.total}:{len(job.log)}" if job else "-")
    parts.append(",".join(f"{j.id}:{j.status}:{j.done}:{len(j.log)}:{len(j.entries)}" for j in _video_jobs(slug)))
    parts.append("busy" if _blocking_job(slug) else "-")
    parts.append("assist" if A.running(slug) else "-")
    parts.append(",".join(v["id"] for v in _viewers(slug)))
    parts.append(_queue_sig())
    try:
        parts.append(str((P.PROJECTS_DIR / slug / "exports").stat().st_mtime_ns))     # 1 本につないだ動画ができたら画面に送る（Motto Studio Shot。project.json は変わらないため）
    except OSError:
        parts.append("-")
    parts.append(SH.busy_sig(slug))                                   # Shot の字幕を作り始めた・進んだら画面に送る
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def queue_public(o, user):
    """順番待ちの要約の公開範囲：管理者（かログイン無し）は全部。それ以外は本数と、自分が見られる作品のジョブだけ（自分のビートの表示に要る）"""
    if o and o.get("computed_at"):
        o = {**o, "age": max(0.0, time.time() - o["computed_at"])}    # 覚えの値の古さ（画面が経過の欄を進めるときの起点）
    if not o or not AUTH.enabled() or (user or {}).get("admin"):
        return o
    out = {k: v for k, v in o.items() if k not in ("jobs", "local_waiting")}
    can = lambda slug: AUTH.can_view(_access_info(slug) or {}, user)   # noqa: E731
    out["jobs"] = [j for j in o.get("jobs") or [] if can(j["slug"])]
    out["local_waiting"] = [r for r in o.get("local_waiting") or [] if can(r["slug"])]
    out["restricted"] = True
    return out


SPEECH_WAIT_SEC = 240                                                 # 版を測り終わるのを待つ上限（測るサービスが遅い・止まっているときは待たずに確認へ）
_speech_busy = set()


def _speech_measure_async(slug, cut_id, ver_idx):
    """版を裏で測る（文字起こしまで。測った記録は工場の点でもそのまま使う）"""
    key = (slug, cut_id, ver_idx)
    if key in _speech_busy:
        return
    _speech_busy.add(key)

    def run():
        try:
            ME.measure_version(slug, cut_id, ver_idx)
        except Exception as e:
            print(f"[聞く確認] {slug} {cut_id} v{ver_idx + 1}: 測れませんでした（{str(e)[:120]}）", flush=True)
        finally:
            _speech_busy.discard(key)
    threading.Thread(target=run, daemon=True).start()


_fw_q_busy = set()                                                    # 審査の段を流している版（作品, カットの id, 版）。サーバーが止まれば消える
FW_Q_PARALLEL = 2                                                     # 1 作品で同時に流す審査の段の数


def _fw_put_verdict(slug, cid, v):
    """審査の段の判定を、verdict コマンドと同じ所（版の履歴・一括生成の状態）に書く"""
    def _fn(pj):
        c = next((x for x in pj.get("cuts") or [] if x.get("id") == cid), None)
        if c is None:
            return
        vers = c["video"].get("versions") or []
        if v.get("ver") and 0 < v["ver"] <= len(vers):
            vers[v["ver"] - 1]["verdict"] = v
        st = _u_state(pj, cid)
        if st is not None:
            st["verdict"] = v
            st.pop("fw_q", None)
    P.update_fresh(slug, _fn)


def _fw_fix_run(slug, cid, n, kind, info):
    """フレームワークの作品のビートの直し（裏で）：kind＝check（生成の前の点検で止まった）・rewrite（作り直し上限 → 白紙から）・refused（断られた）。
    直せたら verdict の --retry と同じ所に書く（次の周で作り直す）。直せない誤り・段が流せないときはあきらめにして理由を残す（止めて知らせる）"""
    def _give_up(why):
        def _g(pj):
            st = _u_state(pj, cid)
            if st is not None and st.get("status") == "fixing":
                st.update(status="gave_up", reason=why[:200], sent_at=None)
                st.pop("fw_fix", None)
                _u_log(pj["unattended"], f"ビート {n}: {why[:160]}")
        P.update_fresh(slug, _g)
    try:
        pj = P.load(slug)
        d = FW.of(pj)
        ep = FW._ep_of(pj, n)
        lines, body, note, voices = {}, None, "", {}
        if kind == "check":
            errs = (FW.gen_errors(pj, {n}).get(n) or [])
            if not errs:
                note = "止まった所はもう直っていた"
            else:
                r = FW.fix_beat(pj, n, errs, d)
                if r["left"]:
                    return _give_up("FW の段では直せない誤り：" + " / ".join(e.split(": ", 1)[-1] for e in r["left"]))
                lines, body = r["lines"], r["prompt"]
                note = "・".join(x for x in ("演技の欄の段で行を直した" if lines else "", "生成プロンプトの段で書き直した" if body else "") if x)
        elif kind == "rewrite":
            why = f"作り直しを重ねても直りませんでした。これまでの判定：{info.get('history') or '（記録なし）'}。前の構図・動作・カットの割り方を繰り返さず、この失敗が起きない書き方で白紙から書き直す"
            body = FW.redo_prompts(pj, ep, {n: why}, d).get(n)
            if not body:
                return _give_up("生成プロンプトの段が書き直せなかった")
            note = "生成プロンプトの段で白紙から書き直した"
        else:
            refused = (info.get("error") or "断りの文なし")[:800]
            fx = FW.run_fix(pj, n, None, d, refused=refused)
            body = fx["body"] if fx["changed"] else None
            voices = fx.get("voices") or {}
            note = "・".join(x for x in ("プロンプトの点検の段で言い換えた" if body else "", "声の説明を言い換えた" if voices else "") if x) or "プロンプトの点検の段は文を変えなかった"

        def _w(p2):
            e2 = next((x for x in p2.get("episodes") or [] if x["id"] == (ep or {}).get("id")), None)
            if lines and e2:
                FW.apply_fill_fix(p2, e2, lines)
            c = next((x for x in p2.get("cuts") or [] if x.get("id") == cid), None)
            if body and c is not None:
                c["prompt_en"], c["prompt_en_stale"] = body, False
                P.apply_on_screen(p2, c)
            if voices and c is not None:
                FW.apply_fix_voices(p2, c, voices)
            st = _u_state(p2, cid)
            if st is not None:
                st.pop("fw_fix", None)
                st["verdict"] = {"result": "retry", "reason": "FW：" + note, "at": P.now_iso(), "fw": kind}
        P.update_fresh(slug, _w)
    except Exception as e:
        import traceback
        print(f"[FW の直し] {slug} ビート {n}: 流せませんでした（{str(e)[:160]}）\n" + traceback.format_exc(limit=-3), flush=True)
        _give_up(f"FW の段が流せなかった（{str(e)[:120]}）")


def _fw_review_async(slug, cid, ver, can_retry):
    """フレームワークの審査の段（Q）を版 ver（1 始まり）に裏でかけ、判定を書く。作り直すときは先にプロンプトの点検の段（QF）で生成プロンプトを確かめる。
    審査の段が動かなかったときは、全自動の周がもう 1 回流す（2 回だめなら未確認。一般のアシストには回さない）"""
    key = (slug, cid, ver)
    if key in _fw_q_busy:
        return
    _fw_q_busy.add(key)
    threading.Thread(target=_fw_review_run, args=(slug, cid, ver, can_retry), daemon=True).start()


def _fw_review_run(slug, cid, ver, can_retry):
    """_fw_review_async の中身（試験はこれをその場で呼ぶ）"""
    from . import video as V
    try:
        pj = P.load(slug)
        c = next(x for x in pj.get("cuts") or [] if x.get("id") == cid)
        d = FW.of(pj)
        r = FW.run_review(pj, c["n"], ver - 1, d)
        dec = r["decision"]
        v = {"result": "ok", "grade": "usable", "ver": ver, "reason": "審査：" + dec["reason"], "at": P.now_iso(), "fw": "Q"}
        if dec.get("human"):
            v["human"] = True                                           # 作り直さず人の審査に回した版（review.keys の action human）
        if dec["result"] == "trim":
            try:
                newk = V.trim_head_at(pj, c["n"], ver, dec["trim_at"])
                v.update(ver=newk, reason=f"審査：頭の素材を切り落とした（v{ver} の頭 {float(dec['trim_at']):.2f} 秒）")
            except (ValueError, FileNotFoundError) as e:
                dec = {"result": "retry", "reason": f"頭に素材がそのまま出る（切り落とせない：{e}）", "keys": ["head_asset"]}
        if dec["result"] == "retry":
            v.update(result="retry", grade=None, reason="審査：" + dec["reason"])
            retry_keys = [k for k in dec.get("keys") or [] if k in FW.retry_keys(d)]   # 作り直す項目は FW の review.keys（書かなければ今の 4 項目）
            if can_retry and retry_keys:
                try:
                    fx = FW.run_fix(P.load(slug), c["n"], r["items"], d)
                except Exception as e:                                   # 点検の答えが読めない：文は変えずに作り直す（審査の判定は捨てない）
                    print(f"[審査の段] {slug} {cid} v{ver}: プロンプトの点検が読めませんでした（{str(e)[:120]}）→ 同じ文で作り直す", flush=True)
                    fx = {"changed": False}
                if fx["changed"]:
                    def _w(pj, body=fx["body"]):
                        cc = next((x for x in pj.get("cuts") or [] if x.get("id") == cid), None)
                        if cc is not None:
                            cc["prompt_en"], cc["prompt_en_stale"] = body, False
                    P.update_fresh(slug, _w)
                    v["reason"] += "・生成プロンプトを書き直した"
                else:
                    v["reason"] += "・生成プロンプトはそのまま"
        _fw_put_verdict(slug, cid, v)
    except Exception as e:
        import traceback
        print(f"[審査の段] {slug} {cid} v{ver}: 流せませんでした（{str(e)[:160]}）\n" + traceback.format_exc(limit=-3), flush=True)   # どこで落ちたかを残す（float(None) で落ちたとき場所が分からなかった）
        why = str(e)[:60]                                                # 中の関数からは e でなくこれを読む（except を出ると e は消える）
        def _back(pj):
            st = _u_state(pj, cid)
            if st is not None and st.get("status") == "reviewing":
                st.update(sent_at=None, fw_q_failed=True)
                st.pop("fw_q", None)
                n = next((x["n"] for x in pj.get("cuts") or [] if x.get("id") == cid), "?")
                _u_log(pj["unattended"], f"ビート {n}: 審査の段が流せなかった（{why}）")
        P.update_fresh(slug, _back)
    finally:
        _fw_q_busy.discard((slug, cid, ver))


def _queue_sig():
    """順番待ちの要約のうち、画面の表示に関わる部分だけの印（経過秒は含めない）"""
    try:
        o = queue_overview()
    except Exception:
        return "?"
    core = [o.get("counts"), o.get("positions"), [(j.get("slug"), j.get("n"), j.get("entry"), j.get("stage")) for j in o.get("jobs") or []]]
    return hashlib.sha1(json.dumps(core, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


SENT_FIELDS = ("prompt_sent", "prompt_expanded")
_FOCUS = threading.local()                                             # 画面が今開いている話（要求の見出し X-Motto-Ep。無ければ全部の話を軽くする）
LIGHT_TEXT = ("prompt_en", "prompt_ja")                                # ほかの話のビートでは「あるか」だけ分かればよい長い文（あれば "…" にする）
LIGHT_DROP = ("plan", "action_en", "blocking_en", "camera_en", "camera_extra_en", "acting", "extra_ja", "negative_en", "staging_en")
LIGHT_VER_KEEP = ("path", "duration", "stars", "by", "created_at", "model", "entry_id", "fix")   # 版はこれだけ（通しで見る・★・由来の表示に要る分）


def _lighten_cut(c):
    """開いていない話のビート：長い文は「あり」の印、演出表などは外し、版は最低限（送る量を減らす）"""
    c = dict(c)
    for k in LIGHT_TEXT:
        if (c.get(k) or "").strip():
            c[k] = "…"
    for k in LIGHT_DROP:
        if k in c:
            c[k] = {} if k == "plan" else ""
    v = c.get("video") or {}
    c["video"] = dict(v, versions=[{k: ver.get(k) for k in LIGHT_VER_KEEP if k in ver} for ver in v.get("versions") or []])
    c["_light"] = True
    return c


def _light_project(pj, focus=None):
    """画面に送る作品から、版ごとの「送った全文」を外した写し（全文は「送った文」を開いたときに /sent で取る）。
    大きな作品では中身の半分以上が送った全文になり、変更のたびに丸ごと取り直すと読み込みが追いつかないため"""
    out = dict(pj)
    cuts = []
    for c in pj.get("cuts") or []:
        v = c.get("video") or {}
        vs = v.get("versions") or []
        if any(k in ver for ver in vs for k in SENT_FIELDS):
            v = dict(v, versions=[{**{k: x for k, x in ver.items() if k not in SENT_FIELDS}, "has_sent": bool(ver.get("prompt_sent")), "has_expanded": bool(ver.get("prompt_expanded"))} for ver in vs])
            c = dict(c, video=v)
        cuts.append(c if focus and (focus == "*" or c.get("episode") == focus) else _lighten_cut(c))   # '*'＝Film Studio のキャンバス（全部のビート）
    out["cuts"] = cuts
    return out


def video_model_table():
    """画面に出す動画生成モデルの一覧。画面はモデルの key を決め打ちしないので、名前・1 秒の額・依頼文の種類・最長秒数をここで全部渡す"""
    from . import pricing as PR
    rows = []
    for r in M.model_table():
        m = M.VIDEO_MODELS[r["key"]]
        res = r["resolutions"][0] if r["resolutions"] else None
        rows.append(dict(r, name=r["name_ja"], per_sec=round(PR.video_per_sec(m, res), 4) if res else 0.0,
                         engine=FW.engine_for({"video_model": m.key})))
    return rows


def project_view(slug):
    pj = P.load(slug)
    if FS.is_film(pj) and FS.needs_sync(pj) and not P.is_read_only():   # 見るだけ（管理者の覗き見）では保存しない                              # Film Studio：素材・ビート・版が増えたら札を足す（アシストが書いた分も）
        pj = P.update_fresh(slug, FS.sync)
    job = J.latest_for(slug)
    script = P.paths(pj)["script"]
    focus = getattr(_FOCUS, "ep", None) or (_short_ep(pj) if P.is_short(pj) else None)   # Shot は話を押していなくても、画面が見る話のビートは中身を全部送る（小説とプロンプトのタブ）
    return {
        "project": _light_project(pj, focus),
        **_derived(slug, pj),
        "reviews": (lambda nm: [dict(r, by_name=nm.get(r.get("by")) or r.get("by") or "", org_name=AUTH.team_name(r.get("org")) if r.get("org") else "") for r in pj.get("reviews") or []])(AUTH.user_names() if pj.get("reviews") else {}),
        "access": {"owner": pj.get("owner"), "team": pj.get("team"), "team_name": AUTH.team_name(pj.get("team")),
                   "org": pj.get("org"), "org_name": AUTH.team_name(pj.get("org")) if pj.get("org") else "",
                   "shares": [dict(x, name=AUTH.team_name(x["org"])) for x in AUTH.shares_of(pj)],
                   "role": "owner" if (AUTH.current() or {}).get("id") == pj.get("owner") or not AUTH.enabled() else AUTH.share_role(pj, AUTH.current()) or "view",
                   "can_review": AUTH.can_review(pj, AUTH.current()),
                   "auth": AUTH.enabled(), "can_own": AUTH.can_own(pj, AUTH.current()), "can_edit": AUTH.can_edit(pj, AUTH.current()),
                   "peek": AUTH.is_peeking(pj, AUTH.current()) or (AUTH.enabled() and not AUTH.can_edit(pj, AUTH.current()))},   # 見るだけ（管理者の覗き見・審査で共有された人）        # peek＝管理者が他人の非公開作品を見るだけ（画面は閲覧のみにする）
        "viewers": _viewers(slug),                                     # 今この作品を開いている人（組織向け）
        "unattended": _unattended_summary(pj),
        "short": _short_view(pj),                                      # Motto Studio Shot の進み具合と残り時間
        "autopilot": _autopilot_summary(pj),                           # 全自動で動画まで                         # 全ビート一括動画生成の状態（時刻を含めない。画面の snapshot 用）
        "camera_catalog": CAM.catalog(),
        "catalog": presets.catalog(),
        "models": video_model_table(), "image_models": M.image_model_table(),
        "job": job.to_dict() if job else None,
        "video_jobs": [j.to_dict(tail=8) for j in _video_jobs(slug)],   # 動いている動画ジョブ（ビートごとに別々に動ける）
        "busy": bool(_blocking_job(slug)),
        "voice_making": bool(_voice_job(slug)),                          # 声の見本を AI で作っている途中（人物カードのボタンを止める）
        "generating": [a["id"] for k in P.ASSET_KINDS for a in pj["assets"].get(k, []) if a.get("status") == "running"],
        "longform": LF.overview(pj) if P.is_longform(pj) else None,      # 長編の全体図（章カード・香盤表・残り）
        "film": {"presets": FS.presets(), "image_engines": FS.image_engines()} if FS.is_film(pj) else None,   # Film Studio
        "routing": {"ok": _admin_ok(AUTH.current())},                 # ビートごとの動画モデルの振り分け（管理者だけ切り替え・承認）
        "assets_job": (lambda j: j.to_dict(tail=0) if j else None)(_assets_batch_job(slug)),   # まとめて作るの進み具合と中止
        "assist_busy": bool(A.running(slug)),
        "quota": quota_for(AUTH.current()),                              # v2：今月の上限（上限があるユーザーだけ）
        "key": F.key_status(),
        "thumb_gen": TH.gen_state(pj),                                     # サムネイルを今作れるか・どこで作るか
        "image_gen": images.gen_state(pj),                                 # 画像を自動で作れるか（止めているときはボタンを押せなくする）
        "queue": queue_public(queue_overview(), AUTH.current()),       # 動画の順番待ちと生成中の本数（全作品。5 秒キャッシュ。一般ユーザーは自分の見られる作品だけ）
        "script_md": script.read_text(encoding="utf-8") if script.exists() else None,
    }


_presence = {}                            # slug → {uid: (name, 最後に見た時刻)}。画面が 2 秒ごとに取る project_view で更新
PRESENCE_SEC = 12


def _touch_presence(slug, user):
    if not user:
        return
    d = _presence.setdefault(slug, {})
    d[user["id"]] = (user.get("name") or user["id"], time.time())


def _viewers(slug):
    now = time.time()
    d = _presence.get(slug) or {}
    for uid in [k for k, (_, t) in d.items() if now - t > PRESENCE_SEC]:
        d.pop(uid, None)
    return [{"id": uid, "name": nm} for uid, (nm, _) in sorted(d.items())]


def _log(slug, action, detail="", source="画面"):
    """変更の履歴（誰が・いつ・何を）。画面からの操作は今のリクエストの人"""
    P.log_activity(slug, action, detail, user=AUTH.current(), source=source)


def _describe_edit(action, d, pj):
    """画面の編集操作を履歴の (action, detail) にする"""
    op = d.get("op") or ""
    n = d.get("n")
    lab = (lambda: P.beat_label(pj, int(n)) if n is not None else "")
    if action == "":
        return ("作品を編集した", P.describe_patch(d))
    if action == "/swap":
        return ("参照を入れ替えた", f"{lab()}: {d.get('old')} → {d.get('new')}")
    if action == "/select":
        return ("採用する版を変えた", f"{lab()} {d.get('kind')} v{int(d.get('idx', 0)) + 1}")
    if action == "/video_pending":
        return ("生成キューを" + ("中止した" if op == "cancel" else "消した"), f"{lab()} {d.get('id')}")
    if action == "/assets/add":
        return ("素材を追加した", f"{d.get('kind')} {d.get('id')}（{d.get('name_ja') or ''}）")
    if action == "/assets/delete":
        return ("素材を削除した", str(d.get("id")))
    if action == "/assets/looks":
        return ("人物の外見を" + {"add": "追加した", "delete": "削除した", "main": "メインにした"}.get(op, "変えた"), f"{d.get('id')} {d.get('look') or ''}")
    if action == "/assets/primary":
        return ("代表画像を変えた", f"{d.get('id')} #{int(d.get('idx', 0)) + 1}")
    if action == "/assets/remove_image":
        return ("素材の画像を削除した", f"{d.get('id')} #{int(d.get('idx', 0)) + 1}")
    if action == "/assets/ref":
        return ("参照画像を" + ("付けた" if d.get("on", True) else "外した"), f"{d.get('id')} #{int(d.get('idx', 0)) + 1}")
    if action == "/mark_dirty":
        return ("要更新の印を付けた", lab())
    if action == "/cuts":
        return ("ビートを" + {"insert": "追加した", "delete": "削除した", "move": "動かした"}.get(op, "変えた"), lab())
    if action == "/episodes":
        return ({"add": "話を追加した", "delete": "話を削除した", "insert_beat": "ビートを追加した", "delete_beat": "ビートを削除した",
                 "reset_refs": "参照を全ビート戻した", "sync_cuts": "脚本からビートを更新した", "split_scenes": "場面ごとに分けた"}.get(op, "脚本を操作した"), f"{d.get('id') or ''} {lab()}".strip())
    return ("操作した", action)


SAFE_STEPS = ("assets", "video", "thumbnail", "thumbnail_badge", "work_info", "canvas_gen_image", "canvas_storyboard", "canvas_export")   # 最新の project.json に自分の変更だけを写して保存するジョブ（画面の編集・アシストと同時に動ける）


def _video_jobs(slug):
    """その作品で動いている動画ジョブ（担当ビート付き）"""
    with J._lock:
        return [j for j in J._jobs.values() if j.slug == slug and j.status == "running" and j.step == "video"]


def _blocking_job(slug):
    """編集を止めるべきジョブ（素材と動画の生成は差分で保存するので止めない）"""
    with J._lock:
        for j in J._jobs.values():
            if j.slug == slug and j.status == "running" and j.step not in SAFE_STEPS:
                return j
    return None


_queue_cache = {"at": 0, "value": None}
_queue_lock = threading.Lock()                 # 作り直すのは 1 人だけ（全員で同時に全作品を読み直すと CPU を取り合う）
_queue_rows_cache = {}                         # slug → (project.json の印, 要約に要る部分)


def queue_overview(refresh=False):
    """動画の順番待ちの要約（全作品）：生成先に出している本数・まだ送っていない順番待ち（送る順）・直近の実績。5 秒キャッシュ"""
    if not refresh and time.time() - _queue_cache["at"] < 5 and _queue_cache["value"] is not None:
        return _queue_cache["value"]
    if not _queue_lock.acquire(blocking=_queue_cache["value"] is None):
        return _queue_cache["value"]                                   # 誰かが作り直し中なら前の値を返す
    try:
        return _queue_overview()
    finally:
        _queue_lock.release()


def _queue_rows(slug):
    """作品 1 本の、順番待ち・送信済みのキューと、一括・全自動・直しの状態だけ（見回りと順番待ちの要約で使う。project.json が変わらなければ読み直さない）"""
    stamp = P._stamp(P.project_path(slug))
    c = _queue_rows_cache.get(slug)
    if c and c[0] == stamp:
        return c[1]
    pj = P.load(slug)
    pend, vers = [], []
    for cut in pj.get("cuts", []):
        v = cut.get("video") or {}
        for e in v.get("pending", []):
            if e.get("status") in (video.LOCAL_WAIT, "submitted"):
                pend.append((cut["n"], P.beat_label(pj, cut["n"]), e))
        vers += [ver for ver in v.get("versions", []) if ver.get("gen_seconds") is not None or ver.get("wait_seconds") is not None]
    val = {"title_ja": pj.get("title_ja") or slug, "pending": pend, "versions": vers[-20:],
           "unattended": pj.get("unattended"), "autopilot": pj.get("autopilot"), "short_fix": pj.get("short_fix"),
           "short_fix_queued": bool(pj.get("short_fix_queue"))}   # 一括・全自動・直しの見回りが「動いているか・待っているか」を見るだけに使う
    _queue_rows_cache[slug] = (stamp, val)
    return val


def _queue_overview():
    import statistics
    jobs, waits, gens, last_done = [], [], [], None
    t0 = time.time()
    wrows, labels = [], {}
    slugs = sorted(d.name for d in P.PROJECTS_DIR.iterdir() if not d.name.startswith("_") and (d / "project.json").exists()) if P.PROJECTS_DIR.exists() else []
    for slug in slugs:
        try:
            rows = _queue_rows(slug)
        except Exception:
            continue
        title = rows["title_ja"]
        watched = J.running_entries(slug)
        for n, label, e in rows["pending"]:
            labels[e["id"]] = label
            if e.get("status") == video.LOCAL_WAIT:
                if not (e.get("dispatched_at") and t0 - float(e["dispatched_at"]) < DISPATCH_STALE_SEC):
                    wrows.append(_queue_row(e, slug, n, title))
                continue
            prog = e.get("progress") or {}
            started = prog.get("started_at")
            jobs.append({"slug": slug, "title_ja": title, "n": n, "label": label, "entry": e["id"], "by": e.get("by"), "seconds": e.get("seconds"),
                         "batch": bool(e.get("batch")), "model": e.get("model"), "stage": prog.get("stage"), "position": prog.get("position"),
                         "submitted_at": e.get("submitted_at"), "elapsed": int(t0 - started) if started else None,
                         "polling": e["id"] in watched})                     # このキューを見張る動画ジョブが動いているか
        for ver in rows["versions"]:
            if ver.get("wait_seconds") is not None:
                waits.append(ver["wait_seconds"])
            if ver.get("gen_seconds") is not None:
                gens.append(ver["gen_seconds"])
            if ver.get("created_at") and (last_done is None or ver["created_at"] > last_done):
                last_done = ver["created_at"]
    wrows = _order_rows(wrows)                                        # まだ送っていない分を送る順に：優先（1 ビートだけ）→ 非優先（一括、作品ごとに交代）
    names = {}
    try:
        names = AUTH.user_names()
    except Exception:
        pass
    for j in jobs:
        j["by_name"] = names.get(j.get("by") or "", j.get("by") or "")
    counts = {"running": len(jobs), "local": len(wrows), "local_prio": sum(1 for r in wrows if not r[7]), "local_batch": sum(1 for r in wrows if r[7])}
    stats = {"wait_median": int(statistics.median(waits[-10:])) if waits else None, "gen_median": int(statistics.median(gens[-10:])) if gens else None,
             "samples": len(gens), "last_done": last_done}
    val = {"configured": True, "computed_at": t0, "jobs": jobs, "counts": counts, "stats": stats, "inflight": len(jobs),
           "local_waiting": [{"slug": r[1], "title_ja": r[5], "n": r[2], "label": labels.get(r[3]), "entry": r[3], "pos": i + 1, "queued_at": r[0],
                              "by_name": names.get(r[4] or "", r[4] or ""), "priority": r[6], "batch": r[7]} for i, r in enumerate(wrows)],
           "positions": {r[3]: i + 1 for i, r in enumerate(wrows)}, "max_total": video_parallel(), "local_max": LOCAL_QUEUE_MAX}
    _queue_cache.update(at=time.time(), value=val)
    return val


AUTO_WATCH_SEC = 20                       # 送信済みビートの見張りを自動で再開する間隔（秒）


def resume_orphan_watches():
    """送信済み（submitted）なのに、このサーバーに見張るジョブが無いビートを、再送せずに見張り直す。
    コマンドから生成した／生成を中止した／サーバーを再起動した、のどれでも自動で結果を追う。
    どのバックエンドも request_id の頭で poll 先が決まるので同じ扱い。本番モードだけ（mock の request_id は追えない）"""
    if F.MODE != "real":
        return []
    started = []
    for pr in P.list_projects():
        if pr.get("error"):
            continue
        slug = pr["slug"]
        if _blocking_job(slug):                                   # 絵コンテなど丸ごと保存するジョブの間は触らない（終わってから）
            continue
        watched = J.running_entries(slug)
        try:
            rows = _queue_rows(slug)
        except Exception:
            continue
        ids, ns = [], []
        for n, _, e in rows["pending"]:
            rid = str(e.get("request_id") or "")
            if e.get("status") == "submitted" and rid and not rid.startswith(("mock-", "dry-")) and e["id"] not in watched:   # 疑似サーバーが送った id は本物の poll 先が無い（見張らない）
                ids.append(e["id"])
                if n not in ns:
                    ns.append(n)
        if not ids:
            continue
        try:
            J.start(slug, "video", "送信済みの動画を見張る（再送しない）",
                    lambda j, slug=slug, ids=ids: video.generate(P.load(slug), resume_ids=set(ids), only_resume=True, yes=True, report=j.report, cancel=j.cancelled,
                                                                on_own=lambda own, j=j: setattr(j, "entries", set(own))), exclusive=False, cuts=ns)
            started.append((slug, ns))
            print(f"[見張り再開] {slug}: ビート {', '.join(map(str, ns))} のキュー {', '.join(ids)}（再送しない）", flush=True)
        except RuntimeError:
            pass
    return started


STALE_ASSET_ERROR = "生成の途中で止まりました（サーバーの再起動など）。もう一度作るか、画像を取り込んでください"


def clear_stale_assets():
    """起動したときに「生成中」のまま残った素材の印を「失敗」に戻す。起動直後はこのサーバーに素材のジョブが 1 つも無いので、残っている印は前のサーバーが途中で止まったもの。
    残すとカードの再生・ローカルアップロードが押せず、まとめて作るの対象からも外れたままになる（止まった札が何日も押せなかった）"""
    fixed = []
    for pr in P.list_projects():
        if pr.get("error"):
            continue
        slug = pr["slug"]
        try:
            stuck = [aid for aid, (_, a) in P.all_assets(P.load(slug)).items() if a.get("status") == "running"]
        except Exception:
            continue
        if not stuck:
            continue

        def f(pj, stuck=stuck):
            for aid in stuck:
                a = P.all_assets(pj).get(aid, (None, {}))[1]
                if a.get("status") == "running":
                    a["status"], a["error"] = "failed", STALE_ASSET_ERROR
                    a.pop("progress", None)
        P.update_fresh(slug, f)
        fixed.append((slug, stuck))
        print(f"[素材の片付け] {slug}: {', '.join(stuck)} の「生成中」を失敗に戻した（前のサーバーで途中で止まった分）", flush=True)
    return fixed


def clear_stale_dispatch():
    """起動したときに、順番待ち（waiting）に残った「送り出し中」の印（dispatched_at）を外す。起動直後はこのサーバーに送り出しの作業が 1 つも無いので、
    残っている印は前のサーバーが送る途中で止まった分（残すと「送り出し中」と思い込んで 15 分（DISPATCH_STALE_SEC）送り直さず、空きにも数えて送り出しが止まる）"""
    fixed = []
    for pr in P.list_projects():
        if pr.get("error"):
            continue
        slug = pr["slug"]
        try:
            stuck = [e["id"] for c in P.load(slug).get("cuts", []) for e in (c.get("video") or {}).get("pending", []) if e.get("status") == video.LOCAL_WAIT and e.get("dispatched_at")]
        except Exception:
            continue
        if not stuck:
            continue

        def f(pj):
            for c in pj.get("cuts", []):
                for e in (c.get("video") or {}).get("pending", []):
                    if e.get("status") == video.LOCAL_WAIT:
                        e.pop("dispatched_at", None)
        P.update_fresh(slug, f)
        fixed.append((slug, stuck))
        print(f"[順番待ちの片付け] {slug}: 送り出し中のまま残った {len(stuck)} 本を順番待ちに戻した（前のサーバーで送る途中で止まった分）", flush=True)
    return fixed


VOICE_JOB = "声の見本を作る"                                       # 声の見本を AI で作るジョブの名前の頭（画面の 1 人分・全自動のまとめて）


def _voice_job(slug):
    return next((j for j in list(J._jobs.values()) if j.slug == slug and j.status == "running" and j.label.startswith(VOICE_JOB)), None)


def _assets_batch_job(slug):
    """「画像の無い素材をまとめて作る」の動いているジョブ（画面の進み具合と中止ボタン用）"""
    return next((j for j in list(J._jobs.values()) if j.slug == slug and j.status == "running" and j.step == "assets" and j.label == "素材を生成"), None)


REVIEW_MAX_AGE = 1800                    # 30 分たっても判定が来なければ「未確認」で先へ進む（一括生成の版の確認）
# 自動確認（settings.auto_review。版ができるたびにアシストに確認を頼む）は廃止（使われていなかった。確認は「一括生成」の中だけ）。データ項目は残す


def _start_video_job(slug, cuts, force=False, on_own_extra=None, user=None, batch=False, waiting_ids=None, model_key=None):
    user = user or AUTH.current()
    """ビート指定の動画ジョブを起動する（画面の「生成をキューに追加」と全ビート一括動画生成の共通経路）。on_own_extra(own) は担当キュー id が決まったときに呼ぶ"""
    def _own(own, j):
        j.entries = set(own)
        if on_own_extra:
            try:
                on_own_extra(set(own))
            except Exception as e:
                print(f"[一括] {slug}: キュー id の記録に失敗（{e}）", flush=True)
    fn = lambda j: video.generate(P.load(slug), cuts=cuts, force=force, yes=True, report=j.report, cancel=j.cancelled, batch=batch, waiting_ids=waiting_ids,
                                  on_own=lambda own, j=j: _own(own, j), model_key=model_key)   # model_key＝ビートで別のモデルを指定したとき
    label = "動画を生成（ビート " + ", ".join(map(str, cuts)) + "）"
    return J.start(slug, "video", label, fn, exclusive=False, cuts=cuts, user=user)


# ----------------------------------------------------------------------
# 全ビート一括動画生成（夜のうちに全部作れるように）：対象ビートを順に生成 → 版ができたらアシストが確認 → 直して作り直し（上限あり）→ 最後にまとめ
# 状態は project["unattended"]（再起動しても続く）。書き込みは P.update_fresh で unattended だけ触る（生成の書き込みと衝突しない）
# ----------------------------------------------------------------------

AUTO_WIDE_MAX = 2                                                 # 「頭が引き」を確認せずに作り直すのは 1 ビート 2 回まで（3 回目からはいつもの確認へ）
AUTO_SPLIT_MAX = 2                                                  # 画面が割れた版を自動で作り直す回数
U_ACTIVE = ("waiting", "generating", "reviewing", "fixing")     # まだ終わっていない状態
NET_RETRY_RE = re.compile(r"届きません|timed out|Connection|urlopen error|接続|HTTP 50[234]|HTTP 429|rate limit|too many requests", re.I)   # 生成先の一時的な不通・混雑（作り直しの回数に数えない）
BOOT_AT = time.time()                                             # このサーバーが起動した時刻（これより前に始めた生成ジョブは、再起動・電源オフで消えている）
DUP_WINDOW_SEC = 60                       # 同じビート・同じ本文の追加は 60 秒以内なら重複とみなす（二度押し対策）
LOCAL_QUEUE_MAX = 500                     # 順番待ちの上限（全作品）。受け取りすぎて生成先をあふれさせない
VIDEO_PARALLEL_DEFAULT = 4                # 同時に生成先へ出しておく本数の既定（設定 video.parallel・環境変数 MOTTO_VIDEO_PARALLEL で変えられる）
DISPATCH_STALE_SEC = 900                  # 送り出したのに 15 分たっても送信済みにならない要素は、順番待ちに戻して送り直す
_dispatch_lock = threading.Lock()
_dispatch_again = threading.Event()       # 送り出しの最中にもう一度呼ばれた印（終わったらもう 1 周する。取りこぼさない）
_last_served = {}                         # 作品 → 一括の分を最後に送り出した時刻（非優先の段で作品ごとに 1 本ずつ交代するため）


BATCH_VERSIONS_MAX = 30                       # 1 ビートで作る本数の上限


def batch_versions(pj):
    """一括生成で 1 ビートに作る本数（settings.batch_versions。確認しない設定のときだけ効く。それ以外は 1）"""
    if review_scope(pj) != "off":
        return 1
    try:
        return max(1, min(BATCH_VERSIONS_MAX, int((pj.get("settings") or {}).get("batch_versions") or 1)))
    except (TypeError, ValueError):
        return 1


def review_scope(pj):
    """版の確認の範囲（settings.review_scope。既定 full）。lite＝映る人・崩れ・セリフだけ、off＝確認しない"""
    v = (pj.get("settings") or {}).get("review_scope")
    return v if v in ("lite", "off") else "full"


def video_parallel():
    """全作品で同時に生成先へ出しておく本数の上限。設定 video.parallel → 環境変数 MOTTO_VIDEO_PARALLEL → 既定 4。
    生成先（APIRouter・自前の推論サーバー）の同時実行の枠を超えて送ると、向こうで待たされるか断られるので、こちらで順番に送る"""
    from . import config as C
    v = None
    if "video.parallel" in getattr(C, "DEFS", {}):
        try:
            v = C.get("video.parallel")
        except Exception:
            v = None
    if v in (None, ""):
        v = os.environ.get("MOTTO_VIDEO_PARALLEL", "").strip() or VIDEO_PARALLEL_DEFAULT
    try:
        return max(1, int(v))
    except (TypeError, ValueError):
        return VIDEO_PARALLEL_DEFAULT


def _local_queue_scan():
    """全作品の 順番待ち（waiting）と 生成先に出している本数 を集める。返り値 (rows, inflight)
    rows＝[(queued_at, slug, n, entry_id, by, title, priority, batch)] を送る順（_order_rows）。送り出し中（dispatched_at が新しい）の要素は rows に入れず inflight に数える"""
    rows, inflight, now = [], 0, time.time()
    for pr in P.list_projects():
        if pr.get("error"):
            continue
        try:
            pend = _queue_rows(pr["slug"])["pending"]
        except Exception:
            continue
        for n, _, e in pend:
            st = e.get("status")
            if st == "submitted":
                inflight += 1
            elif st == video.LOCAL_WAIT:
                if e.get("dispatched_at") and now - float(e["dispatched_at"]) < DISPATCH_STALE_SEC:
                    inflight += 1                                      # 送り出し済み（送信中）
                else:
                    rows.append(_queue_row(e, pr["slug"], n, pr.get("title_ja") or pr["slug"]))
    return _order_rows(rows), inflight


def _queue_row(e, slug, n, title):
    return (float(e.get("queued_at") or 0), slug, n, e["id"], e.get("by"), title, int(e.get("priority") or 0), bool(e.get("batch")))


def _queue_order(r):
    """優先の段の並び：管理者の割り込み（priority 1）が先、同じ優先度なら古い順"""
    return (-int(r[6] if len(r) > 6 else 0), r[0])


def _order_rows(rows):
    """送る順（2 段の順番待ち）。
    優先＝「1 ビートだけ作る」（batch なし）：管理者 → 古い順。非優先＝「一括生成」（batch）：優先が空のときだけ。
    非優先の中は作品ごとに 1 本ずつ交代（最後に送り出した時刻が古い作品から。先に始めた人の 30 ビートが後の人を止めない）"""
    prio = sorted([r for r in rows if not (len(r) > 7 and r[7])], key=_queue_order)
    groups = {}
    for r in sorted([r for r in rows if len(r) > 7 and r[7]], key=lambda r: r[0]):
        groups.setdefault(r[1], []).append(r)
    served = {slug: _last_served.get(slug, 0.0) for slug in groups}
    out = []
    while groups:
        slug = min(groups, key=lambda s: (served[s], groups[s][0][0]))   # いちばん長く送っていない作品（同じなら古い依頼）
        out.append(groups[slug].pop(0))
        served[slug] = max(served.values()) + 1e-6 if served else 0.0   # 並べる上では「今送った」とみなして後ろへ回す
        if not groups[slug]:
            del groups[slug]
    return prio + out


def local_queue_positions():
    """順番待ちの id → 何番目か（画面の表示用）"""
    rows, _ = _local_queue_scan()
    return {r[3]: i + 1 for i, r in enumerate(rows)}


def kick_dispatch():
    """すぐ送り出しを試す（別スレッド）。1 本が終わった瞬間（video の見張りから）と、順番待ちに入れた直後に呼ぶ"""
    threading.Thread(target=_dispatch_tick, daemon=True, name="dispatch").start()


def _dispatch_tick():
    """順番待ちから、空き（video_parallel() − 生成先に出している本数）の分だけ送る順に送り出す。
    20 秒ごと（_auto_watch_loop）・キューに入れた直後・1 本が終わった直後（kick_dispatch）"""
    if not _dispatch_lock.acquire(blocking=False):
        _dispatch_again.set()                                          # 送り出しの最中：終わったらもう 1 周してもらう
        return
    try:
        while True:
            _dispatch_again.clear()
            _dispatch_once()
            if not _dispatch_again.is_set():
                break
    finally:
        _dispatch_lock.release()


def _dispatch_once():
    rows, inflight = _local_queue_scan()
    if not rows:
        return
    room = video_parallel() - inflight
    if room <= 0 and not (len(rows[0]) > 7 and rows[0][7]):
        _preempt_batch()                                               # 先頭が優先の 1 本で空きが無い：まだ始まっていない一括の 1 本を順番待ちに戻してもらう
    for r in rows[:max(0, room)]:
        _, slug, n, eid, by = r[:5]

        def mark(pj, eid=eid):
            for c in pj["cuts"]:
                for e in (c.get("video") or {}).get("pending", []):
                    if e["id"] == eid and e.get("status") == video.LOCAL_WAIT:
                        e["dispatched_at"] = time.time()
                        return
        try:
            P.update_fresh(slug, mark)
            if len(r) > 7 and r[7]:
                _last_served[slug] = time.time()
            _start_video_job(slug, [n], waiting_ids={eid}, user=by)
            print(f"[順番待ち] {time.strftime('%H:%M:%S')} {slug} ビート {n} を送る（{'非優先・一括' if len(r) > 7 and r[7] else '優先'}）", flush=True)
        except Exception as e:
            print(f"[順番待ち] {slug} ビート {n}: 送り出せませんでした（{e}）", flush=True)
    _queue_cache["at"] = 0


def _preempt_batch():
    """生成先でまだ始まっていない一括の 1 本に「順番待ちに戻す」の印を付ける。見張り（video._poll_all）が生成先で取り消し、
    取り消せたら同じ id のまま順番待ちに戻す（始まっていたら印を外してそのまま作る）。空いた枠に優先の 1 本が入る"""
    for pr in P.list_projects():
        if pr.get("error"):
            continue
        try:
            pend = _queue_rows(pr["slug"])["pending"]
        except Exception:
            continue
        for n, _, e in pend:
            if (e.get("status") == "submitted" and e.get("batch") and "requeue_requested" not in e
                    and (e.get("progress") or {}).get("stage") in ("queued", "submitted")):
                def mark(pj, eid=e["id"]):
                    for c in pj["cuts"]:
                        for x in (c.get("video") or {}).get("pending", []):
                            if x["id"] == eid and x.get("status") == "submitted":
                                x["requeue_requested"] = True
                P.update_fresh(pr["slug"], mark)
                print(f"[順番待ち] 優先の 1 本のため、{pr['slug']} ビート {n} の待機を順番待ちに戻します", flush=True)
                return True
    return False


video.ON_SLOT_FREE = kick_dispatch                                    # 1 本が終わったら（完成・失敗・中止）すぐ次を送る（20 秒周期のすき間をなくす）


def enqueue_video(pj, cuts):
    """画面の「生成をキューに追加」：順番待ちに入れて、すぐ 1 回送り出しを試す。返り値は (キュー id, 重複で足さなかったビート)。
    ビートで別の動画モデルを指定していれば、そのモデルで入れる"""
    rows, _ = _local_queue_scan()
    if len(rows) + len(cuts) > LOCAL_QUEUE_MAX:
        raise ValueError(f"順番待ちは全員合わせて {LOCAL_QUEUE_MAX} 本までです（今 {len(rows)} 本）。減ってから追加してください")
    now = time.time()
    dup = []                                                           # 反応が鈍くてもう一回押した二重送信を防ぐ：同じビート・同じ本文が 60 秒以内に入っていれば足さない
    for n in list(cuts):
        c = P.get_cut(pj, n)
        sig = P.prompt_sig(c)
        for e in (c.get("video") or {}).get("pending", []):
            if e.get("status") in (video.LOCAL_WAIT, "submitted") and e.get("src_sig") == sig:
                t0 = e.get("queued_at") or 0
                if not t0 and e.get("submitted_at"):
                    try:
                        t0 = time.mktime(time.strptime(str(e["submitted_at"])[:19], "%Y-%m-%dT%H:%M:%S"))
                    except Exception:
                        t0 = 0
                if now - float(t0) < DUP_WINDOW_SEC:
                    dup.append(n)
                    break
    cuts = [n for n in cuts if n not in dup]
    me = AUTH.current() or {}
    prio = 1 if (me.get("admin") and AUTH.enabled()) else 0            # 管理者の依頼は順番待ちの先頭に割り込む
    ids = []
    for key, ns in _split_by_model(pj, cuts).items():
        ids += video.enqueue_local(pj, ns, M.VIDEO_MODELS[key], priority=prio)
    _queue_cache["at"] = 0                                             # 次の画面の読み込みで順番待ちの数をすぐ反映する（5 秒キャッシュを飛ばす）
    if ids:
        kick_dispatch()
    return ids, dup


U_JA = {"waiting": "待ち", "generating": "生成中", "reviewing": "確認待ち", "fixing": "修正待ち", "ok": "OK", "gave_up": "あきらめ", "unreviewed": "未確認"}
GRADE_JA = {"good": "良い", "usable": "使える", "unchecked": "確認なし"}   # 判定の段階（自動でも完成度を上げるため、使える版は採用したまま、上限まで良い版を探す）
THROUGH_MAX_AGE = 1800                    # 通し確認の返事を待つ上限（秒）


def _u_result_ja(st):
    """結果表の「結果」欄：OK には段階（良い／使える）を添える"""
    base = U_JA.get(st.get("status"), st.get("status"))
    best = st.get("best") or {}
    if st.get("status") == "ok" and best.get("grade"):
        return f"{base}（{GRADE_JA.get(best['grade'], best['grade'])} v{best.get('ver')}）"
    return base


def _u_log(u, text):
    u.setdefault("log", []).append({"t": time.strftime("%m-%d %H:%M:%S"), "text": text})
    del u["log"][:-200]
    print(f"[一括] {time.strftime('%H:%M:%S')} {text}", flush=True)


SHORT_NUDGE_MAX = 2                     # Shot：アシストが動画の手前で会話を終えたとき、自動で「続けて」と送る回数（それでも進まなければ知らせる）
SHORT_NUDGE_WAIT = 30                   # 会話が終わってから見るまでの秒数（終わった直後に autopilot の印が付くのを待つ）
SHORT_NUDGE_TEXT = ("[自動の確認] 前の返事で、動画を作る手前のまま会話が終わっています（いまの段階：{phase}）。"
                    "会話が終わると、裏で動かしたコマンド（批評・予想・立場のテストなど）は結果を残さずに止まります。"
                    "まだのものは裏に回さず、結果を待つ形でもう一度実行し、直す所を直してから、"
                    "最後に必ず python -m motto_studio autopilot {slug} を実行して止まってください。質問はせず、返事は「済み」の 1 行だけにしてください。")


def _short_stall_tick():
    """Motto Studio Shot の止まりの見張り（アシストが批評などを裏で動かして「結果を待っています」と会話を終え、
    autopilot まで進まないまま 7 時間止まった。Shot は動画ができたときしか知らせないので、止まったことも分からなかった）。
    アシストの会話が正常に終わった（この起動のあいだに終わったもの）のに、全自動・一括生成・直しのどれも動いておらず、
    脚本〜素材の段階のままなら、自動で「続けて」と送る（SHORT_NUDGE_MAX 回まで）。それでも進まなければ、作った人に知らせて会話にも書く"""
    now = time.time()
    for slug, run in list(A._runs.items()):
        if run.status != "done" or not run.ended_at or getattr(run, "stall_checked", False) or now - run.ended_at < SHORT_NUDGE_WAIT:
            continue
        run.stall_checked = True                                         # 1 回の会話につき 1 回だけ見る（送った「続けて」も新しい会話として見る）
        try:
            pj = P.load(slug)
        except Exception:
            continue
        if not P.is_short(pj) or A.running(slug) or _blocking_job(slug) or FW.framework_of(pj):   # フレームワークの作品は段をサーバーが流す（会話に続きを頼まない）
            continue
        ap, u, sf = pj.get("autopilot") or {}, pj.get("unattended") or {}, pj.get("short_fix") or {}
        if ap.get("active") or u.get("active") or sf.get("active") or ap.get("stage") == "stopped":   # 動いている／全自動が止まって知らせ済み
            continue
        phase = P.short_progress(pj).get("phase")
        if phase not in ("script", "prompts", "assets"):
            continue
        names = {"script": "脚本", "prompts": "生成プロンプト", "assets": "素材の画像"}
        st = pj.get("short_nudge") or {}
        if st.get("gave_up"):                                            # 知らせ済み（あとはユーザーが会話で進める。重ねて知らせない）
            continue
        n = int(st.get("n") or 0)
        uid = (ap.get("user") if ap else None) or pj.get("owner")
        title = pj.get("title_ja") or slug
        if n < SHORT_NUDGE_MAX:
            P.update_fresh(slug, lambda p2: p2.__setitem__("short_nudge", {"n": n + 1, "at": P.now_iso()}))
            try:
                A.send(slug, SHORT_NUDGE_TEXT.replace("{phase}", names[phase]).replace("{slug}", slug),
                       context="Motto Studio Shot（ユーザーは見ていません。質問せず autopilot まで進める）", label=f"自動：続きを頼む（{n + 1} 回目）",
                       stage=getattr(run, "stage", None))                # 止まった会話の段階を引き継ぐ（前は印が無く、制作の準備の途中でも脚本段階の指示書が渡っていた）
                P.log_activity(slug, "止まっていたので続きを頼んだ", f"{names[phase]}の段階・{n + 1} 回目", user=None, source="Motto Studio Shot（自動）")
                print(f"[Shot] {slug}: {names[phase]}の段階で会話が終わっていたので続きを頼んだ（{n + 1} 回目）", flush=True)
                continue
            except Exception as e:
                reason = f"アシストに続きを頼めませんでした（{e}）"
        else:
            reason = f"{names[phase]}の段階から進みませんでした（自動で {SHORT_NUDGE_MAX} 回続きを頼みました）"
        P.update_fresh(slug, lambda p2: p2.__setitem__("short_nudge", {"n": SHORT_NUDGE_MAX, "at": P.now_iso(), "gave_up": True}))
        if uid or not AUTH.enabled():
            NT.push(uid, "autopilot_stopped", "作るのが止まりました", f"{title}：{reason}", slug=slug)
        try:
            A.note(slug, f"**作るのが止まりました**：{reason}。会話で「続けて」と送ると再開します")
        except Exception:
            pass
        print(f"[Shot] {slug}: 止まった（{reason}）", flush=True)


def _short_fix_busy(pj):
    """直しをすぐ始められないか（直し・一括生成・全自動のどれかが動いている）"""
    return bool((pj.get("short_fix") or {}).get("active") or (pj.get("unattended") or {}).get("active") or (pj.get("autopilot") or {}).get("active"))


def _short_fix_parse(pj, raw):
    """「直す」の中身を読んで確かめる（受付と順番待ちの両方で使う）。戻り値＝(items, fixes, recuts, fix_ep)。おかしければ ValueError"""
    items, fixes, recuts = [], {}, []
    for it in raw or []:
        try:
            n = int(it["n"]); text = str(it.get("text") or "").strip()
        except (KeyError, ValueError, TypeError):
            raise ValueError("ビートの番号が不正です")
        presets = [k for k in (it.get("presets") or []) if k in PR.FIX_PRESETS]                     # よくある直し（クリックで選ぶ）
        if not text and not presets:
            raise ValueError(f"{P.beat_label(pj, n)}：どう直したいかを書くか、よくある直しを選んでください")
        if presets:
            text = ("、".join(PR.FIX_PRESETS[k][0] for k in presets) + ("。" + text if text else "")) if it.get("shot") is None or str(it.get("shot")) == "" else text
        try:
            cut = P.get_cut(pj, n)
        except Exception:
            raise ValueError(f"ビート {n} がありません")
        shot = it.get("shot")
        if shot is None or str(shot) == "":
            fixes[n] = text
            items.append({"n": n, "shot": None, "text": text, "kind": "beat", "eid": None, "done": False, "ok": None, "presets": presets})
        else:
            k = (cut["video"].get("selected") or 0) + 1
            recuts.append((n, k, int(shot), int(it.get("shot_to") if str(it.get("shot_to", "")).strip() not in ("", "None") else shot), text, presets))
            items.append({"n": n, "shot": int(shot), "text": text or "、".join(PR.FIX_PRESETS[k2][0] for k2 in presets), "kind": "cut", "eid": None, "done": False, "ok": None, "ver": k, "presets": presets})
    if not items:
        raise ValueError("直す所がありません")
    fix_eps = {P.get_cut(pj, it["n"]).get("episode") for it in items}   # 直す話（複数話：1 回に 1 つの話だけ）
    if len(fix_eps) > 1:
        raise ValueError("直すのは 1 つの話ずつにしてください")
    fix_ep = next(iter(fix_eps)) or (pj.get("episodes") or [{}])[0].get("id")
    return items, fixes, recuts, fix_ep


def _short_fix_begin(slug, raw, uid):
    """「直す」を始める（画面から・順番待ちから）。おかしければ ValueError"""
    pj = P.load(slug)
    items, fixes, recuts, fix_ep = _short_fix_parse(pj, raw)
    print(f"[Short] {slug}: 直す {len(items)} か所（ビート全体 {len(fixes)}・カット {len(recuts)}）", flush=True)
    try:
        for idx, (n, k, i, j, text, picks) in enumerate(recuts):
            eid = video.enqueue_fix(pj, n, k, i, text_ja=text, presets=picks, j=j)
            for it in items:
                if it["kind"] == "cut" and it["n"] == n and it["shot"] == i and it["eid"] is None:
                    it["eid"] = eid
                    break
    except (IndexError, FileNotFoundError) as e:
        raise ValueError(str(e))
    P.update_fresh(slug, lambda p2: p2.__setitem__("short_fix", {"active": True, "started_at": time.time(), "finished_at": None, "user": uid, "items": items, "ep": fix_ep}))
    if fixes:
        _unattended_start(slug, fix_ep, list(fixes.keys()), 2, 0 if FW.human_review_on(pj) else 2, user=uid, fixes=fixes)   # 人の審査の作品：頼まれた 1 本だけ作り、作り直すかはまた人が決める
        P.log_activity(slug, "直しを頼んだ", "ビート " + ", ".join(str(n) for n in fixes) + "（指示つき）", user=AUTH.public(AUTH.get_user(uid)) if uid else None, source="Motto Studio Shot")
        _unattended_step(slug)
    if recuts:
        P.log_activity(slug, "カットの作り直しを頼んだ", ", ".join(f"ビート {n} のカット {i + 1}" for n, _, i, _, _, _ in recuts), user=AUTH.public(AUTH.get_user(uid)) if uid else None, source="Motto Studio Shot")
        _queue_cache["at"] = 0
        kick_dispatch()
    print(f"[Shot] {slug}: 直しを受け付けた", flush=True)


def _short_fix_queue(slug, raw, uid):
    """作っている最中の「直す」を順番待ちに入れる。ビートは id でも覚える（次の話のビートが足されて番号がずれても追える）"""
    pj = P.load(slug)
    items, _f, _r, fix_ep = _short_fix_parse(pj, raw)                   # 中身はここで確かめる（送った人にすぐエラーを返す）
    req = []
    for it in raw:
        r = {k: it.get(k) for k in ("n", "shot", "shot_to", "text", "presets")}
        r["cid"] = P.get_cut(pj, int(it["n"])).get("id")
        req.append(r)
    P.update_fresh(slug, lambda p2: p2.setdefault("short_fix_queue", []).append({"items": req, "user": uid, "ep": fix_ep, "at": time.time()}))
    P.log_activity(slug, "直しを順番待ちに入れた", "、".join(P.beat_label(pj, it["n"]) for it in items), user=AUTH.public(AUTH.get_user(uid)) if uid else None, source="Motto Studio Shot")
    print(f"[Shot] {slug}: 作っている最中なので直し {len(items)} か所を順番待ちに入れた", flush=True)


def _short_fix_dispatch():
    """順番待ちの「直す」を始める：一括生成（今の話の動画）が終わった切れ目で、全自動が次の話へ進む前に。
    全自動は直しが終わるまで待つ（_autopilot_step）"""
    if not P.PROJECTS_DIR.exists():
        return
    for d in P.PROJECTS_DIR.iterdir():
        if not (d / "project.json").exists() or d.name.startswith("_"):
            continue
        try:
            if not _queue_rows(d.name).get("short_fix_queued"):          # 順番待ちの直しが無い作品は読まない（20 秒ごとに全作品 190 MB を読み直し、1 回 2.4 秒以上 CPU を使って画面の読み込みが遅くなった）
                continue
            pj = P.load(d.name)
            q = pj.get("short_fix_queue") or []
            u = pj.get("unattended") or {}
            if not q or (pj.get("short_fix") or {}).get("active") or u.get("active") or (u.get("finished_at") and not u.get("summary_sent")) or _blocking_job(d.name):
                continue                                                # 終わった一括生成のまとめを送ってから（上書きして消さない）
            req = q[0]
            ns = {c.get("id"): c["n"] for c in pj.get("cuts") or []}
            raw = [dict(it, n=ns[it["cid"]]) if it.get("cid") in ns else it for it in req["items"] if not it.get("cid") or it["cid"] in ns]   # 番号を今のものに（消えたビートは落とす）
            P.update_fresh(d.name, lambda p2: p2.__setitem__("short_fix_queue", (p2.get("short_fix_queue") or [])[1:]))
            try:
                _short_fix_begin(d.name, raw, req.get("user"))
            except ValueError as e:
                print(f"[Shot] {d.name}: 順番待ちの直しを始められませんでした（{e}）", flush=True)
                uid = req.get("user")
                if uid or not AUTH.enabled():
                    NT.push(uid, "short_done", "直しを始められませんでした", f"{pj.get('title_ja') or d.name}：{e}", slug=d.name)
        except Exception as e:
            print(f"[Shot] {d.name}: 順番待ちの直しのエラー {e}", flush=True)


def _short_fix_tick():
    """Motto Studio Shot の「直す」の見張り：全部終わったら 1 回だけ知らせる"""
    if not P.PROJECTS_DIR.exists():
        return
    for d in P.PROJECTS_DIR.iterdir():
        if not (d / "project.json").exists() or d.name.startswith("_"):
            continue
        try:
            if not (_queue_rows(d.name).get("short_fix") or {}).get("active"):
                continue
            res = {"notify": None}
            def _f(pj, res=res):
                sf = pj.get("short_fix") or {}
                if not sf.get("active"):
                    return
                u = pj.get("unattended") or {}
                for it in sf.get("items") or []:
                    if it.get("done"):
                        continue
                    c = P.get_cut(pj, it["n"])
                    if it["kind"] == "cut":
                        vers = c["video"].get("versions") or []
                        if any(v.get("entry_id") == it["eid"] for v in vers):
                            it.update(done=True, ok=True)
                        elif not any(e.get("id") == it["eid"] for e in c["video"].get("pending") or []):
                            it.update(done=True, ok=False)
                    else:
                        if not u.get("active"):
                            st = (u.get("cuts") or {}).get(str(it["n"])) or {}
                            it.update(done=True, ok=st.get("status") == "ok")
                if all(it.get("done") for it in sf.get("items") or []):
                    sf.update(active=False, finished_at=time.time())
                    oks = sum(1 for it in sf["items"] if it.get("ok"))
                    res["ep"] = sf.get("ep")
                    res["notify"] = (sf.get("user"), (f"第 {P.episode_no(pj, sf['ep'])} 話：" if sf.get("ep") and len(pj.get("episodes") or []) > 1 else "") + f"{pj.get('title_ja') or pj['slug']}：{len(sf['items'])} か所のうち {oks} か所を直しました" + (f"（直せなかった {len(sf['items']) - oks} か所は要確認）" if oks < len(sf["items"]) else ""))
            P.update_fresh(d.name, _f)
            if res["notify"]:
                uid, body = res["notify"]
                if uid or not AUTH.enabled():
                    NT.push(uid, "short_done", "直しができました", body, slug=d.name)
                _short_autojoin(d.name, res.get("ep"))
                P.log_activity(d.name, "直しが終わった", body, user=None, source="Motto Studio Shot")
        except Exception as e:
            print(f"[Short] {d.name}: エラー {e}", flush=True)


def _short_ep(pj):
    """Shot の画面が見る話（複数話）：画面が開いている話（X-Motto-Ep）→ 全自動・直しが進めている話 → 動画のある最後の話 → 1 話目"""
    eps = [e["id"] for e in pj.get("episodes") or []]
    if not eps:
        return None
    f = getattr(_FOCUS, "ep", None)
    if f in eps:
        return f
    ap, sf = pj.get("autopilot") or {}, pj.get("short_fix") or {}
    if sf.get("active") and sf.get("ep") in eps:
        return sf["ep"]
    if ap.get("active"):
        i = int(ap.get("i") or 0)
        if i < len(ap.get("eps") or []) and ap["eps"][i] in eps:
            return ap["eps"][i]
    with_cuts = [e for e in eps if any(c.get("episode") == e for c in pj.get("cuts") or [])]
    return with_cuts[-1] if with_cuts else eps[0]


def _busy_eps(pj):
    """細かく編集すると作っている途中と食い違う話の id。全自動は話の id、無人モードはビートの id で追うので、ほかの話でビートの番号が振り直されても困らない。
    画面からの直しは直す所をビートの番号で覚えているので、その最中は全部の話（直す所が別の話のこともある）"""
    eps = [e["id"] for e in pj.get("episodes") or []]
    sf, ap, u = pj.get("short_fix") or {}, pj.get("autopilot") or {}, pj.get("unattended") or {}
    if sf.get("active"):
        return eps
    out = set()
    if ap.get("active"):
        out.update((ap.get("eps") or [])[int(ap.get("i") or 0):])           # 今の話とこれから作る話
    if u.get("active"):
        ep_of = {c.get("id"): c.get("episode") for c in pj.get("cuts") or []}
        ep_n = {str(c["n"]): c.get("episode") for c in pj.get("cuts") or []}
        out.update(ep_of.get(st.get("cid")) or ep_n.get(n_s) for n_s, st in (u.get("cuts") or {}).items() if st.get("status") in U_ACTIVE)   # cid が無い古い分は今の番号で
        if not u.get("cuts"):                                              # 対象がまだ分からない：全部
            return eps
    return [e for e in eps if e in out]


def _short_autojoin(slug, ep_id=None):
    """Motto Studio Shot：動画ができたら（直しが終わったら）1 本につないでおく（使う人はビートでなく 1 本の動画で見る）。
    ep_id が無ければ、ビートのある話それぞれ（複数話）"""
    try:
        pj = P.load(slug)
        eps = [e for e in pj.get("episodes") or [] if (ep_id is None or e["id"] == ep_id)]
        for ep in eps:
            files, _m, _b = _join_inputs(pj, ep)
            if not files:
                continue
            out = _join_target(pj, ep, files)
            if out.exists():
                continue
            key = (slug, str(out))
            with _join_lock:
                st = _join_state.get(key)
                if st and st["status"] == "building":
                    continue
                _join_state[key] = {"status": "building", "started_at": time.time()}
            threading.Thread(target=_join_build, args=(slug, ep["id"], out), daemon=True).start()
    except Exception as e:
        print(f"[Shot] {slug}: 1 本につなげませんでした（{e}）", flush=True)


def record_round(slug, ep_id, pj=None):
    """つないだ 1 本の動画を「回」として記録する（まだなら。何度呼んでも同じ）。画面を開いたとき・つなぎ終わったとき・API で動画を聞かれたときに呼ぶ"""
    pj = pj or P.load(slug)
    ep = next((e for e in pj.get("episodes") or [] if e["id"] == ep_id), None)
    if ep is None:
        return None
    files, _m, _b = _join_inputs(pj, ep)
    if not files:
        return None
    out = _join_target(pj, ep, files)
    if not out.exists():
        return None
    sf = pj.get("short_fix") or {}
    first = (pj.get("episodes") or [{}])[0].get("id")
    sf_mine = bool(sf) and (sf.get("ep") or first) == ep_id
    had = bool(SH.rounds(pj, ep_id))
    note = ("直した：" + "、".join(f"{P.beat_label(pj, it['n'])} {it.get('text') or ''}" for it in (sf.get("items") or []))) if (had and sf_mine and sf.get("finished_at") and not sf.get("active")) else ("最初の版" if not had else "")
    return SH.sync_round(pj, out, files, note, ep=ep_id)


def _short_joined(pj, ep_id=None):
    """Motto Studio Shot の画面用：1 本につないだ動画の状態と、時刻 → 場面（ビート）の対応表（話ごと）"""
    eps = pj.get("episodes") or []
    ep = next((e for e in eps if e["id"] == ep_id), None) if ep_id else (eps[0] if eps else None)
    if ep is None:
        return {"ready": False, "building": False, "url": None, "segments": []}
    files, missing, broken = _join_inputs(pj, ep)
    out = _join_target(pj, ep, files) if files else None
    st = _join_state.get((pj["slug"], str(out))) if out else None
    segs, t = [], 0.0
    for c in [x for x in pj.get("cuts", []) if x.get("episode") == ep["id"]]:
        v = P.selected_version(c, "video")
        has = bool(v and v.get("path") and (P.PROJECTS_DIR / pj["slug"] / v["path"]).exists()) and not c.get("skip_export")   # 削ったビートは 1 本に入らない
        dur = float((v or {}).get("keep") or (v or {}).get("duration") or c.get("seconds") or 0) if has else 0.0   # keep＝つなぐときに終わりの余りを切った長さ
        text = next((l.get("ja") for l in c.get("dialogue") or [] if l.get("ja")), "") or (c.get("action_ja") or "")   # 場面の目印：最初のセリフ → 無ければト書き
        segs.append({"n": c["n"], "start": round(t, 2), "end": round(t + dur, 2), "has_video": has, "text": str(text)[:60], "skipped": bool(c.get("skip_export")),
                     "path": v["path"] if has else None})                  # タイムラインの縮小画像
        t += dur
    ready = bool(out and out.exists())
    return {"ready": ready, "building": bool(st and st["status"] == "building"), "prog": _join_prog(st, len(files)), "error": (st or {}).get("error") if st and st["status"] == "error" else None,
            "url": f"/api/project/{pj['slug']}/export_joined?ep={ep['id']}&v={out.stem[-12:]}" if ready else None,   # ダウンロード用
            "play_url": f"/api/file?path={pj['slug']}/exports/{out.name}" if ready else None,                     # 再生用（Range 対応＝シークできる）
            "duration": round(t, 2), "beats": len(files), "missing": missing, "broken": broken, "segments": segs}


SHORT_EP_SCRIPT_MIN = 10                   # Shot のシリーズで、脚本がまだの話の脚本を書く時間の目安（分）
SHORT_EP_PREP_MIN = 12                     # これから作る話の、生成プロンプトを書く時間の目安（分。実測で 1 話 11.5 分ほど）
U_DONE = ("ok", "gave_up", "unreviewed")    # 一括生成で決まったビートの状態


def _short_eta(pj):
    """Shot の残り時間と細かい進み具合。
    速さ＝この作品の今の一括生成で、ビートが 1 つ決まるまでに実際にかかった時間（作り直し・確認・順番待ちを全部含む）。決まったビートが 3 つ未満なら
    「1 本の実際の作業時間（work_seconds か gen_seconds の中央値）× 1 ビートあたりの本数＋確認 30 秒」。
    残り＝今の話の決まっていないビート＋これから作る話のビート（脚本が無ければ長さから見込む）× 速さ ＋ これから作る話の数 × 生成プロンプトを書く時間"""
    now = time.time()
    cuts = pj.get("cuts") or []
    u = pj.get("unattended") or {}
    ap = pj.get("autopilot") or {}
    ust = {str(k): v for k, v in (u.get("cuts") or {}).items()} if u.get("active") or u.get("ep") else {}
    decided = sum(1 for v in ust.values() if v.get("status") in U_DONE)
    started = float(u.get("started_at") or 0)
    vers = [v for c in cuts for v in c["video"].get("versions") or []]
    try:
        key = M.video_model(pj).key
    except Exception:
        key = ""
    works = sorted(v.get("work_seconds") or v.get("gen_seconds") for v in vers if v.get("model") == key and (v.get("work_seconds") or v.get("gen_seconds")))
    per_video = works[len(works) // 2] if works else 600
    done_beats = sum(1 for c in cuts if c["video"].get("versions"))
    vpb = max(1.0, len(vers) / done_beats) if done_beats >= 3 else 1.8                 # 1 ビートあたりの本数（作り直しを含む）
    if u.get("active") and decided >= 3 and started:
        rate = (now - started) / decided
        el = int(round(now - started))
        how = f"この作品で実際にかかった時間：{decided} ビートで {el // 60} 分 {el % 60} 秒"   # 秒まで出す（分だけだと「3 ビートで 7 分」なのに 1 ビート 2.5 分と出て、合わないように見えた）
    else:
        rate = per_video * vpb + 30
        how = f"まだ実測が少ないので見込み：1 本 約 {per_video // 60} 分 {per_video % 60} 秒 × 1 ビートあたり {vpb:.1f} 本＋確認"
    ap_eps, ap_i = list(ap.get("eps") or []), int(ap.get("i") or 0)
    future = ap_eps[ap_i + 1:] if ap.get("active") else []
    avg_sec = (sum(float(c.get("seconds") or 8) for c in cuts) / len(cuts)) if cuts else 8.0
    left, eps_view, prep, scripts = 0, [], 0, 0
    now_ep = u.get("ep") if u.get("active") else (ap_eps[ap_i] if ap.get("active") and ap_i < len(ap_eps) else None)   # いま作っている話（作るのは 1 話ずつ）
    sf_ep = (pj.get("short_fix") or {}).get("ep") if (pj.get("short_fix") or {}).get("active") else None
    for e in pj.get("episodes") or []:
        mine = [c for c in cuts if c.get("episode") == e["id"]]
        ps = P.short_progress(pj, e["id"])
        if u.get("ep") == e["id"]:
            sts = [(ust.get(str(c["n"])) or {}).get("status") or ("ok" if P.selected_version(c, "video") else "waiting") for c in mine]
        else:
            sts = ["ok" if P.selected_version(c, "video") else "waiting" for c in mine]
        cnt = {k: sts.count(k) for k in ("ok", "gave_up", "unreviewed", "generating", "reviewing", "fixing", "waiting")}
        total = len(mine) or (int(round(float((pj.get("settings") or {}).get("target_seconds") or 120) / avg_sec)) if e["id"] in future or (ap.get("active") and ap_eps[ap_i:ap_i + 1] == [e["id"]]) else 0)
        far = beyond_limit(pj, e)                                        # 作る話数の先の話（見込みに入れない。画面では押すと作る札）
        if ps["phase"] in ("video", "prompts", "assets", "script") and not far:
            left += max(0, total - cnt["ok"] - cnt["gave_up"] - cnt["unreviewed"]) if mine else total
            if e["id"] in future or not mine:
                prep += 1
            if not e.get("scenes"):
                scripts += 1
        eps_view.append({"id": e["id"], "n": e.get("n"), "title_ja": e.get("title_ja") or "", "phase": ps["phase"],
                         "beats_total": total, "beats_done": ps["beats_done"], "gave_up": ps["gave_up"], "count": cnt, "planned": not mine, "beyond": far,
                         "secs": int(round(sum(float(c.get("seconds") or 0) for c in mine))),          # だいたいの長さ（話の一覧のカード）
                         "summary_ja": (e.get("summary_ja") or "")[:120],
                         "waiting": bool((now_ep or sf_ep) and e["id"] not in (now_ep, sf_ep) and ps["phase"] in ("script", "prompts", "assets", "video"))})   # ほかの話を作っている間の順番待ち（全部の話が「作っています」に見えた）
    eta_min = int(round((left * rate) / 60 + prep * SHORT_EP_PREP_MIN + scripts * SHORT_EP_SCRIPT_MIN))
    measured = bool(u.get("active") and decided >= 3 and started)
    detail = {"how": how, "per_beat_min": round(rate / 60, 1), "per_video_sec": per_video, "videos_per_beat": round(vpb, 1),
              "sure": measured and decided >= 10}                         # 決まったビートが 10 本未満の実測・見込みはぶれる（23 時間 → 3 時間半 → 12 時間と動いた）
    if u.get("active") and u.get("ep"):                                   # 今の話の場面ごとの状態（番号順）と、いま作っている所
        ep_n = P.episode_no(pj, u["ep"])
        beats = []
        for c in [c for c in cuts if c.get("episode") == u["ep"]]:
            st = ust.get(str(c["n"])) or {}
            text = next((l.get("ja") for l in c.get("dialogue") or [] if l.get("ja")), "") or (c.get("action_ja") or "")
            beats.append({"n": c["n"], "label": P.beat_label(pj, c["n"]), "status": st.get("status") or ("ok" if P.selected_version(c, "video") else "waiting"),
                          "attempts": st.get("attempts") or 0, "text": str(text)[:40]})
        detail.update(ep_n=ep_n, beats=beats, log=[l.get("text") for l in (u.get("log") or [])[-6:]])
        lab = {b["n"]: b for b in beats}
        try:                                                           # いま作っている場面と、次に待っている場面
            ov = queue_overview()                                      # 5 秒のキャッシュ（全作品を読み直さない）
            mine = [j for j in ov.get("jobs") or [] if j.get("slug") == pj["slug"]]
            rows = [r for r in ov.get("local_waiting") or [] if r.get("slug") == pj["slug"]]
            first = min((r["pos"] for r in rows), default=None)
            detail["engine"] = {"name": "順番待ち", "together": len(mine) > 1,
                                "running": [dict(lab[j["n"]], stage=j.get("stage")) for j in mine if j.get("n") in lab],
                                "waiting": [lab[r["n"]] for r in sorted(rows, key=lambda r: r["pos"]) if r.get("n") in lab],
                                "ahead": max(0, (first or 1) - 1) if first else 0}
        except Exception:
            pass
    return {"eta_min": eta_min, "per_beat_sec": int(rate), "eps": eps_view, "detail": detail}


def _story_steps(pj, ep_id):
    """物語づくり（新しい流れの脚本段階〜制作の準備）の段階の一覧 [{label, state: done|now|todo}]。
    AI の書いたファイルと手順の記録から判定する（AI に何も書かせない）"""
    from . import judge as JG
    slug = pj["slug"]
    dr = P.PROJECTS_DIR / slug / "drafts"
    rs = JG.runs(slug)
    first = (pj.get("episodes") or [{}])[0].get("id")
    rejected = sum(1 for r in rs if r.get("kind") == "pick_rejected" and r.get("ep") == ep_id)
    novel = JG.novel_file(slug, ep_id).exists()
    picked = any(r.get("kind") == "pick" and r.get("ep") == ep_id for r in rs)
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), {})
    parts = P.original_parts(slug) if P.is_original(pj) else []
    notes_done = sum(1 for x in parts if P.original_notes_file(slug, x["k"]).exists())
    marks = ([                                                           # 原作から作る：部ごとに抜き書き → 読み解きと地図→ この話の範囲を原作から取り出す（書き直さない）
        (f"原作を分けて読む（{notes_done}/{len(parts)}）", bool(parts) and notes_done >= len(parts)) if ep_id == first else None,
        ("読み解きと全話の設計を書く", P.original_plan_file(slug).exists()) if ep_id == first else None,
        ("原作を読んで話に分ける", bool(pj.get("episodes")) and (len(pj["episodes"]) > 1 or bool(ep.get("summary_ja")))) if ep_id == first else None,
        ("題名・人物・舞台を決める", novel or bool((pj.get("assets") or {}).get("characters"))) if ep_id == first else None,
        ("この話の脚本を書く", novel),
    ] if P.is_original(pj) else [
        (f"大筋を {len(JG.pick_keys(pj, ep_id))} 案書く", all((dr / f"outline_{ep_id}_{k}.md").exists() for k in JG.pick_keys(pj, ep_id))),
        ("別の AI が選ぶ" + (f"（差し戻し {rejected} 回）" if rejected else ""), picked),
        ("題名・人物・舞台を決める", picked and (novel or bool((pj.get("assets") or {}).get("characters")))) if ep_id == first else None,
        ("小説を書く", novel),
    ]) + [
        ("小説から場面とセリフを組む", JG.scenes_file(slug, ep_id).exists()),
        ("抜けがないか確かめる", any(r.get("kind") == "novel_check" and r.get("ep") == ep_id and r.get("pass") for r in rs)),
        ("ビートに分ける", any(c.get("episode") == ep_id for c in pj.get("cuts") or [])),
    ]
    marks = [m for m in marks if m]
    last = max((i for i, (_, done) in enumerate(marks) if done), default=-1)   # 後の段が済んでいれば前も済み（書き直しでファイルが前後しても戻さない）
    return [{"label": lab, "state": "done" if i <= last else ("now" if i == last + 1 else "todo")} for i, (lab, _) in enumerate(marks)]


def _short_view(pj):
    if not P.is_short(pj):
        return None
    ep_id = _short_ep(pj)
    sp = P.short_progress(pj, ep_id)
    eta = _short_eta(pj)                                               # 残り時間と細かい進み具合
    per = eta["per_beat_sec"]
    sp["ep"] = ep_id
    sp["eps"] = eta["eps"]
    for e in sp["eps"]:                                                # 話の札の表紙（その話の動画の 1 コマ → 舞台の 1 コマ → 人物。並べ絵の表紙は見にくい）
        if isinstance(e, dict) and e.get("id"):
            e["covers"] = [c.split("/", 1)[1] for c in P.cover_candidates(pj, e["id"])]
    sp["eta_min"] = eta["eta_min"] if sp["phase"] in ("video", "prompts", "assets", "script") else 0
    sp["detail"] = eta["detail"]
    sp["per_beat_sec"] = per
    sp["assets_running"] = bool(_assets_batch_job(pj["slug"]))
    sf = pj.get("short_fix") or {}
    first = (pj.get("episodes") or [{}])[0].get("id")
    sf_mine = bool(sf) and (sf.get("ep") or first) == ep_id
    try:
        sp["joined"] = _short_joined(pj, ep_id)
        if sp["phase"] in ("done", "finished") and not sp["joined"]["ready"] and not sp["joined"]["building"] and sp["joined"].get("beats"):
            _short_autojoin(pj["slug"], ep_id)                         # できているのに 1 本が無い（再起動・写し）→ 開いたときに作る
        if sp["joined"]["ready"]:                                      # 「回」として記録（新しい回なら字幕も裏で作る）
            record_round(pj["slug"], ep_id, pj)
        sp["rounds"] = SH.view(pj, ep_id)
        if HR.on(pj):
            sp["human_review"] = HR.view(pj, ep_id)                              # 人の審査
        sp["publish"] = _publish_info(pj)                              # 発行先に出した話・出している途中か
        sp["sub_style"] = dict(SH.sub_style(pj), range=SH.sub_range(pj), default=SH.sub_default(pj), intro_default=SH.intro_fx_default(pj), lh=SH.VTT_LH, frame=SH.sub_frame(pj), wide=P.aspect_of(pj) != "9:16", outline=SH.SUB_OUTLINE, card_y=SH.CARD_Y)   # 作品の字幕の見た目（どの話も同じ）
        sp["bgm"] = SH.bgm_of(pj, ep_id)                                # この話の BGM
        sp["bgm_set"] = MU.state(pj, ep_id)                              # 作品の BGM のそろい（16 曲）と、この話の区間ごとの当て方
        sp["bgm_eps"] = [{"id": e["id"], "n": e.get("n"), "title": e.get("title_ja") or "", **MU.ep_summary(pj, e["id"])} for e in pj.get("episodes") or []]   # 話ごとの BGM（BGM タブの一覧）
        bounds, total = SH.like_bounds(pj, ep_id)                      # いいね促しを入れる切れ目の候補（カットとカットの間。場所を選べる）
        sp["like"] = {"after": SH.like_after(pj, ep_id, bounds, total), "auto": SH.like_after(pj, ep_id, bounds, total, picked=False)}   # 入れる切れ目（このビートの後ろ）・おすすめ（全体の 65% あたり）
        sp["cutin"] = SH.cutin_pick(pj, ep_id)                          # この話の最後のカットインの 1 コマ {n, path, off}
    except Exception as e:
        sp["joined"] = {"ready": False, "building": False, "url": None, "segments": [], "error": str(e)[:120]}
    sp["fix"] = {"active": bool(sf.get("active")), "total": len(sf.get("items") or []), "done": sum(1 for it in sf.get("items") or [] if it.get("done")),
                 "items": [{"n": it["n"], "shot": it.get("shot"), "text": it.get("text"), "done": it.get("done"), "ok": it.get("ok")} for it in sf.get("items") or []]} if sf_mine else None
    sp["fix_queued"] = sum(len(r.get("items") or []) for r in pj.get("short_fix_queue") or [] if (r.get("ep") or first) == ep_id)   # 作っている最中に頼んだ直し（話の切れ目で始める）
    apw = pj.get("autopilot") or {}
    if apw.get("active") and apw.get("wait_reason"):
        sp["wait"] = apw["wait_reason"]                                  # 画像の利用枠の回復待ち
    run = A.running(pj["slug"])                                           # いま AI がしていること（読み書き・コマンドから推し量る）
    if run and not getattr(run, "fresh", False):
        sp["steps"] = list(getattr(run, "steps", []) or [])[-8:]
        sp["last_at"] = getattr(run, "last_at", None)                    # 最後の動きと、今の段階を始めた時刻（画面が毎秒数え直す。進んでいるか止まっているかを見せる）
        sp["step_at"] = getattr(run, "step_at", None)
        sp["now"] = time.time()
    if sp.get("phase") == "script" and P.is_flow2(pj) and ep_id:
        sp["story"] = _story_steps(pj, ep_id)
    if sp.get("phase") == "prompts" and ep_id:                         # 生成プロンプトを書いたビートの数
        mine = [c for c in pj.get("cuts") or [] if c.get("episode") == ep_id]
        sp["prompts_done"] = [sum(1 for c in mine if (c.get("prompt_en") or "").strip() and not c.get("prompt_en_stale")), len(mine)]
    sp["busy"] = bool(sf.get("active") or (pj.get("unattended") or {}).get("active") or (pj.get("autopilot") or {}).get("active"))   # 作品のどこかを作っている最中（直す・次の話は終わってから）
    sp["busy_eps"] = _busy_eps(pj)                                     # 細かく編集できない話（作っている途中の話。直しの最中は全部）
    if sf.get("active") and sf_mine:
        sp["phase"] = "fixing"
        sp["eta_min"] = int(round(max(0, sp["fix"]["total"] - sp["fix"]["done"]) * (per + 30) / 60))
    return sp


def _publish_info(pj):
    """発行先（motto_studio/publishers.py）に出した記録と、出している途中か（無ければ None）"""
    try:
        from . import publishers as PUB
    except ImportError:
        return None
    try:
        return PUB.summary(pj)
    except Exception:
        return None


def _unattended_summary(pj):
    u = pj.get("unattended")
    if not u:
        return None
    cuts = u.get("cuts") or {}
    counts = {k: 0 for k in U_JA}
    for st in cuts.values():
        counts[st.get("status", "waiting")] = counts.get(st.get("status", "waiting"), 0) + 1
    return {"active": bool(u.get("active")), "ep": u.get("ep"), "counts": counts, "total": len(cuts),
            "retries": sum(max(0, int(st.get("attempts") or 0) - 1) for st in cuts.values()),
            "max_parallel": u.get("max_parallel"), "max_retries": u.get("max_retries"), "summary_sent": bool(u.get("summary_sent")),
            "through": (u.get("through") or {}).get("stage"), "scope": u.get("scope") or "full", "versions": int(u.get("versions") or 1),
            "made": sum(int(st.get("made") or 0) for st in cuts.values()),
            "cuts": {n: {"status": st.get("status"), "attempts": st.get("attempts", 0), "reason": st.get("reason") or "",
                         "grade": (st.get("best") or {}).get("grade"), "best_ver": (st.get("best") or {}).get("ver")} for n, st in cuts.items()}}


def _unattended_table(u, pj=None):
    rows = ["| ビート | 結果 | 生成回数 | 理由 |", "|---|---|---|---|"]
    for n_s, st in sorted((u.get("cuts") or {}).items(), key=_u_order):
        rows.append(f"| {(P.beat_label(pj, n_s) + f'（番号 {n_s}）' if n_s.isdigit() else '消えたビート') if pj else n_s} | {_u_result_ja(st)} | {st.get('attempts', 0)} | {st.get('reason') or ''} |")
    return "\n".join(rows)


def _u_renumber(pj, u):
    """ビート番号が変わっても（脚本から更新・ビートの追加や削除）同じビートを追えるよう、固定のカット id（cid）で番号を付け直す。
    以前、一括生成中に動画制作画面の「脚本から更新」で番号がずれ、見張っていたキューが見つからず「キューが消された」であきらめた"""
    by_id = {c.get("id"): c["n"] for c in pj.get("cuts") or []}
    by_n = {c["n"]: c.get("id") for c in pj.get("cuts") or []}
    out, moved = {}, []
    for n_s, st in (u.get("cuts") or {}).items():
        if not st.get("cid"):                                         # 以前に始めた分：今の番号のカットを覚える
            st["cid"] = by_n.get(int(n_s))
        n_now = by_id.get(st["cid"])
        if n_now is None:                                             # ビートが消えた
            if st.get("status") in U_ACTIVE:
                st.update(status="gave_up", reason="ビートが無くなった")
            key = f"gone-{st['cid'] or n_s}"
        else:
            key = str(n_now)
            if key != n_s:
                moved.append((n_s, key))
        out[key] = st
    if list(out) != list(u.get("cuts") or {}):
        u["cuts"] = out
        u["targets"] = [int(k) for k in out if k.isdigit()]
    if moved:
        _u_log(u, "ビートの番号が変わったので付け直した（" + "、".join(f"{a}→{b}" for a, b in moved) + "）")


def _u_order(kv):
    """一括生成の状態を番号順に並べる（消えたビートは最後）"""
    return (0, int(kv[0]), "") if kv[0].isdigit() else (1, 0, kv[0])


def _u_reselect(pj, n, ver):
    """使える版（1 始まり）を採用に戻す（新しい版ができると自動で採用に変わるため、作り直しの判定のたびに戻す）"""
    try:
        c = P.get_cut(pj, n)
        if 0 < int(ver) <= len(c["video"].get("versions") or []):
            c["video"]["selected"] = int(ver) - 1
    except Exception:
        pass


def _u_state(pj, cid):
    """固定のカット id から一括生成のビートの状態を探す（番号は変わりうる）"""
    for st in ((pj.get("unattended") or {}).get("cuts") or {}).values():
        if st.get("cid") == cid:
            return st
    return None


def _unattended_start(slug, ep_id, targets, max_parallel, max_retries, user=None, fixes=None):
    """fixes＝{n: ユーザーの指示}：そのビートは最初に指示どおりアシストに直させてから作る（Motto Studio Shot の「直す」）"""
    uid = user or AUTH.current_id()
    fixes = fixes or {}
    rm = FW.limit(P.load(slug), "retry_max")                            # FW が自動の作り直しの上限を決めていれば、それより多くは作り直さない（DramaSkills＝原本の「同じ入力で作り直すのは 1〜2 回」）
    if rm is not None:
        max_retries = min(int(max_retries), int(rm))
    def _f(pj):
        ids = {c["n"]: c.get("id") for c in pj.get("cuts") or []}
        pj["unattended"] = {"active": True, "started_at": time.time(), "finished_at": None, "ep": ep_id,
                            "max_parallel": int(max_parallel), "max_retries": int(max_retries), "targets": list(targets), "summary_sent": False,
                            "user": uid,                                                                   # 始めた人（費用の記録・終わったときの通知先）
                            "scope": review_scope(pj),
                            "versions": batch_versions(pj),                                                # 1 ビートで作る本数（確認しないときだけ 2〜30）                                                     # 版の確認の範囲（lite＝映る人・崩れ・セリフだけ・2 段の判定／full＝11 観点・3 段）
                            "cuts": {str(n): {"cid": ids.get(n), "status": "waiting", "attempts": 0, "entry_ids": [], "ver": None, "sent_at": None, "reason": "", "verdict": None, "error": "", "best": None} for n in targets},
                            "through": {"stage": None, "sent_at": None},                                  # 通し確認（全ビートが終わったあとに 1 回。stage: None → sent → done）
                            "log": []}
        for n, text in fixes.items():
            st = pj["unattended"]["cuts"].get(str(n))
            if st is not None:
                st.update(status="fixing", user_fix=str(text)[:400])
        _u_log(pj["unattended"], f"{slug}: 開始（ビート {', '.join(map(str, targets))}、同時 {max_parallel}、作り直し上限 {max_retries}）" + (f"、ユーザーの指示 {len(fixes)} 件" if fixes else ""))
    P.update_fresh(slug, _f)


def _unattended_step(slug):
    """1 作品の 1 周：判定の消費 → 版・失敗の検出 → 依頼の送信 → 生成の起動 → 終了判定。状態の更新は update_fresh の中で、副作用（送信・起動）はその後で行う"""
    actions = {"send": [], "start": [], "summary": None, "notify": None, "through": None, "kick": False, "fw_review": [], "fw_fix": []}
    def _f(pj):
        u = pj.get("unattended")
        if not u or not u.get("active"):
            return
        now = time.time()
        _u_renumber(pj, u)
        cuts_by_n = {c["n"]: c for c in pj["cuts"]}
        fw_on = bool(FW.framework_of(pj))                              # フレームワークの作品：確認・直しは FW の段だけ（一般のアシストに頼まない）
        before = {k: s.get("status") for k, s in u["cuts"].items()}     # あきらめに変わったビートを後で記録する
        for n_s, st in u["cuts"].items():
            if not n_s.isdigit():                                     # 消えたビート
                continue
            n = int(n_s)
            c = cuts_by_n.get(n)
            if c is None:
                if st["status"] in U_ACTIVE:
                    st.update(status="gave_up", reason="ビートが無くなった")
                continue
            v = st.get("verdict")
            through_sent = (u.get("through") or {}).get("stage") in ("sent", "done")
            if v and (st["status"] in ("reviewing", "fixing") or (st["status"] == "ok" and through_sent)):   # アシストの判定を消費（通し確認では OK のビートにも retry が来る。--through-done と同じ返事で出るので done でも受ける）
                st["verdict"] = None
                grade = v.get("grade") or ("usable" if v.get("result") == "ok" else None)
                if grade == "usable" and (u.get("scope") or "full") == "lite":   # lite の判定は 2 段（良い／作り直し）。「使える」が来ても良い版を探しには行かず確定する
                    grade = "good"
                ver = v.get("ver") or st.get("ver")
                best = st.get("best") or {}
                can_retry = st["attempts"] <= u["max_retries"]
                if grade == "good":                                       # 良い：この版で確定
                    st.update(status="ok", reason=v.get("reason") or "", best={"ver": ver, "grade": "good"})
                    _u_log(u, f"ビート {n}: 良い（v{ver}）{v.get('reason') or ''}")
                elif grade == "usable" and can_retry and int(st.get("usable_tries") or 0) < int((pj.get("settings") or {}).get("usable_retry") or 0) and not through_sent:
                    # 工場の作品：使えるでもすぐ確定せず、もう 1 本作って良いほうを採る（採用の 7 割が「使える」の 1 本目だった）。
                    # 前の使える版は best に残し、確認は「前の版より良ければ採る、劣れば前の版」で比べる（既にある仕組み）
                    st.update(status="waiting", reason="使える版より良い版を探す：" + (v.get("reason") or ""), best={"ver": ver, "grade": "usable"},
                              usable_tries=int(st.get("usable_tries") or 0) + 1)
                    _u_log(u, f"ビート {n}: 使える（v{ver}）。より良い版を探してもう 1 本（{v.get('reason') or ''}）")
                elif grade == "usable":                                   # 使える：この版で確定（良い版を探しに行く作り直しが成功率を下げていた）
                    st.update(status="ok", reason=v.get("reason") or "", best={"ver": ver, "grade": "usable"})
                    _u_log(u, f"ビート {n}: 使える（v{ver}）で確定 {v.get('reason') or ''}")
                elif best.get("ver") and not through_sent:                # 作り直し（前の版のほうが良い）：作り直さず、前の使える版で確定
                    _u_reselect(pj, n, best["ver"])
                    st.update(status="ok", reason=f"{GRADE_JA.get(best.get('grade'), '使える')}版 v{best['ver']} で確定：" + (v.get("reason") or ""))
                    _u_log(u, f"ビート {n}: 新しい版は採用せず、{GRADE_JA.get(best.get('grade'), '使える')}版 v{best['ver']} で確定（{v.get('reason') or ''}）")
                elif best.get("ver"):                                     # 通し確認で作り直し（使える版がある）：使える版に戻して、回数が残っていればもう 1 本
                    _u_reselect(pj, n, best["ver"])
                    if can_retry:
                        st.update(status="waiting", reason=v.get("reason") or "")
                        _u_log(u, f"ビート {n}: 作り直し {st['attempts']} 回目へ。{GRADE_JA.get(best.get('grade'), '使える')}版 v{best['ver']} は採用のまま（{v.get('reason') or ''}）")
                    else:
                        st.update(status="ok", reason=f"使える版 v{best['ver']} を採用（上限）：" + (v.get("reason") or ""))
                        _u_log(u, f"ビート {n}: 作り直し上限。使える版 v{best['ver']} で確定")
                elif can_retry:
                    st.update(status="waiting", reason=v.get("reason") or "")
                    _u_log(u, f"ビート {n}: 作り直し {st['attempts']} 回目へ（{v.get('reason') or ''}）")
                elif FW.human_review_on(pj) and ver and c["video"].get("versions"):   # 人の審査の作品：あきらめず、今の版を採用して人の審査に回す（作り直すかは人が決める）
                    k = max(0, min(int(ver), len(c["video"]["versions"]))) - 1
                    c["video"]["selected"] = k
                    vv = c["video"]["versions"][k]
                    vv["verdict"] = dict(vv.get("verdict") or {}, human=True)
                    st.update(status="ok", reason="人の審査に回す（自動の作り直しの上限）：" + (v.get("reason") or ""), best={"ver": int(ver), "grade": "human"})
                    _u_log(u, f"ビート {n}: 自動の作り直しの上限。v{ver} を採用して人の審査に回す（{v.get('reason') or ''}）")
                elif P.is_short(pj) and not st.get("rewritten"):            # Shot：あきらめる前に 1 回だけ、生成プロンプトを白紙から書き直してもう 1 周（部分の直しでは元の書き方の問題が直らなかった）
                    st.update(status="fixing", sent_at=None, rewritten=True, rewrite=True, attempts=max(0, int(u["max_retries"]) - 1), reason=v.get("reason") or "")   # 書き直しのあとは 2 本まで（0 に戻すと上限まで作り直せて、1 ビート 9 本前後まで作っていた。消費を減らす）
                    _u_log(u, f"ビート {n}: 作り直し上限 → 生成プロンプトを白紙から書き直してもう 1 周（{v.get('reason') or ''}）")
                else:
                    st.update(status="gave_up", reason="作り直し上限：" + (v.get("reason") or ""))
                    _u_log(u, f"ビート {n}: 作り直し上限に達したのであきらめ")
                continue
            if st["status"] == "generating":
                ids = set(st.get("entry_ids") or [])
                ver_idx = next((i for i, ver in enumerate(c["video"].get("versions") or []) if ver.get("entry_id") in ids), None)
                if ver_idx is not None and (u.get("scope") or "full") == "off":   # 確認しない：できた版をそのまま採用（AI を呼ばない）。本数の設定があれば数がそろうまで作る
                    st["made"] = int(st.get("made") or 0) + 1
                    want = int(u.get("versions") or 1)
                    if st["made"] < want:
                        st.update(status="waiting", ver=ver_idx + 1, sent_at=None, reason=f"{st['made']} / {want} 本")
                        _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} ができた（{st['made']} / {want} 本）→ 次の 1 本へ")
                    else:
                        st.update(status="ok", ver=ver_idx + 1, sent_at=None, reason="確認なし（できた版をそのまま採用）" + (f"・{want} 本作った" if want > 1 else ""), best={"ver": ver_idx + 1, "grade": "unchecked"})
                        _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} ができた → 確認しない設定なので、そのまま採用" + (f"（{want} 本そろった）" if want > 1 else ""))
                    continue
                if ver_idx is not None and int(st.get("auto_wide") or 0) < AUTO_WIDE_MAX and st["attempts"] <= u["max_retries"]:
                    ver = c["video"]["versions"][ver_idx]                 # 頭が引き（寄りの指定なのに）：アシストの確認を待たずに作り直す（トークンと時間の節約。
                    ratio = RV.wide_start(c, P.PROJECTS_DIR / slug / ver["path"]) if ver.get("path") else None   # 文を直しても引きは減らなかった＝乱数の影響が大きいので、文は変えずに作り直す。落とすのは全身が小さく映るほどの引きだけ）
                    if ratio is not None:
                        reason = f"冒頭が引き（自動判定：顔の高さ {ratio:.0%}）"
                        ver["verdict"] = {"result": "retry", "grade": None, "ver": ver_idx + 1, "reason": reason, "at": P.now_iso(), "auto": True}
                        st["auto_wide"] = int(st.get("auto_wide") or 0) + 1
                        st.update(status="waiting", ver=ver_idx + 1, sent_at=None, reason=reason)
                        _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} は{reason} → 確認せずに作り直す")
                        continue
                if ver_idx is not None and int(st.get("auto_split") or 0) < AUTO_SPLIT_MAX and st["attempts"] <= u["max_retries"]:
                    ver = c["video"]["versions"][ver_idx]                 # 画面が上下か左右に割れた：確認を待たずに作り直す（コマ並べの格子に紛れて確認が見逃した）
                    sr = RV.split_screen(P.PROJECTS_DIR / slug / ver["path"]) if ver.get("path") else None
                    if sr is not None:
                        reason = f"画面が割れて同じ画が並んでいる（自動判定：{sr:.2f}）"
                        ver["verdict"] = {"result": "retry", "grade": None, "ver": ver_idx + 1, "reason": reason, "at": P.now_iso(), "auto": True}
                        st["auto_split"] = int(st.get("auto_split") or 0) + 1
                        st.update(status="waiting", ver=ver_idx + 1, sent_at=None, reason=reason)
                        _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} は{reason} → 確認せずに作り直す")
                        continue
                if ver_idx is not None and ME.configured() and P.is_short(pj):   # 聞く確認（セリフの重複・言い違いが通っていたため）：測るサービスで文字起こしまで測り、脚本と違えば確認を待たずに作り直す
                    ver = c["video"]["versions"][ver_idx]
                    if (ver.get("measure") or {}).get("path") != ver.get("path"):
                        started = float(st.get("speech_started") or 0)
                        if not started or st.get("speech_ver") != ver_idx:
                            st.update(speech_started=now, speech_ver=ver_idx)
                            _speech_measure_async(slug, c["id"], ver_idx)
                            continue
                        if now - started < SPEECH_WAIT_SEC:              # 測り終わるのを待つ（届かなければ待たずに確認へ）
                            continue
                    else:
                        chk = ME.speech_check(pj, c, ver)
                        if not chk["ok"] and st["attempts"] <= u["max_retries"]:
                            ver["verdict"] = {"result": "retry", "grade": None, "ver": ver_idx + 1, "reason": chk["reason"], "at": P.now_iso(), "auto": True}
                            st.update(status="waiting", ver=ver_idx + 1, sent_at=None, reason=chk["reason"])
                            _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} は{chk['reason']} → 確認せずに作り直す")
                            continue
                if ver_idx is not None:                               # 版ができた → 確認待ち
                    st.update(status="reviewing", ver=ver_idx + 1, sent_at=None)
                    _u_log(u, f"ビート {n}: 版 v{ver_idx + 1} ができた → 確認へ")
                    continue
                ents = [e for e in (c["video"].get("pending") or []) if e["id"] in ids]
                if ids and ents and not any(e.get("status") in ("submitted", video.LOCAL_WAIT) for e in ents):   # 順番待ち（waiting）も生成の途中
                    e = ents[0]
                    err_s = str(e.get("error") or "")
                    if e.get("status") == "blocked":                    # ブロック：アシストに直させる
                        st.update(status="fixing", sent_at=None, error=err_s or "ブロック")
                        _u_log(u, f"ビート {n}: ブロックされた → " + ("FW の段で直す" if fw_on else "アシストに修正を依頼"))
                    elif e.get("status") == "cancelled":
                        st.update(status="gave_up", reason="中止された")
                    elif "Motto Studio が再起動しました" in err_s:             # 作っている途中でサーバーが止まった（再起動・電源オフ）：ビートの失敗ではないので回数に数えず送り直す
                        st.update(status="waiting", attempts=max(0, st["attempts"] - 1), reason="サーバーの停止で作れなかった: 送り直す")
                        _u_log(u, f"ビート {n}: 作っている途中でサーバーが止まった → 回数に数えず送り直す")
                    elif NET_RETRY_RE.search(err_s):                    # 生成先に届かない・混んでいる（通信の失敗・入口の 502〜504・429）：作り直しの回数に数えず、1 分待って送り直す
                        st.update(status="waiting", attempts=max(0, st["attempts"] - 1), retry_after=now + 60, reason="生成先に届かない: " + err_s[:50])
                        st["net_fails"] = int(st.get("net_fails") or 0) + 1
                        if int(st.get("net_fails") or 0) > 20:          # 20 分以上届かない
                            st.update(status="gave_up", reason="生成先に 20 分以上届かない")
                            _u_log(u, f"ビート {n}: 生成先に 20 分以上届かないのであきらめ")
                        else:
                            _u_log(u, f"ビート {n}: 生成先に届かないので 1 分待って送り直す（回数に数えない）")
                    elif st["attempts"] - int(st.get("made") or 0) <= u["max_retries"]:   # 一時的な失敗：アシストを呼ばず作り直す（本数を作るときは、できた本数を除いた失敗の回数で数える）
                        st.update(status="waiting", reason="失敗: " + err_s[:60])
                        _u_log(u, f"ビート {n}: 失敗したので作り直す")
                    else:
                        st.update(status="gave_up", reason="失敗が続いた: " + err_s[:60])
                elif ids and not ents and not (ids & J.running_entries(slug)):   # キューが消された（ジョブがまだ担当していれば、送った直後で保存の前なので待つ。43 ビートを同時に送り、保存の前に見た 10 ビートを 1 回目であきらめた）
                    st.update(status="gave_up", reason="キューが消された")
                elif not ids and float(st.get("started_at") or now) < BOOT_AT:   # 送る前にサーバーが止まった（再起動・電源オフでジョブが消えた）：回数に数えず送り直す（18:40 の電源オフで、送る途中の 18 ビートを再起動後に「生成を始められなかった」であきらめにし、全自動が止まった）
                    st.update(status="waiting", attempts=max(0, st["attempts"] - 1), started_at=None, reason="サーバーの停止で送れなかった: 送り直す")
                    _u_log(u, f"ビート {n}: 送る前にサーバーが止まった → 回数に数えず送り直す")
                elif not ids and now - (st.get("started_at") or now) > 600:   # ジョブが送信まで進まなかった
                    st.update(status="gave_up", reason="生成を始められなかった（ログを確認）")
                continue
            if st.get("fw_fix") and st.get("sent_at") and st["sent_at"] < BOOT_AT:   # FW の段で直している途中でサーバーが止まった：直し直す
                st.update(sent_at=None)
                if st["fw_fix"] == "rewrite":
                    st["rewrite"] = True
                st.pop("fw_fix", None)
                continue
            if st["status"] in ("reviewing", "fixing") and st.get("sent_at") and not st.get("fw_fix") and A.limit_failed_since(slug, st["sent_at"]):   # 送ったが AI の利用上限で届かなかった → 未送信に戻し、回復後に送り直す
                if not st.get("limit_noted"):
                    _u_log(u, f"ビート {n}: AI の利用上限で確認を頼めなかった → 回復したら頼み直す")
                st.update(sent_at=None, limit_noted=True)
                continue
            if st["status"] in ("reviewing", "fixing") and st.get("sent_at") and now - st["sent_at"] > REVIEW_MAX_AGE:
                st.update(status=("unreviewed" if st["status"] == "reviewing" else "gave_up"), reason="アシストの判定が 30 分来なかった")
                _u_log(u, f"ビート {n}: 判定が来なかった")
        fwd = FW.of(pj) if FW.framework_of(pj) else None
        fw_q_on = bool(fwd and FW.has_review(fwd))
        if fw_q_on:                                                    # フレームワークの作品で審査の段があれば、版の確認はアシストでなく審査の段
            busy = sum(1 for (s_, _c, _v) in _fw_q_busy if s_ == slug)
            for n_s, st in sorted(u["cuts"].items(), key=_u_order):
                if st["status"] != "reviewing" or st.get("fw_q_failed"):
                    continue
                if st.get("fw_q") and st.get("sent_at") and st["sent_at"] < BOOT_AT:   # 流している途中でサーバーが止まった：流し直す
                    st["sent_at"] = None
                if st.get("sent_at") or busy >= FW_Q_PARALLEL:
                    continue
                st.update(sent_at=now, fw_q=True)
                st.pop("limit_noted", None)
                _u_log(u, f"ビート {n_s}: 版 v{st['ver']} を審査の段にかける")
                actions["fw_review"].append((st.get("cid"), int(st["ver"]), st["attempts"] <= u["max_retries"]))
                busy += 1
        if fw_on:                                                      # フレームワークの作品の直し（FW の段がすべて受け持つ）：
            for n_s, st in sorted(u["cuts"].items(), key=_u_order):     # 止まったビート → 演技の欄・生成プロンプトの段／作り直し上限 → 生成プロンプトの段で白紙から／断られた → プロンプトの点検の段
                if st.get("sent_at") or st["status"] not in ("reviewing", "fixing") or st.get("user_fix"):
                    continue                                            # 人の「こう直して」は会話（FW の会話の設定）で受ける
                if st["status"] == "reviewing":
                    if fw_q_on and not st.get("fw_q_failed"):
                        continue                                        # 審査の段の空きを待つ
                    if fw_q_on and not st.get("fw_q_again"):            # 審査の段が流せなかった：もう 1 回
                        st.update(fw_q_failed=False, fw_q_again=True)
                        _u_log(u, f"ビート {n_s}: 審査の段をもう 1 回流す")
                    else:                                               # 2 回流せなかった・審査の段が無い FW：確かめないまま（止めて知らせる）
                        st.update(status="unreviewed", reason="審査の段が流せなかった（未確認のまま）" if fw_q_on else "このフレームワークには審査の段が無い（未確認のまま）")
                        _u_log(u, f"ビート {n_s}: " + st["reason"])
                    continue
                kind = "rewrite" if st.pop("rewrite", None) else "check" if (st.get("error") or "").startswith("検証エラー") else "refused"
                st.update(sent_at=now, fw_fix=kind)
                actions["fw_fix"].append((st.get("cid"), int(n_s), kind, {"error": st.get("error") or st.get("reason") or "",
                                                                           "history": _verdict_history(pj, n_s) if kind == "rewrite" else ""}))
                _u_log(u, f"ビート {n_s}: " + {"rewrite": "生成プロンプトの段に白紙から書き直させる", "check": "止まった所を FW の段で直す", "refused": "断られた文をプロンプトの点検の段で言い換える"}[kind])
        # 依頼の送信（作品ごとに 1 周 1 件。アシストが空いているときだけ。AI の利用上限中は回復まで待つ）
        if not A.running(slug) and not _blocking_job(slug) and not A.limit_until():
            for n_s, st in sorted(u["cuts"].items(), key=_u_order):
                if fw_on and not (st["status"] == "fixing" and st.get("user_fix")):
                    continue                                            # フレームワークの作品は上の FW の段が受け持つ（人の「こう直して」だけ会話へ）
                if st["status"] == "reviewing" and fw_q_on and not st.get("fw_q_failed"):
                    continue                                            # 審査の段の空きを待つ版（以前は審査の段が埋まっている間の版がアシストの確認に流れた）
                if st["status"] in ("reviewing", "fixing") and not st.get("sent_at"):
                    lbl = f"{P.beat_label(pj, n_s)}（番号 {n_s}）"
                    if st["status"] == "reviewing":
                        text = f"{lbl} の版 v{st['ver']} を確認して"
                        if (u.get("scope") or "full") == "lite":
                            text += (f"{A.LITE_MARK}③映る人・⑩崩れ・⑪セリフだけを見て、×が無ければ python -m motto_studio verdict {slug} --cut {n_s} --ver {st['ver']} --good、"
                                     f"×があれば --retry \"理由\"。check-video は --scope lite で実行する）")
                        elif (st.get("best") or {}).get("ver"):
                            text += f"（使える版 v{st['best']['ver']} を採用中。それより良ければ --good か --ok、同じか劣るなら --retry \"前の版のほうが良い\"）"
                        text += _verdict_history(pj, n_s, st.get("ver"))      # 確認は短い会話なので、このビートのこれまでの判定を添える（同じ失敗が続いたら違う直しを選ぶため）
                    elif st.get("rewrite"):                           # 作り直し上限のビートを、プロンプトの白紙からの書き直しで
                        text = (f"{lbl} は作り直しを重ねても直りませんでした。これまでの判定：{_verdict_history(pj, n_s) or '（記録なし）'}。"
                                f"このビートの生成プロンプト（prompt_en）を白紙から書き直してください：python -m motto_studio beat-get {slug} --cut {n_s} で脚本の行・演出表・前後のつながりを読み、"
                                "前のプロンプトの構図・動作・カットの割り方を繰り返さず、上の失敗が起きない書き方を、決まり（仕上げの札）に沿って考え直す（例：最初が引きなら、最初のカットの動作と構図から見直す。机の上の手元の動作・最初のカットの寄りは使わない）。"
                                f"python -m motto_studio beat-set で prompt_en を丸ごと置き換え（演出表 plan も合わせる）、validate のエラー 0 を確かめてから python -m motto_studio verdict {slug} --cut {n_s} --retry \"書き直した：要点\" を出してください。"
                                "返事は「済み」の 1 行だけ。")
                        st.pop("rewrite", None)
                        st["sent_at"] = now
                        st.pop("limit_noted", None)
                        actions["send"].append((st.get("cid"), text, "rewrite"))
                        break
                    elif st.get("user_fix"):                          # Motto Studio Shot：ユーザーの「こう直して」
                        text = (f"{lbl} の生成がユーザーの指示で作り直しになりました。指示：「{st['user_fix']}」。"
                                f"直す前に python -m motto_studio check-video {slug} --cut {n_s} で今の版を見て、指示の所で何が起きているか・その原因（どのカットの何の文か、カットの秒か、脚本の行か）を確かめてから、"
                                f"原因の所（生成プロンプトの文・カットの秒・必要なら脚本の行）を直して python -m motto_studio verdict {slug} --cut {n_s} --retry \"ユーザーの指示: 要点\" を出してください。直せないなら --ok \"直せない：理由\"")
                        st.pop("user_fix", None)
                    else:
                        text = (f"{lbl} の生成が{'検証エラーで止まりました' if (st.get('error') or '').startswith('検証エラー') else 'ブロックされました'}（{(st.get('error') or '')[:300]}）。"
                                + f"プロンプトか脚本を直して python -m motto_studio verdict {slug} --cut {n_s} --retry \"理由\" を出してください。直せないなら --ok \"直せない：理由\"")
                    st["sent_at"] = now
                    st.pop("limit_noted", None)
                    actions["send"].append((st.get("cid"), text))
                    break
        # 生成の起動：順番待ち（非優先の段）に入れるだけで、送り出しは _dispatch_tick が空きを見て 1 本ずつ行う。
        # 作品ごとに出しておく本数は max_parallel まで（多く積むと作り直しの分が後ろに回る）
        running = sum(1 for st in u["cuts"].values() if st.get("status") == "generating")
        limit = u["max_parallel"]
        u.pop("office_wait", None)                                     # 以前の「全体の上限で空き待ち」の印（今は順番待ちが受け持つ）
        for n_s, st in sorted(u["cuts"].items(), key=lambda kv: (int(kv[1].get("made") or 0), _u_order(kv))):   # 作った本数の少ないビートから（何本も作るとき、1 ビートに偏らないように）
            if running >= limit:
                break
            if st["status"] != "waiting":
                continue
            if st.get("retry_after") and now < float(st["retry_after"]):   # 通信の失敗のあとは少し待つ
                continue
            n = int(n_s)
            cm = M.cut_model(pj, cuts_by_n[n])                          # ビートで別のモデルを指定していればそのモデル
            errs, _ = P.validate(pj, for_generation=True, model_max_refs=cm.max_refs, allowed_seconds=M.allowed_seconds(cm),
                                 board_only_model=bool(cm.i2v_endpoint), japanese_prompt_ok=cm.japanese_prompt_ok)
            mine = [x for x in errs if x.startswith(f"カット {n}: ")]
            if mine:
                st["fix_count"] = int(st.get("fix_count") or 0) + 1        # 修正依頼の回数（直らない検証エラーで 5 秒ごとに依頼し続けていた）
                if st["fix_count"] > 3:
                    st.update(status="gave_up", reason="検証エラーが直らない: " + " / ".join(mine)[:80])
                    _u_log(u, f"ビート {n}: 検証エラーが 3 回直らないのであきらめ")
                    continue
                st.update(status="fixing", sent_at=None, error="検証エラー: " + " / ".join(mine)[:400])
                _u_log(u, f"ビート {n}: 検証エラーがあるので先に" + ("FW の段で直す" if fw_on else "アシストに直させる") + f"（{st['fix_count']} 回目）")
                continue
            if F.MODE == "real":
                est = M.estimate_video_usd(cm, M.resolution_for(pj, cm, cuts_by_n[n]), M.cut_seconds(pj, cm, cuts_by_n[n])) * DUB.gens(pj, cuts_by_n[n])   # 声を重ねるビートは 2 本分
                if F.spent_usd(pj) + est > float(pj["settings"].get("budget_usd", 0)):
                    st.update(status="gave_up", reason="予算を超える")
                    _u_log(u, f"ビート {n}: 予算を超えるので送らない")
                    continue
            try:                                                           # v2：依頼した人の月の上限
                U.check(U.payer_of(pj.get("slug"), u.get("user")), mode=F.MODE)   # 上限は作品の持ち主のもの
            except U.QuotaError as e:
                st.update(status="gave_up", reason=str(e)[:80])
                _u_log(u, f"ビート {n}: 月の上限を超えるので送らない")
                continue
            st.update(status="generating", attempts=st["attempts"] + 1, entry_ids=[], started_at=now, ver=None)
            ids = video.enqueue_local(pj, [n], cm, batch=True, by=u.get("user"), save=False)   # この更新の中で順番待ちに入れる（id をその場で記録できる。取りこぼさない）
            st["entry_ids"] = list(ids)
            _u_log(u, f"ビート {n}: 順番待ちに入れた（{st['attempts']} 回目）")
            actions["kick"] = True
            running += 1
        actions["gave_up"] = [{"n": int(k), "beat": P.beat_label(pj, int(k)) if int(k) in cuts_by_n else f"ビート {k}", "ep": u.get("ep"), "title": pj.get("title_ja"),
                               "reason": s.get("reason"), "attempts": s.get("attempts")}
                              for k, s in u["cuts"].items() if k.isdigit() and s.get("status") == "gave_up" and before.get(k) != "gave_up"]
        th = u.setdefault("through", {"stage": None, "sent_at": None})
        if not any(st["status"] in U_ACTIVE for st in u["cuts"].values()) and th.get("stage") == "sent":
            if th.get("sent_at") and A.limit_failed_since(slug, th["sent_at"]):
                th.update(stage=None, sent_at=None)
                _u_log(u, "通し確認は AI の利用上限で届かなかった → 回復したら頼み直す")
            elif th.get("sent_at") and now - th["sent_at"] > THROUGH_MAX_AGE:
                th.update(stage="done")
                _u_log(u, "通し確認の返事が 30 分来なかったので終わりにする")
            return
        if not any(st["status"] in U_ACTIVE for st in u["cuts"].values()) and th.get("stage") is None:   # 全ビートが終わった → 1 回だけ通し確認
            oks = [n_s for n_s, st in u["cuts"].items() if st["status"] == "ok" and n_s.isdigit()]
            fwd = FW.of(pj) if FW.framework_of(pj) else None
            if len(oks) < 2 or (u.get("scope") or "full") in ("lite", "off") or fwd:   # フレームワークの作品は通し確認をしない（審査の段が版ごとに見る。一般のアシストに頼まない）   # lite・off では通し確認を省く（ビートごとの確認で参照どおりの人か・崩れを見ているため）。審査の段のあるフレームワークも通しの審査は置かない（設計）
                th.update(stage="done")
            elif not A.running(slug) and not _blocking_job(slug) and not A.limit_until():
                th.update(stage="sent", sent_at=now)
                _u_log(u, "全ビートが終わった → 通し確認をアシストに依頼")
                actions["through"] = (u.get("ep"), sorted(int(x) for x in oks))
                return
            else:
                return
        if not any(st["status"] in U_ACTIVE for st in u["cuts"].values()):   # 終了
            u["active"] = False
            u["finished_at"] = now
            if (u.get("scope") or "full") == "off":                   # 確認しない：まとめもアシストに頼まない（AI を使わない）
                u["summary_sent"] = True
                u["summary_sent_at"] = now
                _u_log(u, "すべて終わった（確認しない設定なので、まとめはアシストに頼まない）")
            else:
                _u_log(u, "すべて終わった → まとめを記録に残す" if FW.framework_of(pj) else "すべて終わった → まとめをアシストに依頼")   # FW の作品はアシストに頼まない（_unattended_send_summary）
                actions["summary"] = _unattended_table(u, pj)
            vals = [st.get("status") for st in u["cuts"].values()]
            goods = sum(1 for st in u["cuts"].values() if st.get("status") == "ok" and (st.get("best") or {}).get("grade") == "good")
            actions["notify"] = (u.get("user"), f"{pj.get('title_ja') or slug}：OK {vals.count('ok')} / {len(vals)} ビート（良い {goods}）" + (f"・あきらめ {vals.count('gave_up')}" if vals.count("gave_up") else "") + (f"・未確認 {vals.count('unreviewed')}" if vals.count("unreviewed") else ""))
    P.update_fresh(slug, _f)
    for g in actions.get("gave_up") or []:                           # 生成できなかった記録（あとで直し方を考えるため）
        FL.record("gave_up", slug=slug, **g)
    if actions["kick"]:                                              # 順番待ちに入れた → すぐ送り出しを試す
        _queue_cache["at"] = 0
        kick_dispatch()
    starter = None                                                   # 全ビート一括動画生成を始めた人（費用の記録用）
    if actions["start"]:
        uid = (P.load(slug).get("unattended") or {}).get("user")
        starter = AUTH.public(AUTH.get_user(uid)) if uid else None
    for n, cid, mkey in actions["start"]:
        def _rec(own, cid=cid):
            def _g(pj):
                st = _u_state(pj, cid)
                if st is not None:
                    st["entry_ids"] = sorted(set(st.get("entry_ids") or []) | set(own))
            P.update_fresh(slug, _g)
        try:
            _start_video_job(slug, [n], on_own_extra=_rec, user=starter, batch=True, model_key=mkey)
        except Exception as e:
            def _h(pj, cid=cid, e=e):
                st = _u_state(pj, cid)
                if st is not None:
                    st.update(status="gave_up", reason=f"起動失敗: {e}")
            P.update_fresh(slug, _h)
    for cid, ver, can_retry in actions["fw_review"]:
        _fw_review_async(slug, cid, ver, can_retry)
    for cid, n, kind, info in actions["fw_fix"]:
        threading.Thread(target=_fw_fix_run, args=(slug, cid, n, kind, info), daemon=True).start()
    for cid, text, *mode in actions["send"]:
        try:
            if mode and mode[0] == "rewrite":                          # 白紙からの書き直しは、生成プロンプトを書く段階（仕上げ）の決まりと会話で
                A.send(slug, text, context="全ビート一括動画生成（ユーザーは見ていません。質問せず、必ず verdict を出す）", label="一括生成：プロンプトを書き直す",
                       new_session=True, stage="finish", model=A.PROMPT_MODEL)
                continue
            A.send(slug, text, context="全ビート一括動画生成（ユーザーは見ていません。質問せず、必ず verdict を出す）", label="一括生成：" + text.split("\n")[0][:40], fresh=True)   # 確認も直しの依頼も短い会話で（直しを作品の長い会話に送ると、毎回 約 11 万トークンを読み込み直していた）
        except Exception as e:
            print(f"[一括] {slug}: 依頼を送れませんでした（{e}）", flush=True)
            def _r(pj, cid=cid):
                st = _u_state(pj, cid)
                if st is not None:
                    st["sent_at"] = None
            P.update_fresh(slug, _r)
    if actions["through"]:
        ep_id, oks = actions["through"]
        text = (f"全ビートの動画ができました。第 {P.episode_no(P.load(slug), ep_id)} 話を通しで確認してください：python -m motto_studio check-episode {slug} --ep {ep_id} を実行し、"
                "できたコマ並べ（各ビートの最初・各カット・最後のコマ。全部の枚を Read で見る。飛ばさない）と報告（ビートごとのセリフ）を見て、前後のビートで 服・髪・時間帯（昼夜）・座る/立つ・持ち物・左右の位置 が食い違うビートと、前から順に見て話がつながらないビート（セリフが指す出来事・物がそれより前に映っていない・大きな出来事のあとに反応が無い・誰がどこにいるか分からない）だけ "
                f"python -m motto_studio verdict {slug} --cut N --retry \"理由\" を出し（プロンプトの該当カットを先に直す）、"
                f"最後に必ず python -m motto_studio verdict {slug} --through-done \"一言\" を実行してください。食い違いが無ければ --through-done だけ。")
        try:
            A.send(slug, text, context="全ビート一括動画生成（通し確認。ユーザーは見ていません。質問せず、必ず --through-done で終える）", label="一括生成：通し確認", fresh=True)
        except Exception as e:
            print(f"[一括] {slug}: 通し確認を送れませんでした（{e}）", flush=True)
            P.update_fresh(slug, lambda pj: (pj.get("unattended") or {}).get("through", {}).update(stage=None, sent_at=None))
    if actions["summary"] is not None:
        _unattended_send_summary(slug, actions["summary"])
    if actions["notify"]:                                             # 始めた人に「終わった」を通知
        uid, body = actions["notify"]
        if uid or not AUTH.enabled():
            try:
                short = P.is_short(P.load(slug))
            except Exception:
                short = False
            pj_n = P.load(slug) if short else None
            if short and (pj_n.get("short_fix") or {}).get("active"):
                pass                                                   # 直しの最中：まとめて 1 回（_short_fix_tick）
            elif short:                                                # Motto Studio Shot：ここが唯一の通知
                ep_done = (pj_n.get("unattended") or {}).get("ep")
                _short_autojoin(slug, ep_done)
                ap_n = pj_n.get("autopilot") or {}
                ap_eps, ap_i = list(ap_n.get("eps") or []), int(ap_n.get("i") or 0)
                byid = {e["id"]: e for e in pj_n.get("episodes") or []}
                ap_eps = ap_eps[:ap_i + 1] + [e for e in ap_eps[ap_i + 1:] if e in byid and not beyond_limit(pj_n, byid[e])]   # 作る話数の先の話は作らないので、待たずにここで知らせる
                if ap_n.get("active") and ap_i + 1 < len(ap_eps):      # 複数話：まだ次の話がある → 知らせは全部できてから 1 回
                    print(f"[Shot] {slug}: {P.ep_name(pj_n, P.episode_no(pj_n, ep_done))}ができた（知らせは全部の話ができてから）", flush=True)
                else:
                    if len(pj_n.get("episodes") or []) > 1:            # どの話ができたかを書く（このとき作った話が複数なら「第 1〜3 話」）
                        ns = [P.episode_no(pj_n, e) for e in (ap_eps if ap_n.get("active") and ap_eps else [ep_done]) if e]
                        ns = sorted(n for n in ns if n)
                        if len(ns) > 1:                                # まとめて作った話の合計（最後の話の数だけだと 3 話ぶんに見えない）
                            ids = set(ap_eps)
                            cs = [c for c in pj_n.get("cuts") or [] if c.get("episode") in ids]
                            okn = sum(1 for c in cs if P.selected_version(c, "video") is not None)
                            body = f"第 {ns[0]}〜{ns[-1]} 話：{pj_n.get('title_ja') or slug}：{okn} / {len(cs)} ビートできました"
                        elif ns:
                            body = f"第 {ns[0]} 話：" + body
                    NT.push(uid, "short_done", "動画ができました", body, slug=slug)
            else:
                NT.push(uid, "batch_done", "一括生成が終わりました", body, slug=slug)


def _unattended_send_summary(slug, table):
    try:
        fw = FW.framework_of(P.load(slug))
    except Exception:
        fw = None
    if fw:                                                             # フレームワークの作品：まとめは表を記録に残すだけ（一般のアシストに頼まない）
        P.log_activity(slug, "一括生成のまとめ", table, user=None, source="一括生成")
        P.update_fresh(slug, lambda pj: (pj.get("unattended") or {}).update(summary_sent=True, summary_sent_at=time.time()))
        return
    if A.running(slug) or _blocking_job(slug) or A.limit_until():      # AI の利用上限中は回復まで待つ
        return
    try:
        A.send(slug, "全ビート一括動画生成が終わりました。次の結果表をもとに、10 行以内で報告してください（ビートごとの結果・作り直した回数の合計・残った問題・次にユーザーがすること）。\n" + table,
               context="全ビート一括動画生成のまとめ", label="全ビート一括動画生成のまとめ", fresh=True)   # 仕上げの会話を開き直すと、切れたキャッシュ約 10 万トークンを書き直して 10 行を書いていた（1 話 0.2〜0.3 ドル）。短い会話で
    except Exception as e:
        print(f"[一括] {slug}: まとめを送れませんでした（{e}）", flush=True)
        return
    def _f(pj):
        if pj.get("unattended"):
            pj["unattended"]["summary_sent"] = True
            pj["unattended"]["summary_sent_at"] = time.time()
    P.update_fresh(slug, _f)


def _verdict_history(pj, n, cur_ver=None):
    """そのビートの、これまでの版の判定（確認を短い会話で頼むときに添える。前の会話を覚えていないため）"""
    try:
        cut = P.get_cut(pj, int(n))
    except Exception:
        return ""
    rows = []
    for i, v in enumerate((cut.get("video") or {}).get("versions") or [], 1):
        vd = v.get("verdict") or {}
        if not vd or (cur_ver and i == int(cur_ver)):
            continue
        res = {"ok": {"good": "良い", "usable": "使える"}.get(vd.get("grade"), "OK"), "retry": "作り直し"}.get(vd.get("result"), vd.get("result") or "?")
        rows.append(f"v{i} {res}「{(vd.get('reason') or '')[:120]}」")
    return ("\nこのビートのこれまでの判定（古い順）：" + " ／ ".join(rows[-6:])) if rows else ""


def _unattended_tick():
    if not P.PROJECTS_DIR.exists():
        return
    for d in P.PROJECTS_DIR.iterdir():
        if not (d / "project.json").exists() or d.name.startswith("_"):
            continue
        try:
            u = _queue_rows(d.name)["unattended"]
            if not u:
                continue
            if u.get("active"):
                _unattended_step(d.name)
            elif u.get("finished_at") and not u.get("summary_sent"):
                _unattended_send_summary(d.name, _unattended_table(u, P.load(d.name)))
            elif u.get("summary_sent") and u.get("summary_sent_at") and (u.get("scope") or "full") != "off" and A.limit_failed_since(d.name, u["summary_sent_at"]):   # まとめが上限で届かなかった → 回復後に送り直す
                P.update_fresh(d.name, lambda pj: (pj.get("unattended") or {}).update(summary_sent=False, summary_sent_at=None))
        except Exception as e:
            print(f"[一括] {d.name}: エラー {e}", flush=True)


# ---------------------------------------------------------------- 全自動で動画まで（脚本ができたら、プロンプトを書くのと全ビートの動画生成を一気に）
# project["autopilot"]＝{active, eps, i, stage: prompts|generating, sends, user, started_at, reason, log}
# prompts：アシストにプロンプトを書かせる（仕上げの依頼。2 回まで）→ 素材の画像を確かめる（無ければ止めて知らせる）→ 全ビート一括動画生成を始める
# generating：一括生成が終わったら次の話へ。全部終わったら終了。全自動モードではアシストが脚本のあと python -m motto_studio autopilot を実行し、確認モードは画面のボタン
AUTOPILOT_MAX_SENDS = 2
MAKE_UNTIL_CHOICES = (1, 3, 5, 10)                                      # 作り始めるときに選べる「作る話数」


def make_until(pj):
    """全自動で作る最後の話の番号（settings.make_until）。無い・おかしな値は None＝最後の話まで（この設定より前の作品・API・原作の工場）"""
    try:
        n = int((pj.get("settings") or {}).get("make_until") or 0)
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def _ep_begun(pj, ep):
    """その話を作り始めているか（脚本・ビート・小説の下書き・フレームワークの済んだ段のどれかがある）。上限を下げても、作り始めた話は最後まで作る"""
    from . import judge as JG
    return bool(ep.get("scenes") or any(c.get("episode") == ep["id"] for c in pj.get("cuts") or []) or JG.novel_file(pj["slug"], ep["id"]).exists()
                or FW.ep_done(pj, ep["id"]))                               # フレームワークの段を 1 つでも済ませた話


def beyond_limit(pj, ep):
    """作る話数の先にあって、まだ作り始めていない話か（全自動はここで止まり、画面では押すと作る札になる）"""
    mu = make_until(pj)
    return bool(mu and int(ep.get("n") or 0) > mu and not _ep_begun(pj, ep))


def make_upto(pj, n, user=None):
    """第 n 話まで作る（P.update_fresh の中で呼ぶ）：作る話数を n に上げ、まだできていない第 n 話までの話を全自動に入れる（あとの話を押したらそこまで作る）。
    途中の話を飛ばすと話がつながらないので、押した話までの間の話も作る。戻り値は autopilot_start と同じ"""
    n = int(n)
    if n < 1 or not any(int(e.get("n") or 0) == n for e in pj.get("episodes") or []):
        raise ValueError(f"第 {n} 話はありません")
    old = make_until(pj) or 0
    raised = old < n
    if make_until(pj) is not None:
        pj.setdefault("settings", {})["make_until"] = max(old, n)
    eps = [e["id"] for e in pj.get("episodes") or [] if old < int(e.get("n") or 0) <= n and not _ep_begun(pj, e)]   # 前の上限の先で、まだ作り始めていない話（作り終えた話・止まった話は入れ直さない）
    if not eps:
        return "queued" if raised else "none"
    r = autopilot_start(pj, eps, user=user)
    return "queued" if r == "none" and raised else r              # 動いている全自動は ap["eps"] に全話を持っているので、上限を上げただけで先へ進む


def short_script_text(pj, ep):
    """Shot のシリーズで、番が来た話の脚本を書いてもらう依頼文。全体の構成（各話の題名・あらすじ）は最初の依頼で決めてある"""
    slug = pj["slug"]
    eps = pj.get("episodes") or []
    prev = next((e for e in reversed(eps) if e.get("n", 0) < ep.get("n", 0) and e.get("scenes")), None)
    nxt = next((e for e in eps if e.get("n", 0) == ep.get("n", 0) + 1), None)
    sec = int((pj.get("settings") or {}).get("target_seconds") or 120)
    if P.is_original(pj) and P.is_flow2(pj):                             # 原作から作る：この話のショートドラマの脚本を書く（前は原作の範囲をそのまま切り出し、場面を組む段が脚色まで背負っていた）
        plan = P.original_plan_section(slug, ep["n"], around=0)          # 読み解きとこの話の地図（100 話でもこの話の節だけ）
        return (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本を書いてください（原作から作る作品・全 {len(eps)} 話の続き。質問せずに進める）。"
                f"この話の題名「{ep.get('title_ja') or ''}」・あらすじ「{ep.get('summary_ja') or ''}」。"
                + (f"\n\n【読み解きとこの話の設計（drafts/original_plan.md から）】\n{plan}\n\n" if plan else "")
                + f"これは新しい会話で、前の話までの会話は引き継いでいない：全体の流れと前の話の要約は python -m motto_studio chapter-context {slug} {ep['n']} で読む"
                + (f"。前の話の脚本 projects/{slug}/drafts/novel_{prev['id']}.md を Read で読み、その終わりから続ける" if prev else "")
                + f"。原作 projects/{slug}/{P.ORIGINAL_FILE} は、設計の「原作の使う所」の文を Grep で探して、その前後を Read で読む（この話に使う出来事・セリフ・人物の様子を原作で確かめる）。"
                + "人物の呼び名は project.json の該当の所だけを読む（project.json を丸ごと読まない）。"
                + f"原作のカードの【各話の脚本】のとおりに、この話の脚本を Write で projects/{slug}/drafts/novel_{ep['id']}.md に書く。量は 1 話の分数のカードの目安に合わせる。"
                + "人物・舞台・小道具は今あるものを使い、脚本に出てきて足りなければ足す（日本語の設定だけ。name_ja は脚本の呼び名と一字も変えない）。"
                + "ほかの話は書き換えない。場面の書式に写す・novel-check・novel-split・sync-cuts・seconds・autopilot は実行しない（サーバーが続ける）。返事は「済み」の 1 行だけ。")
    return (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本を書いてください（全 {len(eps)} 話のシリーズの続き。質問せずに進める）。"
            f"この話の題名「{ep.get('title_ja') or ''}」・あらすじ「{ep.get('summary_ja') or ''}」に沿い、"
            + (f"前の話（{P.ep_name(pj, prev['n'])}「{prev.get('title_ja') or ''}」）の脚本の終わりから続ける。" if prev else "")
            + ((f"この話は 15 話の章の区切りなので、章の山場を描き、次の章へつながる大きな引きで終える（次の話は「{nxt.get('title_ja') or ''}」）。" if ep.get("n", 0) % 15 == 0 else f"次の話（「{nxt.get('title_ja') or ''}」）へつながる引きで終える。") if nxt else "最終話なので物語を締めくくる。")   # シリーズは 15 話で 1 章
            + f"これは新しい会話で、前の話までの会話は引き継いでいない：全体の流れと前の話の要約は python -m motto_studio chapter-context {slug} {ep['n']}、前の話の脚本は python -m motto_studio script {slug} --ep {prev['id'] if prev else ep['id']} で読み、人物の呼び名・作法は project.json の該当の所だけを読む（project.json を丸ごと読まない）。"
            + ("人物・舞台・小道具は今あるものを使い、足りなければ足す（日本語の設定だけ）。"
               + ("この話の長さは決めない。物語・ドラマとして伝えきるのに要る出来事を書く（引き延ばさない）。" if RP.length_free(pj) else f"この話はだいたい {sec // 60} 分：大筋の段で、入れる出来事をその長さで描き切れる量にし（1 話の分数のカード）、小説ではその出来事の反応・理由まで丁寧に書く（長さのために削らない。引き延ばさない）。") +
               f"まず筋の違う大筋を 3 案（drafts/outline_{ep['id']}_a.md・_b.md・_c.md）書いて python -m motto_studio pick-outline {slug} --ep {ep['id']} で一番面白い案を選び、選ばれた大筋を本当の小説（drafts/novel_{ep['id']}.md）にするところまで（場面は制作段階が小説から組む）（sync-cuts・seconds はしない。ビートは制作段階で作る）。"
               if P.is_flow2(pj) else
               f"人物・舞台・小道具は今あるものを使い、足りなければ足す（見た目は変えない）。この話だけ、だいたい {sec // 60} 分（{sec} 秒。30 秒ほどの前後はよい。それより長くなる分は、話の芯に効かない所から削る）の脚本とビートを書き、"
               f"python -m motto_studio sync-cuts {slug} でビートを作って validate でエラー 0 にする（" + FIX_HOW.format(slug=slug) + "）。")   # 新しい流れは脚本だけ
            + "ほかの話は書き換えない。autopilot は実行しない（サーバーが続ける）。返事は「済み」の 1 行だけ。")


FIX_HOW = ("検証の指摘の直し方（往復を減らす）：validate の指摘を全部読んでから、直しをまとめる。脚本の行は python -m motto_studio line-set {slug} --file drafts/lines_<話>.json（{{\"ep\": 話の id, \"lines\": [{{\"find\": 警告の「」の文, \"set\": {{項目: 値}}}}]}}）の 1 回、"
           "生成プロンプトは beat-set の 1 回で直す。Grep・Read で project.json の場所を探さない・Edit で 1 か所ずつ直さない。直さずに妥当とする指摘は python -m motto_studio ack {slug} \"指摘の文\" \"指摘の文\" … と validate の表示のまま並べて 1 回。"
           "互いに関係しない読み込み・コマンドは同じ応答で並べて呼ぶ。")   # トークンの節約：第 10 話の仕上げ 36 往復のうち、場所探し 11・ack の打ち直し 5


def beat_sec_issues(pj, ep):
    """新しい流れ：話 ep のビートの秒が、動画生成モデルの範囲（最短〜最長）を外れている所の一覧（日本語の文）"""
    vm = M.video_model(pj)
    lo, hi = P.beat_min_seconds(pj, float(vm.min_seconds)), float(P.beat_max_seconds(pj, ep))   # FW の limits.beat_seconds（書かなければモデルの最短〜今の最長）
    out = []
    for k, sc in enumerate(ep.get("scenes") or [], 1):
        for i, (_, secs) in enumerate(P.scene_shots(sc), 1):
            if secs > hi:
                out.append(f"シーン {k} のビート {i} が {secs:g} 秒（1 ビートの最長 {hi:g} 秒を超える）")
            elif secs and secs < lo:
                out.append(f"シーン {k} のビート {i} が {secs:g} 秒（{vm.name_ja} の最短 {lo:g} 秒より短い）")
    return out


def original_notes_text(pj, part, n_parts):
    """原作から作る作品の最初の段 ①：第 k 部の抜き書きの依頼文（1 部 1 会話。長さに関わらず自動で判別する）"""
    slug, k = pj["slug"], part["k"]
    return (f"[Motto Studio Shot] 原作の第 {k} 部（全 {n_parts} 部）の抜き書きを書いてください（原作から作る作品・質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：原作 projects/{slug}/{P.ORIGINAL_FILE} の第 {k} 部だけを Read（offset={part['offset']}, limit={part['limit']}）で読む（約 {part['chars']:,} 字。ほかの部は読まない）。"
            + (f"前の部の抜き書き projects/{slug}/drafts/original_notes_{k - 1}.md の終わりだけを読み、人物の呼ばれ方を合わせる。" if k > 1 else "")
            + f"原作のカードの抜き書きの決まりのとおりに、Write で projects/{slug}/drafts/original_notes_{k}.md に書く（出来事の一覧は原作でその出来事が始まる文を一字も変えずに添える）。"
            "project.json は書き換えない。validate・autopilot は実行しない（サーバーが続ける）。")


def original_outline_text(pj, n_parts, fails=None):
    """核抽出の原作の作品の段 ①′：抜き書きから改編の大綱 drafts/original_outline.json を書く依頼文（
    点検（motto_studio/outline.py の check）に通らなかった所があれば、それを添えて直してもらう）"""
    slug = pj["slug"]
    omin = f"{float((pj.get('settings') or {}).get('target_seconds') or 120) / 60:g}"
    redo = OL.path(slug).exists()
    return (f"[Motto Studio Shot] 原作をショートドラマに改編する大綱を{'直して' if redo else '書いて'}ください（原作から作る作品・核抽出の改編・質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：脚本段階の原作のカードの【改編の大綱】の決まりのとおりに書く。抜き書き projects/{slug}/drafts/original_notes_1.md 〜 original_notes_{n_parts}.md を順に全部 Read で読む"
            f"（原作そのものは、evidence に写す文を確かめるときだけ Grep で探す。丸ごと読まない）。1 話の長さの目安は {omin} 分。"
            + (f"今の大綱 projects/{slug}/{OL.OUTLINE_FILE} を Read で読み、点検で通らなかった次の所を直す：\n" + "\n".join(f"- {x}" for x in (fails or [])[:30]) + "\n" if redo else "")
            + f"Write で projects/{slug}/{OL.OUTLINE_FILE} に JSON で書く（キー：core・keep[{{what,why,evidence}}]・cut[{{what,why}}]・merge[{{what,why}}]・"
            "characters[{id（C01…）,name,tier（lead・support・functional）,role,arc,from[…]}]・beats[{id（B01…）,type,weight（major・minor）,episode,setup,payoff}]・"
            "episodes[{ep,synopsis,hook,characters[id…],crowd_plan,warnings[…]}]・add[{what,why,for（心・予想・納得・先）,episode,uses[id…]}]（足しが要らなければ空の配列））。"
            f"書いたら python -m motto_studio adapt-check {slug} を実行し、問題 0 になるまで直す。読み解きと地図・project.json はまだ書かない（サーバーが続ける）。autopilot は実行しない。")


def original_plan_text(pj, n_parts):
    """原作から作る作品の最初の段 ②：抜き書きから読み解きと全話の設計（地図）を書き、episodes・題名・概要・人物・舞台・小道具を作る依頼文"""
    slug = pj["slug"]
    omin = f"{float((pj.get('settings') or {}).get('target_seconds') or 120) / 60:g}"   # 2 分半なら「2.5」（切り捨てて「2」と伝えていた）
    return (f"[Motto Studio Shot] 原作の読み解きと全話の設計を書いてください（原作から作る作品・質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：抜き書き projects/{slug}/drafts/original_notes_1.md 〜 original_notes_{n_parts}.md を順に全部 Read で読む（原作そのものは、原作の使う所の文を確かめるときだけ Grep で探す。丸ごと読まない）。"
            + (f"読み解きと設計 projects/{slug}/{P.ORIGINAL_PLAN_FILE} はもうあるので、読み直して（直す所があれば直し）、project.json の episodes と設定だけを書く。" if P.original_plan_file(slug).exists() else "")
            + f"原作のカードの【全話の設計】のとおりに、Write で projects/{slug}/{P.ORIGINAL_PLAN_FILE} に、冒頭の読み解き → 話ごとに「## 第N話」の見出しでその話の設計を書く"
            + (f"（核抽出の改編：先に改編の大綱 projects/{slug}/{OL.OUTLINE_FILE} を Read で読み、その話数・各話のあらすじ・見せ場・引きのとおりに設計する。読み解きの冒頭に大綱の核・削った線・合わせた人物を短く写す。大綱で削った線の出来事と人物は設計に入れない。1 話で描く量は 1 話の分数のカードの目安に合わせる）。"   # 核抽出の改編の大綱のあとに全話の設計を書く
               if P.is_adapted(pj) else
               f"（1 話は {omin} 分。1 話で描く量は 1 話の分数のカードの目安に合わせる。話数は見込みでよい）。")
            + "そのあと project.json に、区切った数だけ episodes（title_ja・summary_ja。twist は書かない）と、題名・概要・人物・舞台・小道具（原作に出てくるもの"
            + ("。人物は大綱の人物表のとおり：削った線だけの人は作らず、合わせた人物は 1 人にする" if P.is_adapted(pj) else "") + "。日本語の設定だけ。語り手が説明する場所も舞台にする）を書く。"
            f"各話の脚本はまだ書かない（サーバーが話ごとに頼む）。python -m motto_studio validate {slug} でエラー 0 にして終わる。autopilot は実行しない（サーバーが続ける）。")


def compose_text(pj, ep):
    """原作の作品：この話の脚本を場面の書式に写す依頼文（制作の準備の ⓪ だけ。写したあと、サーバーが話が伝わるかを確かめてから ①〜⑤ を頼む）"""
    slug = pj["slug"]
    return (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本を場面の書式に写してください（質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：この話の脚本は projects/{slug}/drafts/novel_{ep['id']}.md を Read で読み、素材は project.json の assets だけを読む（丸ごと何度も読まない）。"
            + (f"主な人物で、まだ紹介していない人：{'・'.join(P.intro_pending(pj, ep))}（この話で初めて映る人には、制作共通カードのとおり「紹介：名前｜ひと言」を書く）。" if P.intro_pending(pj, ep) else "")
            + f"制作共通カードの【小説から場面を組む】と原作のカードのとおりに、脚本の出来事・セリフ・順番を変えずに drafts/scenes_{ep['id']}.md に書き、"
            f"python -m motto_studio novel-check {slug} --ep {ep['id']} で抜けが無くなるまで直し、python -m motto_studio novel-split {slug} --ep {ep['id']} まで。"
            "素材の見た目・配置・行の欄・秒・ビートはまだしない（サーバーが話が伝わるかを確かめてから頼む）。autopilot は実行しない。")


def rewrite_text(pj, ep, why):
    """原作の作品：この話の脚本を書き直させる依頼文（話が伝わるかの関門で不合格・長さが大きく外れた）。why＝直す理由の文"""
    slug = pj["slug"]
    return (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本を書き直してください（原作から作る作品・質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：今の脚本 projects/{slug}/drafts/novel_{ep['id']}.md を Read で読む。"
            + (f"\n\n【読み解きとこの話の設計（drafts/original_plan.md から）】\n{P.original_plan_section(slug, ep['n'], around=0)}" if P.original_plan_file(slug).exists() else "")   # chapter-context は長編の章の文脈で、原作の設計は出さない
            + f"\n\n{why}\n\n"
            "原因になった所を書き換える（説明のセリフを上に足して埋めない）。原作のカードの【各話の脚本】のとおりに、Write で同じファイルに書き直す。"
            "場面の書式に写す・novel-check・novel-split・autopilot は実行しない（サーバーが続ける）。")


def prep_text(pj, ep):
    """新しい流れの「制作の準備」の依頼文：脚本を受け取り、素材の見た目・配置・行の欄・ビートを作る"""
    from . import judge as JG
    slug = pj["slug"]
    vm = M.video_model(pj)
    return (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の制作の準備をしてください（質問せずに進める。返事は「済み」の 1 行だけ）。"
            f"これは新しい会話：この話の小説は projects/{slug}/drafts/novel_{ep['id']}.md を Read で読み、素材は project.json の assets だけを読む（丸ごと何度も読まない）。"
            + (f"原作の作品：先に下の読み解きとこの話の設計を読み、見せ場・引き・次へ渡す事実が画で伝わるように準備する（脚本の出来事とセリフは変えない）。\n【読み解きとこの話の設計（drafts/original_plan.md から）】\n{P.original_plan_section(slug, ep['n'])}\n\n" if P.is_original(pj) and P.original_plan_file(slug).exists() else "")   # 地図の見せ場・引き・渡す事実を画とセリフで届ける
            + (f"主な人物で、まだ紹介していない人：{'・'.join(P.intro_pending(pj, ep))}（この話で初めて映る人には、制作共通カードのとおり「紹介：名前｜ひと言」を書く）。" if P.intro_pending(pj, ep) else "")   # 初めて登場する人物に紹介のカットを入れる
            + "指示書の「制作の準備」の順に、"
            + (f"⓪場面はもう組んであり、点検も済んでいる（drafts/scenes_{ep['id']}.md を Read で読むだけで、書き直さない。novel-check・novel-split もかけ直さない）" if ((ep.get("divide") or {}).get("of") or P.is_original(pj)) and not JG.compose_need(pj, ep["id"])   # 割った話は場面を組み直さない。原作の作品は写して関門を通ってから
               else f"⓪小説から場面を組む（制作共通カードの【小説から場面を組む】。drafts/scenes_{ep['id']}.md に書き、python -m motto_studio novel-check {slug} --ep {ep['id']} で抜けが無くなるまで直し、python -m motto_studio novel-split {slug} --ep {ep['id']}"
                    + ("。novel-split が「長い」と知らせたら、その手順のとおりに話を割り、割れたらそこで終える（①から先は、割った話ごとにサーバーが頼む）。「短い」と知らせたら、その手順のとおりに、次の話と合わせるか合わせないかを決める（合わせたらそこで終える。合わせた話は場面を組む所からもう一度頼まれる）" if P.is_original(pj) else "") + "）")
            + "①素材の見た目（日本語と英文）・舞台の配置と目印 ②シーンの配置 ③行の欄（読み・英訳・相手・視線・声・表情・速さ）"
            f" ④python -m motto_studio seconds {slug} --ep {ep['id']} --force でその話の行の秒の目安を入れ（--ep を付けないと、完成した話の秒まで上書きする）、話のきっかけの事件・要の出来事・見せ場と、それを受けた人の反応の地の文は、その出来事と受け取り方が画で伝わる秒を line-set の sec で入れてから"
            + ("（脚本の重さの秒の目安に合わせる）" if P.is_original(pj) else "（何も起きない待ちの画は目安のまま短く。テンポを落とさない）") + f"、shot_breaks でビートに分ける（1 ビートは {vm.name_ja} の {P.beat_min_seconds(pj, vm.min_seconds):g}〜{P.beat_max_seconds(pj, ep):g} 秒）"
            f" ⑤python -m motto_studio sync-cuts {slug} → validate のエラー 0。小説から組んだ場面を novel-split したあとは、出来事・セリフ・順番を変えない（変えてよいのは制作共通カードの【セリフを少し短くするとき】の手続きだけ）。"
            + (f"完成は必ず {P.length_band(pj)[0]:.0f}〜{P.length_band(pj)[1]:.0f} 秒の行の秒の合計にする（完成 2 分 30 秒〜3 分。必ず守る）：脚本の出来事とセリフは変えず、行の秒（見せ場の受けと間・つなぎの短さ）でそろえる。" if P.length_band(pj)
               else "脚本の出来事とセリフは変えない。" if P.is_original(pj)
               else "この話の 1 話の長さは決まっていない：小説の出来事を映像で伝えきるのに適切な長さを、制作の準備で決めて、その長さで場面と行の秒を組む（引き延ばさない）。" if RP.length_free(pj)
               else f"1 話の長さ（だいたい {int((pj.get('settings') or {}).get('target_seconds') or 120)} 秒）には、脚本段階で小説の出来事の量を合わせてある：長さのために小説の出来事・反応・セリフを削らない（引き延ばさない）。")   # 長さは書く前に合わせ、制作では削らない
            + "生成プロンプトはまだ書かない（次に「仕上げ」を頼む）。" + FIX_HOW.format(slug=slug))


def finish_text(pj, ep):
    """「仕上げる」の依頼文（画面の finishAsk と同じ中身）"""
    slug = pj["slug"]
    ns = ", ".join(str(c["n"]) for c in pj.get("cuts") or [] if c.get("episode") == ep["id"])
    short = P.is_short(pj)                                              # Shot：使う人は会話を見ないので報告は書かせない（トークンの節約）
    return (f"{P.ep_name(pj, ep['n'])}を仕上げてください（確認なしで全部直し、{'返事は「済み」の 1 行だけ' if short else '最後に直した箇所を番号で報告'}）："
            + (f"（新しい会話：この話のビート・脚本の行・演出は python -m motto_studio beat-get {slug} --ep {ep['id']} で読み、project.json を丸ごと読まない。"
               "生成プロンプトは送る英語版 prompt_en だけを書き、日本語版 prompt_ja は書かない（空のまま。Shot の画面には出ない）。prompt_en の各カットに On screen: を書く）" if short else "")   # 日本語版を書く分の出力と往復を減らす
            + f"①python -m motto_studio validate {slug} の{P.ep_name(pj, ep['n'])}とそのビート"
            + (f"（cuts[].n = {ns}）" if ns else "") + "に関する警告・エラーをすべて解消する" + ("（原作の作品：原作のセリフ・動き・間を変えないと消えない警告は、変えずに python -m motto_studio ack で残す）" if P.is_original(pj) else "") + "（読み speech／演技 to・voice_en・face_en／英訳 en／配置 blocking・blocking_en／伝達表の因果の行／ビートの秒数／舞台のアンカー）"
            + FIX_HOW.format(slug=slug) +
            f" ②ビートが無ければ python -m motto_studio sync-cuts {slug} で作る ③プロンプトが無いビートは連続性表を作ってから "
            + ("prompt_en（各カットに「On screen:」。prompt_ja は書かない）" if short else "prompt_ja と prompt_en（各カットに「映る:」／「On screen:」）") +
            "を書き、英語版が古いビートは更新する ④もう一度 validate してエラー 0 を確認する。"
            + ("" if short else "最後の報告では、このあと動画づくりが進むとは書かない（素材の画像が無いと一括生成は止まる。進めるかは画面が決める）。"
                             "画像の無い素材（人物の外見も含む）があれば名前をすべて挙げ、画像を作ってから一括生成を押すよう書く。"))   # Shot は素材の画像をサーバーが作る


def _ap_log(ap, text):
    ap.setdefault("log", []).append({"t": time.strftime("%m-%d %H:%M:%S"), "text": text})
    del ap["log"][:-100]
    print(f"[全自動] {text}", flush=True)


def assist_missing(pj=None):
    """全自動に要る言語モデルの送り先のうち、使えるアカウント（キーの入った有効な物・環境変数の物）が無い物の名前。空なら始められる。
    フレームワークの作品は段の送り先（framework.step_route。段にモデルが無ければ管理画面 ② の割り当て）だけを見る：全自動は段の送り先だけで動くので、使わない送り先の鍵は求めない。
    それ以外の作品（pj なしも）は管理画面 ② の会話と脚本の割り当て。"""
    if F.MODE != "real" or A.MODE != "real":
        return []
    from . import llm as L
    d = FW.of(pj) if FW.framework_of(pj) else None
    if d:
        provs = {((m or {}).get("provider") or L.route(route)["provider"]) for route, m in (FW.step_route(d, s) for s in d.get("steps") or [])}
    else:
        provs = {L.route(t)["provider"] for t in ("assist.chat", "assist.script")}
    out = []
    for p in sorted(provs):
        if p in L.PROVIDERS and not L.account_for(p):
            out.append(L.PROVIDERS[p]["label"]["ja"])
        elif p not in L.PROVIDERS:                                       # 今は無い送り先を書いた古い段：使えるアカウントが無いのと同じ扱いで止める
            out.append(str(p))
    return out


def assist_ready(pj=None):
    """全自動に使うアシストが動けるか（assist_missing が空か）"""
    return not assist_missing(pj)


def assist_missing_text(missing, what="「一括生成」"):
    """使えるアカウントが足りないときに見せる文（足りない送り先の名前入り）"""
    names = "・".join(missing)
    return f"{what}には {names} のアカウントが必要です。管理者が管理画面の「AI」で {names} のアカウント（API キー）を登録してください"


def start_pipeline(slug):
    """v2：作品の全自動（原作の読み解き → 脚本 → 素材 → 動画）を始める。画面の「作り始める」のあとの POST /autopilot {op:start} と同じ。
    戻り値 "start"｜"queued"｜"none"。始められなければ ValueError"""
    missing = assist_missing(P.load(slug))
    if missing:
        raise ValueError(assist_missing_text(missing))
    res = {}
    P.update_fresh(slug, lambda pj2: res.update(r=autopilot_start(pj2, None, user=AUTH.current_id())))
    if res.get("r") == "start":
        threading.Thread(target=_autopilot_step, args=(slug,), daemon=True).start()
        _log(slug, "一括生成を始めた", "")
    return res.get("r")


def autopilot_start(pj, eps, user=None, max_retries=3, redo_all=False):
    """全自動（動画まで）を始める印を付ける（P.update_fresh の中で呼ぶ）。eps は話の id の一覧（空なら脚本のある話すべて）。
    すでに動いていれば、まだ済んでいない話を順番待ちに足す（複数の話を続けて押したら順に作る）。戻り値は "start" か "queued"（足した話が無ければ "none"）"""
    explicit = bool(eps)                                                 # 話を指定して頼まれたか（指定なしで、すでに動いていれば何も足さない。第 1 話だけの全自動の途中で、アシストが制作の準備の最後に打つ指定なしの autopilot が全 43 話を順番待ちに足した）
    mu = make_until(pj)
    if explicit and mu:                                                  # 話を指定して頼まれた：作る話数の先の話なら、その話まで作る話数を上げる（上げないと始めてすぐ止まる）
        top = max([int(e.get("n") or 0) for e in pj.get("episodes") or [] if e["id"] in eps] or [0])
        if top > mu:
            pj["settings"]["make_until"] = top
    ap0 = pj.get("autopilot")
    if not explicit and ap0 and ap0.get("active"):
        return "none"
    if not eps and P.is_short(pj):                                       # Shot のシリーズ：脚本がまだの話も順番に入れる（全体の構成 → 1 話ずつ脚本。番が来たら脚本を頼む）
        eps = [x["id"] for x in pj.get("episodes") or []]
    eps = [e for e in (eps or [x["id"] for x in pj.get("episodes") or [] if x.get("scenes")]) if any(x["id"] == e for x in pj.get("episodes") or [])]
    if not eps:
        if P.is_original(pj) and not P.original_plan_file(pj["slug"]).exists():   # 原作から作る作品は、読み解きの前でも始められる（抜き書き → 読み解きと地図 → 話が並ぶ）
            eps = [x["id"] for x in pj.get("episodes") or []]
        else:
            raise ValueError("脚本のある話がありません")
    if P.is_short(pj) and not FW.framework_of(pj):                        # Shot：別の目の手順（大筋 3 案・比べ合い・批評・つじつま・予想・立場）を通っていない脚本では始めない。フレームワークの作品はフレームワークの段で書く
        from . import judge as JG
        for e in eps:
            epo = next(x for x in pj["episodes"] if x["id"] == e)
            if not (epo.get("scenes") or (P.is_flow2(pj) and JG.novel_file(pj["slug"], e).exists())):
                continue
            if P.is_flow2(pj) and any(c.get("episode") == e for c in pj.get("cuts") or []):
                continue                                                # 新しい流れ：ビートを作った話は脚本段階の確かめを済ませている（制作の準備でセリフを少し短くしても、もう一度求めない）
            need = JG.writing_evidence(pj, e)
            if need:
                raise ValueError(f"{P.ep_name(pj, epo['n'])}の脚本は、まだ別の目の手順を通っていません。次を済ませて（出た指摘を本文に反映して）から、もう一度 autopilot を実行してください：\n" + JG.evidence_text(pj, e, need))
    n_of = {x["id"]: x["n"] for x in pj.get("episodes") or []}
    ap = pj.get("autopilot")
    if ap and ap.get("active"):
        rest = ap["eps"][ap.get("i", 0):]
        add = [e for e in eps if e not in rest]
        if add:
            ap["eps"] = ap["eps"] + add
            _ap_log(ap, "順番待ちに足した（" + "、".join(f"{P.ep_name(pj, n_of[e])}" for e in add) + "）")
        return "queued" if add else "none"
    pj.pop("short_nudge", None)                                         # 動画へ進んだら「続けて」の回数を戻す（次の話でまた止まったら、また 2 回まで頼む）
    pj["autopilot"] = {"active": True, "eps": eps, "i": 0, "stage": "prompts", "sends": 0, "sent_at": None, "user": user,
                       "max_retries": max(0, min(int(max_retries), 5)), "redo_all": bool(redo_all),       # 「一括生成」のダイアログの選択
                       "started_at": time.time(), "reason": "", "log": []}
    if P.is_original(pj) and P.original_plan_file(pj["slug"]).exists() and any(e.get("summary_ja") or e.get("original_range") for e in pj.get("episodes") or []):
        pj["autopilot"]["orig_planned"] = True                          # 地図ができた後に始めたときは、選んだ話だけ（全話へ広げるのは地図の前に始めたときだけ）
    _ap_log(pj["autopilot"], "開始（" + ("、".join(f"{P.ep_name(pj, n_of[e])}" for e in eps) if eps else "原作を読み解いて話に分けてから全話") + "）")
    return "start"


def _ap_new_session(pj, ap, ep, kind):
    """Shot：話ごと・作業ごとに作品の会話を新しく始めるか（P.update_fresh の中で呼ぶ。kind＝script｜finish）。
    全話を 1 つの会話で書くと、1 往復ごとに約 11 万トークンを読み直し、要約も 7 話で 18 回起きていた。
    脚本は 2 話目から新しい会話（1 話目は最初の依頼の会話のまま）。生成プロンプトはどの話も新しい会話（脚本を書いた会話を続けると、
    書き方の決まり・前の話の脚本などで始めから約 14 万トークンあり、試験の第 9 話で生成プロンプトの往復の半分以上がそれを読み直していた）"""
    key = f"{ep['id']}:{kind}"
    if not P.is_short(pj) or ap.get("sess_ep") == key:
        return False
    ap["sess_ep"] = key
    if kind == "script" and ep["id"] == (pj.get("episodes") or [{}])[0].get("id") and not any(c.get("episode") for c in pj.get("cuts") or []):
        return False                                                   # 1 話目の脚本は最初の依頼の会話のまま。ただし制作が進んだ作品で書き直すときは新しい会話（前の小説と制作の指示が残った会話で書かれ、前の小説をほぼ写した）
    _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：{ {'script': '脚本', 'prep': '制作の準備', 'compose': '脚本を場面に写す'}.get(kind, '脚本の書き直し' if 'rewrite' in kind else '生成プロンプト')}は新しい会話で頼む")
    return True


GATE_WAIT = 900                                                         # 話が伝わるかの関門の答えを待つ秒（これを過ぎても結果が無ければかけ直す）


def JG_novel_exists(pj, ep):
    """話の脚本のファイルがあるか（長さの関門で脚本を書き直させてよいか）"""
    from . import judge as JG
    return JG.novel_file(pj["slug"], ep["id"]).exists()


def _gate_run(slug, ep_id):
    """話が伝わるかの関門をかけて記録する（裏のスレッド。全自動の見回りが記録を見て進む）"""
    from . import judge as JG
    try:
        pj = P.load(slug)
        ep = next(e for e in pj.get("episodes") or [] if e.get("id") == ep_id)
        r = JG.understand_ep(pj, ep)
        def done(p):
            ap = p.get("autopilot") or {}
            ap.pop("gate_at", None)                                      # 結果が残ったので、次の見回りがすぐ進む
            _ap_log(ap, f"{P.ep_name(p, ep['n'])}：話が伝わるかの確かめ → {'合格' if r['pass'] else '不合格'}")
        P.update_fresh(slug, done)
    except Exception as e:                                               # 確かめられなかった（利用枠など）：gate_at を残し、GATE_WAIT のあとにかけ直す
        print(f"[全自動] {slug}: 話が伝わるかの確かめができませんでした（{e}）", flush=True)


def _framework_tries(pj, ap, ep, sid):
    """フレームワークの段を流してよいか（P.update_fresh の中）。同じ段は AUTOPILOT_MAX_SENDS + 1 回まで（失敗の理由は framework.errors）。使い切ったら止める"""
    key = f"{ep['id'] if ep else ''}:{sid}"
    tr = ap.setdefault("framework_tries", {})
    if tr.get(key, 0) > AUTOPILOT_MAX_SENDS:
        why = ((pj.get("framework") or {}).get("errors") or {}).get(key) or "理由不明"
        ap.update(active=False, stage="stopped", reason=f"{P.ep_name(pj, ep['n']) + 'の' if ep else ''}フレームワークの段「{FW.step_name(pj, sid)}」が終わりませんでした（{why[:160]}）")
        _ap_log(ap, "止めた：" + ap["reason"])
        return False
    tr[key] = tr.get(key, 0) + 1
    ap["sent_at"] = time.time()
    _ap_log(ap, f"{P.ep_name(pj, ep['n']) + '：' if ep else ''}フレームワーク {FW.title_of(pj)}の段「{FW.step_name(pj, sid)}」を始める（{tr[key]} 回目）")
    return True


def _autopilot_step(slug):
    act = {"send": None, "start": None, "notify": None, "assets": False, "bgm_set": False, "gate": None, "framework": None, "fw_prompts": None, "human_review": None, "voices": None}
    def _f(pj):
        ap = pj.get("autopilot")
        if not ap or not ap.get("active"):
            return
        u = pj.get("unattended") or {}
        if u.get("active") or (pj.get("short_fix") or {}).get("active"):   # 一括生成・直しの最中は待つ（直しは話の切れ目に割り込む）
            return
        framework = FW.framework_of(pj)
        if framework:                                                     # フレームワーク：作品に 1 回の段（設計など）で話を並べてから、話ごとにフレームワークの段へ
            if FW.busy(slug):
                return
            if not FW.get(framework):
                ap.update(active=False, stage="stopped", reason=f"フレームワーク「{framework}」がありません")
                _ap_log(ap, "止めた：" + ap["reason"])
                act["notify"] = (ap.get("user"), ap["reason"])
                return
            if P.is_concept(pj) and not FW.novel_part(FW.get(framework)) and not FW.series_ready(pj):   # 構想の作品なのに原作の段の無い版（構想の作品に原作の段が付く前に作ったもの）：構想を原作として読ませない
                ap.update(active=False, stage="stopped", reason=f"フレームワーク「{FW.title_of(pj)}」には原作の段が無いので、構想から作れません。原作の段のある版で作り直してください")
                _ap_log(ap, "止めた：" + ap["reason"])
                act["notify"] = (ap.get("user"), ap["reason"])
                return
            if not FW.series_ready(pj):
                sid = FW.next_series_step(pj)                             # 作品に 1 回の段は何個でも（段の名前は見ない）
                if not sid:
                    ap.update(active=False, stage="stopped", reason=f"フレームワーク「{FW.title_of(pj)}」に、話を並べる段がありません")
                    _ap_log(ap, "止めた：" + ap["reason"])
                    act["notify"] = (ap.get("user"), ap["reason"])
                elif _framework_tries(pj, ap, None, sid):
                    act["framework"] = (None, sid)
                elif not ap.get("active"):
                    act["notify"] = (ap.get("user"), ap["reason"])
                return
            if not ap.get("orig_planned"):
                ap["eps"] = [e["id"] for e in pj.get("episodes") or []]
                ap["orig_planned"] = True
                _ap_log(ap, "話が並んだ（全 " + str(len(ap["eps"])) + " 話）")
        eps = {e["id"]: e for e in pj.get("episodes") or []}
        planned = P.original_plan_file(slug).exists() and any(e.get("summary_ja") or e.get("original_range") for e in pj.get("episodes") or [])   # 作品を作ると空の第 1 話が 1 つできるので、話の有無では見ない
        if P.is_original(pj) and not planned and not framework:           # 原作から作る：部ごとの抜き書き → 読み解きと全話の地図 → 話が並ぶ。済むまで話の段に入らない
            if A.running(slug) or _blocking_job(slug) or A.limit_until():
                return
            parts = P.original_parts(slug)
            todo = next((x for x in parts if not P.original_notes_file(slug, x["k"]).exists()), None)
            key = f"notes_{todo['k']}" if todo else "plan"
            os_ = ap.setdefault("orig_sends", {})
            fails = None
            if not todo and P.is_adapted(pj) and not ap.get("outline_done"):   # 核抽出：抜き書きのあと、区切る前に改編の大綱を書いて点検に通す
                o = OL.load(slug)
                fails = OL.check(o, P.original_text(slug)) if o else ["大綱がまだありません"]
                if not fails:
                    ap["outline_done"] = True
                    _ap_log(ap, "改編の構成案が点検に通った")
                elif o and os_.get("outline", 0) >= AUTOPILOT_MAX_SENDS:   # 直しきれなかった：大綱はあるので、残った所を記録して先へ（止めると全自動が進まない）
                    ap["outline_done"] = True
                    _ap_log(ap, f"改編の構成案の点検で {len(fails)} か所が直りきらないまま進む：" + "／".join(fails[:3]))
                else:
                    key = "outline"
            if os_.get(key, 0) >= AUTOPILOT_MAX_SENDS:
                ap.update(active=False, stage="stopped", reason=(f"原作の第 {todo['k']} 部の抜き書き" if todo else "原作の改編の構成案" if key == "outline" else "原作の読み解きと設計") + "が書き終わりませんでした")
                _ap_log(ap, "止めた：" + ap["reason"])
                act["notify"] = (ap.get("user"), ap["reason"])
                return
            os_[key] = os_.get(key, 0) + 1
            ap["sent_at"] = time.time()
            if todo:
                _ap_log(ap, f"原作の第 {todo['k']} 部（全 {len(parts)} 部）の抜き書きをアシストに依頼（{os_[key]} 回目）")
                act["send"] = (original_notes_text(pj, todo, len(parts)), f"一括生成：原作の第 {todo['k']} 部の抜き書き", True, "script")
            elif key == "outline":
                _ap_log(ap, f"原作の改編の構成案をアシストに依頼（{os_[key]} 回目）" + (f"：点検で {len(fails)} か所" if fails and OL.path(slug).exists() else ""))
                act["send"] = (original_outline_text(pj, len(parts), fails if OL.path(slug).exists() else None), "一括生成：原作の改編の構成案", True, "script")
            else:
                _ap_log(ap, f"原作の読み解きと全話の設計をアシストに依頼（{os_[key]} 回目）")
                act["send"] = (original_plan_text(pj, len(parts)), "一括生成：原作の読み解きと設計", True, "script")
            return
        if P.is_original(pj) and not ap.get("orig_planned") and not framework:   # 地図ができて話が並んだ → 全話を順番に（開始のときは空の第 1 話しか無い）
            ap["eps"] = [e["id"] for e in pj.get("episodes") or []]
            ap["orig_planned"] = True
            _ap_log(ap, "話が並んだ（全 " + str(len(ap["eps"])) + " 話）")
        if (not (pj.get("bgm_set") or {}).get("status") or MU.interrupted(pj)) and (ap.get("orig_planned") or not P.is_original(pj)):   # 動画の前に作品の BGM のそろい（16 曲）を作り始める（動画の前に準備しておく。全自動は待たずに進む）。作る途中で立て直されたそろいは続きから。まだ一度も作り始めていないそろいを見る（フレームワークの作品は設計の段が曲の指定だけ先に入れるので、そろいの有無では作り始めなかった）
            act["bgm_set"] = True
            _ap_log(ap, "作品の BGM（16 曲）を作り始める")
        if ap["i"] >= len(ap["eps"]):
            ap.update(active=False, stage="done")
            _ap_log(ap, "すべての話が終わった")
            return
        ep = eps.get(ap["eps"][ap["i"]])
        if ep is None:
            ap["i"] += 1
            return
        if ap["stage"] != "generating" and beyond_limit(pj, ep):        # 作る話数まで作った：先の話は、画面の話の一覧で押すとそこまで作る
            ap.update(active=False, stage="done", reason="")
            _ap_log(ap, f"作る話数（第 {make_until(pj)} 話まで）を作り終えた。{P.ep_name(pj, ep['n'])}から先は、押すと作る")
            return
        if ap["stage"] == "generating":                                 # 一括生成が終わった → 次の話へ
            miss = [c for c in pj.get("cuts") or [] if c.get("episode") == ep["id"] and not P.selected_version(c, "video")]
            if miss:                                                    # 作り直しを使い切っても動画の無いビートが残った：次の話へ進まず、どのビートがなぜ作れなかったかを知らせる（ビート 45 が無いまま「すべての話が終わった」で終わり、70 本でつないでいた）
                uc = (pj.get("unattended") or {}).get("cuts") or {}           # 一括生成があきらめた理由を先に（ビートに残った古いエラーは原因と違うことがある。電源オフで送れなかったのに、前の別の上限のエラーを出していた）
                why = lambda c: (uc.get(str(c["n"])) or {}).get("reason") if (uc.get(str(c["n"])) or {}).get("status") == "gave_up" else None
                reason = f"{P.ep_name(pj, ep['n'])}の " + "、".join(f"{P.beat_label(pj, c['n']).split('の', 1)[-1]}（{(why(c) or ((c.get('video') or {}).get('error')) or '理由不明')[:80]}）" for c in miss[:5]) + (f" ほか {len(miss) - 5} 本" if len(miss) > 5 else "") + " が作れませんでした"
                ap.update(active=False, stage="stopped", reason=reason)
                _ap_log(ap, "止めた：" + reason)
                act["notify"] = (ap.get("user"), reason)
                return
            if FW.human_review_on(pj) and (ep.get("human_review") or {}).get("status") != "done":   # 人の審査の作品：次の話へ進まず、人の審査を待つ（審査を終えると HR.finish が続ける）
                ep["human_review"] = dict(ep.get("human_review") or {}, status="waiting", since=P.now_iso())
                ap.update(stage="human_review", active=False, reason="")
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}の動画ができた。人の審査を待つ")
                act["human_review"] = (ap.get("user"), f"{P.ep_name(pj, ep['n'])}の動画ができました。1 本を見て、ビートごとに判定してください")
                return
            ap.update(i=ap["i"] + 1, stage="prompts", sends=0, script_sends=0, sent_at=None, assets_tries=0)   # 素材の画像の回数も話ごと（戻さず合計され、火元の分団長の第 3 話が作る前に上限 2 回で止まった）
            if ap["i"] >= len(ap["eps"]):
                ap.update(active=False, stage="done")
                _ap_log(ap, "すべての話が終わった")
            return
        if A.running(slug) or _blocking_job(slug) or A.limit_until():   # アシストが空くまで待つ
            return
        def stop(reason):
            ap.update(active=False, stage="stopped", reason=reason)
            _ap_log(ap, "止めた：" + reason)
            act["notify"] = (ap.get("user"), reason)
        cuts = [c for c in pj.get("cuts") or [] if c.get("episode") == ep["id"]]
        if framework and not any(P.selected_version(c, "video") for c in cuts):
            sid = FW.next_step(pj, ep["id"])
            if sid:
                if _framework_tries(pj, ap, ep, sid):
                    act["framework"] = (ep["id"], sid)
                elif not ap.get("active"):
                    act["notify"] = (ap.get("user"), ap["reason"])
                return
        if P.is_flow2(pj) and not cuts and not framework:                 # 新しい流れ：大筋 3 案から選ぶ → 小説 → 制作の準備（小説から場面を組み、ビートを作る）
            from . import judge as JG
            legacy = P.is_original(pj) and ep.get("original_range") and not any(sc.get("lines") for sc in ep.get("scenes") or [])   # 前の流れで原作の範囲を切り出しただけの話：脚本を書かせる
            if legacy or not (JG.novel_file(pj["slug"], ep["id"]).exists() or any(sc.get("lines") for sc in ep.get("scenes") or [])):
                if legacy:
                    ep.pop("original_range", None)
                    _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：原作の範囲の切り出しを、ショートドラマの脚本に書き直す")
                if ap.get("script_sends", 0) >= AUTOPILOT_MAX_SENDS:
                    return stop(f"{P.ep_name(pj, ep['n'])}の脚本が書き終わりませんでした")
                ap.update(script_sends=ap.get("script_sends", 0) + 1, sent_at=time.time())
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：脚本を書くようアシストに依頼（{ap['script_sends']} 回目）")
                act["send"] = (short_script_text(pj, ep), f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を書く", _ap_new_session(pj, ap, ep, "script"), "script")
                return
            need = JG.writing_evidence(pj, ep["id"])
            if need:
                es = ap.setdefault("evidence_sends", {})
                if es.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS:
                    return stop(f"{P.ep_name(pj, ep['n'])}の脚本が確かめ（{'・'.join(JG.STEP_NAMES[k].split('（')[0] for k in need)}）を通りませんでした")
                es[ep["id"]] = es.get(ep["id"], 0) + 1
                ap["sent_at"] = time.time()
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：脚本の確かめをアシストに依頼（{es[ep['id']]} 回目：{'・'.join(JG.STEP_NAMES[k].split('（')[0] for k in need)}）")
                act["send"] = (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本に、まだ済んでいない確かめをかけ、直す所があれば本文を直してください（質問せずに進める。終わったら python -m motto_studio validate {slug} でエラー 0 まで。sync-cuts はしない）：\n" + JG.evidence_text(pj, ep["id"], need),
                              f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を確かめる", _ap_new_session(pj, ap, ep, "script"), "script")
                return
            if P.is_original(pj) and not (ep.get("divide") or {}).get("of"):   # 原作の作品：脚本を場面に写す → 話が伝わるかの関門 → 制作の準備（動画の前に「何の話か分かるか」で止める）
                if JG.compose_need(pj, ep["id"]):
                    cs = ap.setdefault("compose_sends", {})
                    if cs.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS + JG.GATE_MAX_REWRITES:
                        return stop(f"{P.ep_name(pj, ep['n'])}の脚本を場面に写し終わりませんでした")
                    cs[ep["id"]] = cs.get(ep["id"], 0) + 1
                    ap["sent_at"] = time.time()
                    _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：脚本を場面に写すようアシストに依頼（{cs[ep['id']]} 回目）")
                    act["send"] = (compose_text(pj, ep), f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を場面に写す", _ap_new_session(pj, ap, ep, "compose"), "prep")
                    return
                g = JG.gate_need(pj, ep["id"])
                if g == ["understand"]:
                    if time.time() - float(ap.get("gate_at") or 0) < GATE_WAIT:      # 確かめている途中
                        return
                    ap["gate_at"] = time.time()
                    _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：話が伝わるかを確かめる（脚本のセリフと動きだけを、初めて見る人の役に見せる）")
                    act["gate"] = ep["id"]
                    return
                if g:                                                    # 今の場面で不合格 → 脚本を書き直させる
                    gs = ap.setdefault("gate_sends", {})
                    last = JG.gate_last(pj, ep["id"]) or {}
                    if gs.get(ep["id"], 0) >= JG.GATE_MAX_REWRITES:
                        return stop(f"{P.ep_name(pj, ep['n'])}の脚本が、話が伝わるかの確かめに {gs[ep['id']] + 1} 回続けて通りませんでした（伝わっていない所：{(last.get('fixes') or '').strip()[:200]}）")
                    gs[ep["id"]] = gs.get(ep["id"], 0) + 1
                    ap["sent_at"] = time.time()
                    for k in ("prep_sends", "length_sends"):             # 脚本が新しくなるので、制作の準備と長さの直しの回数は数え直す
                        (ap.get(k) or {}).pop(ep["id"], None)
                    _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：話が伝わるかの確かめで不合格。脚本の書き直しを依頼（{gs[ep['id']]} 回目）")
                    why = ("初めて見る人の役に、この話のセリフと動きだけを見せたところ、話が伝わりませんでした。\n【伝わっていない所】\n" + (last.get("fixes") or "").strip()
                           + "\n【初めて見た人の理解】\n" + (last.get("viewer") or "").strip())
                    act["send"] = (rewrite_text(pj, ep, why), f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を書き直す", _ap_new_session(pj, ap, ep, f"rewrite{gs[ep['id']]}"), "script")
                    return
            ps = ap.setdefault("prep_sends", {})
            if ps.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS:
                return stop(f"{P.ep_name(pj, ep['n'])}の制作の準備（ビート作り）が終わりませんでした")
            ps[ep["id"]] = ps.get(ep["id"], 0) + 1
            ap["sent_at"] = time.time()
            _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：制作の準備をアシストに依頼（{ps[ep['id']]} 回目）")
            act["send"] = (prep_text(pj, ep), f"一括生成：{P.ep_name(pj, ep['n'])}の制作の準備", _ap_new_session(pj, ap, ep, "prep"), "prep")
            return
        li = P.length_issue(pj, ep) if P.is_flow2(pj) and not framework and not any(P.selected_version(c, "video") for c in cuts) else None
        if li:                                                           # 長さの関門（2 分 30 秒から 3 分に収めるルールは必ず守る）：動画の前に、行の秒の合計を帯に入れる
            total, lo, hi, far = li
            ls = ap.setdefault("length_sends", {})
            lr = ap.setdefault("length_rewrites", {})
            later = any(c.get("episode") in ap["eps"][ap["i"] + 1:] for c in pj.get("cuts") or [])
            if far and not lr.get(ep["id"]) and JG_novel_exists(pj, ep) and not later:   # 秒では直せない外れ：この話のビートを外し、脚本の量を書き直させる（1 回だけ）
                lr[ep["id"]] = 1
                pj["cuts"] = [c for c in pj.get("cuts") or [] if c.get("episode") != ep["id"]]
                for k in ("prep_sends", "length_sends"):                 # 脚本が新しくなるので、制作の準備と長さの直しの回数は数え直す
                    (ap.get(k) or {}).pop(ep["id"], None)
                ap["sent_at"] = time.time()
                diff = f"約 {total - hi:.0f} 秒多い" if total > hi else f"約 {lo - total:.0f} 秒少ない"
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：行の秒の合計が {total:.0f} 秒（{lo:.0f}〜{hi:.0f} 秒の外）。ビートを外し、脚本の量の書き直しを依頼")
                why = (f"この脚本を動画にすると、行の秒の合計が {total:.0f} 秒になり、1 話の帯（{lo:.0f}〜{hi:.0f} 秒）より{diff}。"
                       "見せ場の丁寧さは保ったまま、出来事の量（扱う出来事・つなぎの場面）で量を合わせる。")
                act["send"] = (rewrite_text(pj, ep, why), f"一括生成：{P.ep_name(pj, ep['n'])}の脚本の量を直す", _ap_new_session(pj, ap, ep, "length_rewrite"), "script")
                return
            if ls.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS:
                return stop(f"{P.ep_name(pj, ep['n'])}の長さが帯に入りませんでした（行の秒の合計 {total:.0f} 秒・帯 {lo:.0f}〜{hi:.0f} 秒）")
            ls[ep["id"]] = ls.get(ep["id"], 0) + 1
            ap["sent_at"] = time.time()
            _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：行の秒の合計が {total:.0f} 秒（{lo:.0f}〜{hi:.0f} 秒の外）。秒でそろえるよう依頼（{ls[ep['id']]} 回目）")
            more = total < lo
            act["send"] = (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の行の秒の合計が {total:.0f} 秒で、帯（{lo:.0f}〜{hi:.0f} 秒）の外です。セリフ・出来事・順番は変えずに、行の秒（line-set の sec）だけで帯の中にそろえてください"
                           + ("（足りない分は、見せ場で気持ちを受け取る顔・間・反応の行を伸ばす。段取り・つなぎは伸ばさない）" if more else "（多い分は、段取り・移動・つなぎの行を詰める。見せ場の受けと間は削らない）")
                           + f"。そのあと shot_breaks を直し（1 ビートは動画生成モデルの範囲）、python -m motto_studio sync-cuts {slug} と validate のエラー 0 まで（質問せずに進める。返事は「済み」の 1 行だけ）。" + FIX_HOW.format(slug=slug),
                           f"一括生成：{P.ep_name(pj, ep['n'])}の長さをそろえる", _ap_new_session(pj, ap, ep, "prep"), "prep")
            return
        if P.is_flow2(pj) and not framework and not any(P.selected_version(c, "video") for c in cuts):   # 新しい流れ：ビートの秒が動画生成モデルの範囲か、プログラムが数える（外れていれば直させる。決定 12）
            bad = beat_sec_issues(pj, ep)
            if bad:
                ps = ap.setdefault("prep_sends", {})
                if ps.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS:
                    return stop(f"{P.ep_name(pj, ep['n'])}のビートの長さが動画生成モデルの範囲に収まりませんでした（{bad[0]}）")
                ps[ep["id"]] = ps.get(ep["id"], 0) + 1
                ap["sent_at"] = time.time()
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：ビートの長さを直すようアシストに依頼（{len(bad)} か所）")
                act["send"] = (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}のビートの長さが、動画生成モデルの範囲を外れています。制作共通カードの【ビートに分ける】と【セリフを少し短くするとき】の手続きで直し、"
                               f"python -m motto_studio sync-cuts {slug} と validate のエラー 0 まで（質問せずに進める。返事は「済み」の 1 行だけ）：\n" + "\n".join(f"- {x}" for x in bad),
                               f"一括生成：{P.ep_name(pj, ep['n'])}のビートの長さを直す", _ap_new_session(pj, ap, ep, "prep"), "prep")
                return
        if not cuts and framework:                                       # フレームワークの作品：段が済んでもビートが無い（一般のアシストに脚本を書かせない）
            return stop(f"{P.ep_name(pj, ep['n'])}：フレームワークの段が済みましたが、ビートがありません")
        if not cuts and P.is_short(pj):                                  # Shot のシリーズ：この話の脚本がまだ → アシストに書いてもらう
            if ap.get("script_sends", 0) >= AUTOPILOT_MAX_SENDS:
                return stop(f"{P.ep_name(pj, ep['n'])}の脚本が書き終わりませんでした")
            ap.update(script_sends=ap.get("script_sends", 0) + 1, sent_at=time.time())
            _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：脚本を書くようアシストに依頼（{ap['script_sends']} 回目）")
            act["send"] = (short_script_text(pj, ep), f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を書く", _ap_new_session(pj, ap, ep, "script"))
            return
        if not cuts:
            return stop(f"{P.ep_name(pj, ep['n'])}のビートがありません（脚本から「動画制作へ進む」で作ってください）")
        if P.is_short(pj) and not P.is_flow2(pj) and not framework and not any(P.selected_version(c, "video") for c in cuts):   # 脚本を書いたあと・動画の前：別の目の手順が無ければ、先にそれを頼む。新しい流れはビートを作る前に済ませている
            from . import judge as JG
            need = JG.writing_evidence(pj, ep["id"])
            if need:
                es = ap.setdefault("evidence_sends", {})
                if es.get(ep["id"], 0) >= AUTOPILOT_MAX_SENDS:
                    return stop(f"{P.ep_name(pj, ep['n'])}の脚本が別の目の手順（{'・'.join(JG.STEP_NAMES[k].split('（')[0] for k in need)}）を通りませんでした")
                es[ep["id"]] = es.get(ep["id"], 0) + 1
                ap["sent_at"] = time.time()
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：別の目の手順をアシストに依頼（{es[ep['id']]} 回目：{'・'.join(JG.STEP_NAMES[k].split('（')[0] for k in need)}）")
                act["send"] = (f"[Motto Studio Shot] {P.ep_name(pj, ep['n'])}の脚本に、まだ済んでいない別の目の手順をかけ、出た指摘を本文に反映してください（質問せずに進める。終わったら python -m motto_studio sync-cuts {slug} と validate まで）：\n" + JG.evidence_text(pj, ep["id"], need),
                              f"一括生成：{P.ep_name(pj, ep['n'])}の脚本を別の目で確かめる", _ap_new_session(pj, ap, ep, "script"), "script")
                return
        missing = [c["n"] for c in cuts if not (c.get("prompt_en") or "").strip() or c.get("prompt_en_stale")]
        if missing:
            if ap["sends"] >= AUTOPILOT_MAX_SENDS:
                return stop(f"{P.ep_name(pj, ep['n'])}のプロンプトが書き終わりませんでした（{'、'.join(P.beat_label(pj, n) for n in missing[:5])}）")
            if framework:                                                # フレームワークの作品：抜けたビートだけ生成プロンプトの段に書かせる
                if FW.busy(slug):
                    return
                ap.update(sends=ap["sends"] + 1, sent_at=time.time())
                _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：生成プロンプトの抜けたビートを生成プロンプトの段に書かせる（{ap['sends']} 回目、{len(missing)} ビート）")
                act["fw_prompts"] = (ep["id"], missing)
                return
            ap.update(sends=ap["sends"] + 1, sent_at=time.time())
            _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：プロンプトを書くようアシストに依頼（{ap['sends']} 回目、足りないビート {len(missing)}）")
            act["send"] = (finish_text(pj, ep), f"一括生成：{P.ep_name(pj, ep['n'])}のプロンプトを書く", _ap_new_session(pj, ap, ep, "finish"), "finish")   # 段階 finish（ルールパック）
            return
        no_img, no_img_ids = [], []                                    # 素材の画像（無ければ止めて知らせる）。作るのはこの話のビートが使う素材だけ
        for c in cuts:
            for r in list(c.get("characters") or []) + list(c.get("props") or []) + ([c["location"]] if c.get("location") else []):
                f = P.find_asset(pj, r.lstrip("@"))
                if f and not P.primary_image(f[1]) and f[1]["id"] not in no_img_ids:
                    no_img.append(f[1].get("name_ja") or f[1]["id"])
                    no_img_ids.append(f[1]["id"])
        if no_img and P.is_short(pj):                                # Motto Studio Shot：止めずに素材の画像を作る
            if _assets_batch_job(slug):
                return                                                 # まだ作っている
            gs = images.gen_state(pj)
            why = gs.get("why") or ""
            if ap.get("assets_engine") and gs.get("engine_ja") and ap["assets_engine"] != gs["engine_ja"]:   # 作り手が替わった（画像の送り先を切り替えた、など）：回数を数え直す（替わったのに前の回数のままだと、使い切っていて止まる）
                ap["assets_tries"] = 0
            if "利用枠" in why:                                       # 画像の利用枠が上限：止めずに回復を待って自動で続ける（以前は
                if ap.get("wait_reason") != why:                       # 4 作品を同時に始めて枠に当たり、全部「止めた」になった）
                    _ap_log(ap, f"素材の画像：{why}。回復したら自動で続けます")
                ap.update(wait_reason=why, assets_tries=0)
                return
            ap.pop("wait_reason", None)
            gave_up = [(f[1]["id"], f[1].get("name_ja") or f[1]["id"], f[1].get("error") or "") for aid in no_img_ids if (f := P.find_asset(pj, aid))
                       and float(f[1].get("gen_exhausted_at") or 0) >= float(ap.get("assets_round_at") or 0) > 0]   # 前の回で作り直し（文の直し）を全部試して作れなかった素材
            if ap.get("assets_tries", 0) >= 2 or (gave_up and len(gave_up) == len(no_img_ids)):   # 全部が試し終わりなら、同じ回をもう一度流さずに止める（外側の 2 回目は途中で止まった素材のため）
                detail = "／".join(f"{n}：{e[:120]}" for _, n, e in gave_up[:6]) if gave_up else "、".join(no_img[:6])
                return stop(f"素材の画像が作れませんでした（{detail}）。画像を作ってから、もう一度「作る」を押してください")
            ap["assets_tries"] = ap.get("assets_tries", 0) + 1
            ap["assets_round_at"] = time.time()                       # この回の始まり（作り直しを試し終えた印 gen_exhausted_at と比べる）
            ap["assets_engine"] = gs.get("engine_ja") or ""            # この回の作り手（次の見回りで替わったかを見る）
            _ap_log(ap, f"素材の画像を作る（{len(no_img)} 件、{ap['assets_tries']} 回目{'・' + gs['engine_ja'] if gs.get('engine_ja') else ''}）")
            act["assets"] = [x for x in no_img_ids if x not in {g[0] for g in gave_up}]   # 外側の 2 回目は、途中で止まった素材だけ（試し終えた素材は同じ回をもう一度流さない）
            return
        if no_img:
            return stop(f"プロンプトまで書きました。素材の画像がまだありません（{'、'.join(no_img[:6])}）。画像を作ってから、もう一度「{P.ep_name(pj, ep['n'])}のビートを一括生成」を押してください（押した話だけが対象です）")
        if FW.voice_samples(pj):                                        # FW が決めた作品：この話で話す人物と語り手の声の見本を AI で作る。作れなくても止めない（声の見本が無くても動画は作れる）
            from . import voice_sample as VS
            if _voice_job(slug):
                return                                                 # まだ作っている
            if ap.get("voices_ep") != ep["id"]:                         # 話ごとに 1 回だけ試す
                na = P.narrator_asset(pj)
                want = {str(d.get("char") or "").lstrip("@").split(":")[0] for c in cuts for d in c.get("dialogue") or []} | ({na["id"]} if na else set())
                ids = VS.missing(pj, want)
                ap["voices_ep"] = ep["id"]
                if ids and PR.voice_ref_limit(pj["settings"].get("video_model")):
                    ok, why = VS.available()
                    if ok:
                        _ap_log(ap, f"人物の声の見本を作る（{len(ids)} 人）")
                        act["voices"] = ids
                        return
                    _ap_log(ap, f"人物の声の見本は作らずに進む（{why}）")
        if ap.get("until") == "prompts":                                # プロンプトまでで止める（試しに一部のビートだけ作るとき）
            return stop(f"{P.ep_name(pj, ep['n'])}のプロンプトまで書きました（動画はまだ作っていません）")
        targets = [c["n"] for c in cuts if ap.get("redo_all") or P.selected_version(c, "video") is None]
        if not targets:
            _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：全ビートに動画があるので次へ")
            ap.update(stage="generating")
            return
        ap["stage"] = "generating"
        _ap_log(ap, f"{P.ep_name(pj, ep['n'])}：全ビート一括動画生成を始める（{len(targets)} ビート）")
        act["start"] = (ep["id"], targets, video_parallel(), ap.get("user"), ap.get("max_retries", 3))   # 一度に順番待ちへ出しておく本数は全体の同時生成の上限まで
    P.update_fresh(slug, _f)
    if act["framework"]:                                                  # フレームワークの段を裏で流す（終わると次の見回りが次の段へ）
        FW.start(slug, act["framework"][1], act["framework"][0])
    if act["fw_prompts"]:                                                 # 生成プロンプトの抜けたビートを、生成プロンプトの段に書かせる（裏で）
        FW.start_fill_prompts(slug, *act["fw_prompts"])
    if act["bgm_set"]:
        MU.start(slug)
    if act["send"]:
        text, label, new = act["send"][:3]
        stage = act["send"][3] if len(act["send"]) > 3 else "script"      # ルールパックの段階（finish＝仕上げ、それ以外＝脚本）
        try:
            short_finish = "仕上げてください" in text.split("\n")[0] and P.is_short(P.load(slug))
            A.send(slug, text, context="全自動で動画まで（ユーザーは見ていません。質問せず、プロンプトまで書き切る）", label=label, new_session=new,
                   model=A.PROMPT_MODEL if short_finish else None, stage=stage)   # Shot の生成プロンプトは PROMPT_MODEL。新しい会話なので脚本の会話のモデルには影響しない
        except Exception as e:
            print(f"[全自動] {slug}: 依頼を送れませんでした（{e}）", flush=True)
            P.update_fresh(slug, lambda pj: (pj.get("autopilot") or {}).update(sends=max(0, (pj.get("autopilot") or {}).get("sends", 1) - 1)))
    if act["gate"]:                                                    # 原作の作品：話が伝わるかの関門を裏で（1〜2 分。終わったら次の見回りが結果を見る）
        threading.Thread(target=_gate_run, args=(slug, act["gate"]), daemon=True).start()
    if act["voices"]:                                                  # 人物の声の見本をまとめて作る（終わったら次の見回りで動画へ）
        try:
            from . import voice_sample as VS
            ids = act["voices"]
            J.start(slug, "assets", VOICE_JOB, lambda j: VS.generate_missing(P.load(slug), ids=ids, report=j.report, cancel=j.cancelled), exclusive=False)
        except Exception as e:
            print(f"[全自動] {slug}: 声の見本づくりを始められませんでした（{e}）", flush=True)
    if act["assets"]:                                                  # Motto Studio Shot：画像の無い素材をまとめて作る（終わったら次の見回りで動画へ）
        try:
            ids = act["assets"]
            J.start(slug, "assets", "素材を生成", lambda j: images.generate_missing(P.load(slug), ids=ids, report=j.report, cancel=j.cancelled), exclusive=False)   # この話の素材だけ（前は全素材を作り、見た目の説明がまだ無い後の話の素材まで適当な画になった）
            P.log_activity(slug, "素材を生成を始めた", "Motto Studio Shot（自動）", user=None, source="一括生成")
        except Exception as e:
            print(f"[全自動] {slug}: 素材の生成を始められませんでした（{e}）", flush=True)
    if act["start"]:
        ep_id, targets, mp, uid, mr = act["start"]
        _unattended_start(slug, ep_id, targets, mp, mr, user=uid)   # mr＝作り直し上限（既定 3）。mp は一度に出しておく本数
        P.log_activity(slug, "残りの動画を作り始めた", f"ビート {', '.join(map(str, targets))}", user=AUTH.public(AUTH.get_user(uid)) if uid else None, source="一括生成")
        _unattended_step(slug)
    if act["human_review"]:                                                    # 人の審査を待つ知らせ
        uid, text = act["human_review"]
        if uid or not AUTH.enabled():
            try:
                title = P.load(slug).get("title_ja") or slug
            except Exception:
                title = slug
            NT.push(uid, "look_waiting", "人の審査をお願いします", f"{title}：{text}", slug=slug)
        try:
            A.note(slug, f"**人の審査をお願いします**：{text}")
        except Exception as e:
            print("[全自動] 会話に書けませんでした:", e, flush=True)
    if act["notify"]:
        uid, reason = act["notify"]
        if uid or not AUTH.enabled():
            try:
                title = P.load(slug).get("title_ja") or slug
            except Exception:
                title = slug
            NT.push(uid, "autopilot_stopped", "一括生成が止まりました", f"{title}：{reason}", slug=slug)
        try:
            A.note(slug, f"**一括生成が止まりました**：{reason}")             # 会話にも残す（お知らせだけだと気づけなかった）
        except Exception as e:
            print("[全自動] 会話に書けませんでした:", e, flush=True)


def stop_make_rest(slug):
    """「一括生成」を止める（一括生成と話の順番待ち（autopilot）をまとめて止める）。
    まだ生成先へ送っていない一括の分（順番待ち）は取り消し、送った分はそのまま完成まで進む"""
    def _stop(pj):
        ap = pj.get("autopilot")
        if ap and ap.get("active"):
            ap.update(active=False, stage="stopped", reason="ユーザーが止めた")
            _ap_log(ap, "ユーザーが止めた")
        u = pj.get("unattended")
        if u and u.get("active"):
            u["active"] = False; u["finished_at"] = time.time(); u["summary_sent"] = True
            mine = {i for st in (u.get("cuts") or {}).values() for i in st.get("entry_ids") or []}
            k = 0
            for c in pj["cuts"]:
                for e in (c["video"].get("pending") or []):
                    if e["id"] in mine and e.get("status") == video.LOCAL_WAIT:
                        e.update(status="cancelled", error="一括生成をやめたので順番待ちを取り消しました", progress=None)
                        k += 1
                P.refresh_video_status(c)
            _u_log(u, f"ユーザーが止めた（順番待ち {k} 本を取り消し。送ったキューはそのまま完成まで進む）")
    P.update_fresh(slug, _stop)
    _queue_cache["at"] = 0


def _autopilot_tick():
    if not P.PROJECTS_DIR.exists():
        return
    for d in P.PROJECTS_DIR.iterdir():
        if not (d / "project.json").exists() or d.name.startswith("_"):
            continue
        try:
            if (_queue_rows(d.name)["autopilot"] or {}).get("active"):
                _autopilot_step(d.name)
        except Exception as e:
            print(f"[全自動] {d.name}: エラー {e}", flush=True)


def _autopilot_summary(pj):
    ap = pj.get("autopilot")
    if not ap:
        return None
    eps = {e["id"]: e["n"] for e in pj.get("episodes") or []}
    cur = ap["eps"][ap["i"]] if ap.get("i", 0) < len(ap.get("eps") or []) else None
    byid = {e["id"]: e for e in pj.get("episodes") or []}
    rest = [e for e in (ap.get("eps") or [])[ap.get("i", 0) + 1:] if e in byid and not beyond_limit(pj, byid[e])] if ap.get("active") else []
    return {"active": bool(ap.get("active")), "stage": ap.get("stage"), "ep": cur, "ep_n": eps.get(cur), "eps_n": [eps.get(e) for e in ap.get("eps") or []],
            "queue": rest,                                                # この後に続く話（id）。作る話数の先の話は入れない
            "queue_n": [eps.get(e) for e in rest], "make_until": make_until(pj),
            "reason": ap.get("reason") or "", "sends": ap.get("sends", 0)}


WATCH_ALIVE = ".watch_alive"                                   # PROJECTS_DIR に置く、見張りが生きている印のファイル


def watcher_alive(max_age=None):
    """この作品フォルダを見張るサーバーが動いているか（印のファイルが新しいか）"""
    f = P.PROJECTS_DIR / WATCH_ALIVE
    try:
        return time.time() - f.stat().st_mtime < (max_age or max(120, AUTO_WATCH_SEC * 4))
    except OSError:
        return False


_purge_at = [0.0]
_progress_sig = [None]


def _push_progress():
    """順番待ちの要約を進み具合の Webhook（motto_studio/webhook.py。住所が無ければ何もしない）へ送る。変わったときだけ送る（20 秒ごとに同じ物を送らない）"""
    try:
        from . import webhook as WH
    except ImportError:
        return
    ov = queue_overview()
    sig = _queue_sig()
    if sig == _progress_sig[0]:
        return
    _progress_sig[0] = sig
    WH.push("queue", {"counts": ov.get("counts"), "max_total": ov.get("max_total"),
                      "jobs": [{k: j.get(k) for k in ("slug", "title_ja", "n", "label", "stage", "elapsed", "batch")} for j in ov.get("jobs") or []],
                      "waiting": [{k: r.get(k) for k in ("slug", "title_ja", "n", "label", "pos", "batch")} for r in ov.get("local_waiting") or []],
                      "assist_running": [s for s in sorted({j["slug"] for j in ov.get("jobs") or []}) if A.running(s)]})


def _auto_watch_loop():
    time.sleep(3)
    while True:
        try:
            resume_orphan_watches()
        except Exception as e:                                        # 見張りの再開に失敗しても、サーバーは止めない
            print("[見張り再開] エラー:", e, flush=True)
        try:
            A.probe_limit()                                            # AI の利用上限で待っている間は 10 分ごとに聞き直す（アカウントを替えた・枠が戻ったらすぐ続ける）
        except Exception as e:
            print("[アシスト] 上限の確かめ直し エラー:", e, flush=True)
        try:
            _dispatch_tick()
        except Exception as e:
            print("[順番待ち] エラー:", e, flush=True)
        try:
            _unattended_tick()
        except Exception as e:
            print("[一括] エラー:", e, flush=True)
        try:
            _short_fix_dispatch()                                       # 全自動が次の話へ進む前に、順番待ちの直しを始める
        except Exception as e:
            print("[Shot] 順番待ちの直しのエラー:", e, flush=True)
        try:
            _autopilot_tick()
        except Exception as e:
            print("[全自動] エラー:", e, flush=True)
        try:
            _short_fix_tick()
        except Exception as e:
            print("[Short] エラー:", e, flush=True)
        try:
            _short_stall_tick()
        except Exception as e:
            print("[Shot] 見張りのエラー:", e, flush=True)
        try:
            if time.time() - _purge_at[0] > 3600:                     # ゴミ箱の期限（30 日）が来た作品の画像・動画を消す（記録と費用は残す）。1 時間おき
                _purge_at[0] = time.time()
                for sl in P.purge_expired():
                    print(f"[ゴミ箱] {sl}: 期限が来たので画像・動画を消しました", flush=True)
        except Exception as e:
            print("[ゴミ箱] エラー:", e, flush=True)
        try:
            _push_progress()
        except Exception as e:
            print("[webhook] エラー:", e, flush=True)
        try:
            P.PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
            (P.PROJECTS_DIR / WATCH_ALIVE).write_text(f"{os.getpid()} {time.time():.0f}\n", encoding="utf-8")   # 見張りが生きている印（autopilot コマンドが確かめる。サーバーが止まっていて全自動が進まないのに誰も気づかなかった）
        except OSError:
            pass
        time.sleep(AUTO_WATCH_SEC if F.MODE == "real" else 5)          # mock の動作確認が 20 秒待ちにならないように


def _confirm_needed(pj, step, cuts=None, force=False):
    """予算を超えるなら、確認に使う見積を返す（超えなければ None）"""
    if F.MODE != "real" or step != "video":
        return None
    tg = [c for c in video.targets_for(pj, cuts, force) if c["video"]["status"] != "submitted"]
    n = len(tg)
    est = sum(M.estimate_video_usd(m, M.resolution_for(pj, m, c), M.cut_seconds(pj, m, c)) for c in tg for m in M.cut_models(pj, c))   # ビートごとのモデル・秒数で見積もる（比較は 2 本分）
    spent, budget = F.spent_usd(pj), float(pj["settings"].get("budget_usd", 0))
    if spent + est > budget:
        return {"estimate_usd": round(est, 2), "spent_usd": spent, "budget_usd": budget, "cuts": n}
    return None


# ----------------------------------------------------------------------
# HTTP ハンドラ
# ----------------------------------------------------------------------

def export_beats_zip(pj, ep):
    """エピソードの各ビートの採用中クリップを 1 本ずつ入れた .zip を作る（メモリ上）。戻り値 (bytes, ファイル名)。
    中身：beat_01.mp4 … と README.txt（ビート番号・秒数・場面・ト書き・セリフ、動画の無いビートの一覧）"""
    import io, zipfile
    cuts = [c for c in pj.get("cuts", []) if c.get("episode") == ep["id"]]
    buf = io.BytesIO(); lines = [f"{pj.get('title_ja', pj['slug'])}　{P.ep_name(pj, ep.get('n'))} {ep.get('title_ja') or ''}", "ビートごとの書き出し（採用中のクリップ）", ""]
    missing, clips = [], []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, c in enumerate(cuts, 1):
            v = P.selected_version(c, "video")
            src = (P.PROJECTS_DIR / pj["slug"] / v["path"]) if v and v.get("path") else None
            if src is None or not src.exists():
                missing.append(c.get("label") or i)                              # 表示の番号
                lines.append(f"beat_{i:02d}: （動画なし）{c.get('scene_title') or ''}")
                continue
            name = f"beat_{i:02d}{src.suffix or '.mp4'}"
            z.write(src, name)
            clips.append((c, float(v.get("duration") or c.get("seconds") or 0)))
            dlg = " ／ ".join(f"{d.get('char', '').lstrip('@')}「{d.get('ja', '')}」" for d in c.get("dialogue", []))
            lines.append(f"{name}: {c.get('seconds')} 秒　{c.get('scene_title') or ''}\n    {c.get('action_ja') or ''}" + (f"\n    {dlg}" if dlg else ""))
        if missing:
            lines += ["", "動画がまだ無いビート: " + ", ".join(str(x) for x in missing) + "（生成してから書き出し直してください）"]
        if P.is_longform(pj):                                              # 長編：脚本のセリフから字幕（SRT）。動画には字幕を入れないので、編集で読み込む
            z.writestr("subtitles.srt", LF.srt(pj, clips))
            lines += ["", "subtitles.srt：脚本のセリフから作った字幕（時刻は目安。beat_01 から順につないだ 1 本に合わせてある）"]
        z.writestr("README.txt", "\n".join(lines))
    stem = re.sub(r"[^0-9A-Za-z_-]+", "_", pj["slug"])
    return buf.getvalue(), f"{stem}_{'ch' if P.is_longform(pj) else 'ep'}{ep.get('n', 1)}_beats.zip"


_join_state = {}                          # (slug, 出力パス) → {"status": building|done|error, "error", "skipped"}
_join_took = [None]                       # 前回の結合の「かかった秒数 ÷ ビート数」（画面の進捗バーの予想時間）


def _join_prog(st, beats):
    """画面の進捗バー用：結合を始めた時刻と予想秒数（作っていなければ None）。予想は前回の 1 ビートあたりの実測 × ビート数、無ければ 1 ビート 8 秒＋20 秒〔案〕"""
    if not st or st.get("status") != "building" or not st.get("started_at"):
        return None
    return {"started_at": st["started_at"], "expected": int(20 + (_join_took[0] or 8) * max(1, beats)), "stage": "in_progress", "mini": 1}
_join_lock = threading.Lock()


def _join_inputs(pj, ep):
    """その話の採用中クリップ（ビート順）と、動画の無いビートの番号（話の中の順番）"""
    files, missing, broken, _used = _join_inputs_cuts(pj, ep)
    return files, missing, broken


def _join_inputs_cuts(pj, ep):
    """_join_inputs ＋ files と同じ順のビート（場面の変わり目の遷移を決めるため）"""
    cuts = [c for c in pj.get("cuts", []) if c.get("episode") == ep["id"]]
    files, missing, broken, used = [], [], [], []
    for i, c in enumerate(cuts, 1):
        if c.get("skip_export"):                                       # 人の審査で「削る」にしたビート：書き出しで飛ばす
            continue
        v = P.selected_version(c, "video")
        src = (P.PROJECTS_DIR / pj["slug"] / v["path"]) if v and v.get("path") else None
        if src is None:
            missing.append(i)
        elif not src.exists() or src.stat().st_size < 1000:           # 採用中の版の中身が空（取り込みに失敗した版。実際に 1 本あった）→ 飛ばす（画面は先に警告する）
            broken.append(c.get("label") or i)
        else:
            files.append(src)
            used.append(c)
    return files, missing, broken, used


def _join_target(pj, ep, files):
    """結合した動画の置き場所（採用中の組み合わせが変われば別の名前＝作り直し）"""
    key = "|".join(f"{f}:{f.stat().st_mtime_ns}" for f in files)
    sig = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return P.PROJECTS_DIR / pj["slug"] / "exports" / f"ep{ep.get('n', 1)}_joined_{sig}.mp4"


def _join_build(slug, ep_id, out):
    """ビートを 1 本につなぐ（エクスポートの「ビートを結合」。今選択している動画をつなげて 1 本でダウンロード）。
    つなぎ方の中身は transitions.join_clips（回を「編集し直す」と同じ関数）"""
    key = (slug, str(out))
    try:
        pj = P.load(slug)
        ep = next(e for e in pj.get("episodes", []) if e["id"] == ep_id)
        files, _, _, used = _join_inputs_cuts(pj, ep)
        if not files:
            raise RuntimeError("動画のあるビートがありません")
        keeps = [SH.keep_seconds(pj, c, f) for c, f in zip(used, files)]   # Shot：ビートの終わりの余りを切り詰める（0.1 秒単位の脚本の長さに合わせる）
        if P.is_short(pj):                                            # 切った長さを版に記録（画面の「時刻 → ビート」の対応表といいね促しの位置に使う。記録が無く、切る前の長さで対応がずれていた）
            kmap = {str(f.name): round(k, 3) for f, k in zip(files, keeps)}
            def _rec(p2):
                for c in p2.get("cuts") or []:
                    for v in c["video"].get("versions") or []:
                        if v.get("path") and Path(v["path"]).name in kmap:
                            v["keep"] = kmap[Path(v["path"]).name]
            P.update_fresh(slug, _rec)
        TR.join_clips(files, used, keeps, ep, P.is_short(pj), out)
        keep = {out.parent.parent / r["file"] for r in SH.rounds(P.load(slug))}   # Motto Studio Shot の「回」として残す動画は消さない（第 1 回の動画が消えていた）
        for old in out.parent.glob(f"ep{ep.get('n', 1)}_joined_*.mp4"):          # 同じ話の古い結合は消す（採用を変えるたびに増えないように）
            if old != out and old not in keep:
                try:
                    old.unlink()
                except OSError:
                    pass
        with _join_lock:
            t0 = (_join_state.get(key) or {}).get("started_at")
            if t0 and time.time() - t0 >= 3:
                _join_took[0] = max(0.5, (time.time() - t0 - 20) / max(1, len(files)))
            _join_state[key] = {"status": "done"}
        if P.is_short(P.load(slug)):                                         # つないだらすぐ「回」として記録（画面を開かなくても。MCP・API だけで使う人のため）
            try:
                record_round(slug, ep_id)
            except Exception as e2:
                print(f"[Shot] {slug}: 回の記録に失敗（{e2}）", flush=True)
    except Exception as e:
        with _join_lock:
            _join_state[key] = {"status": "error", "error": str(e)[:300]}


def quota_for(user):
    """v2：画面のバッジ用の今月の上限。上限のあるユーザー（管理者以外）だけ。無ければ None"""
    if not user or not AUTH.enabled():
        return None
    try:
        u = AUTH.get_user(user.get("id"))
        if not u or u.get("admin"):
            return None
        st = U.status(u["id"], F.MODE)
        return st if (st["quota"]["usd_month"] is not None or st["quota"]["gen_month"] is not None) else None
    except Exception:
        return None


_STATIC_CACHE = {}                         # v2：画面のファイルの gzip 済みの中身（パス → (mtime, size, bytes)）


def _static_bytes(path, st, gz):
    if not gz:
        return path.read_bytes()
    c = _STATIC_CACHE.get(path)
    if c and c[0] == st.st_mtime_ns and c[1] == st.st_size:
        return c[2]
    import gzip as _gz
    data = _gz.compress(path.read_bytes(), compresslevel=6)
    _STATIC_CACHE[path] = (st.st_mtime_ns, st.st_size, data)
    return data


class QuietServer(ThreadingHTTPServer):
    """ブラウザ側が接続を切っただけの例外（ページ再読み込み・タブを閉じた・動画の読み込み中断）は端末に出さない"""
    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return                                          # 害のない切断。以前はここで長い Traceback が出ていた
        super().handle_error(request, client_address)

    # 同時接続の上限（攻撃への備え：以前は上限が無く、大量の接続でスレッドを使い切らせることができた）。
    # ふだんは 1 人あたり数本（定期の問い合わせ・動画の読み込み）なので 200 本で足りる。超えたら新しい接続は 10 秒待ち、それでも空かなければ切る
    max_connections = 200
    _conn_sem = threading.BoundedSemaphore(200)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(timeout=10):
            try:
                self.shutdown_request(request)
            except Exception:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


THUMB_EXT_IMG = {".png", ".jpg", ".jpeg", ".webp"}
THUMB_EXT_VID = {".mp4", ".mov", ".webm"}
_thumb_locks = {}
_thumb_locks_lock = threading.Lock()


def _thumb_for(base, path, w):
    """縮小版のパス（無ければ作る）。projects/<slug>/.thumbs/<元の相対パスの sha1 先頭 16>_<mtime>_<w>.jpg。
    元が変われば mtime が変わるので作り直し、古い縮小版は消す。書きかけを読まないよう別名に書いて os.replace"""
    w = max(64, min(1600, int(w)))
    ext = path.suffix.lower()
    if ext not in THUMB_EXT_IMG | THUMB_EXT_VID:
        return path
    rel = path.relative_to(base)
    slug = rel.parts[0]
    tdir = base / slug / ".thumbs"
    key = hashlib.sha1(str(rel).encode("utf-8")).hexdigest()[:16]
    out = tdir / f"{key}_{path.stat().st_mtime_ns}_{w}.jpg"
    if out.exists() and out.stat().st_size > 0:
        return out
    with _thumb_locks_lock:
        lk = _thumb_locks.setdefault(str(out), threading.Lock())
    with lk:
        if out.exists() and out.stat().st_size > 0:
            return out
        tdir.mkdir(parents=True, exist_ok=True)
        tmp = tdir / f".{out.name}.{os.getpid()}.{threading.get_ident()}.tmp.jpg"
        if ext in THUMB_EXT_IMG:
            from PIL import Image
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((w, w), Image.LANCZOS)
                im.save(tmp, "JPEG", quality=82, optimize=True)
        else:                                                              # 動画：0.1 秒のコマを 1 枚
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.1", "-i", str(path), "-frames:v", "1",
                            "-vf", f"scale='min({w},iw)':-2", "-q:v", "4", str(tmp)], check=True, timeout=30)
        os.replace(tmp, out)
        for old in tdir.glob(f"{key}_*_{w}.jpg"):                          # 元が作り直された古い縮小版を消す
            if old != out:
                try:
                    old.unlink()
                except OSError:
                    pass
    with _thumb_locks_lock:
        _thumb_locks.pop(str(out), None)
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"          # 動画のシーク（Range 要求）に必要
    server_version = "Motto Studio"

    timeout = 120                          # 何もしないまま開きっぱなしの接続は 2 分で閉じる（同時接続の上限を使い切らせない）

    def version_string(self):              # 応答の Server に版や Python の名前を出さない（攻撃の手がかりを減らす）
        return "Motto Studio"

    def end_headers(self):                 # 守りの応答の印：他のサイトへの埋め込み禁止・型の推測禁止・参照元を外に出さない・HTTPS の強制
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=(self)")
        if TLS_ON or PROXY_ON:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def log_message(self, fmt, *args):     # アクセスログは出さない
        pass

    # --- 返信ヘルパ ---------------------------------------------------
    def _json(self, obj, status=200, headers=None):
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if len(data) >= 2048 and "gzip" in (self.headers.get("Accept-Encoding") or ""):   # 大きな JSON は圧縮して送る（作品の状態 1.7 MB → 約 1/8）
            import gzip as _gz
            data = _gz.compress(data, compresslevel=1)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _error(self, msg, status=400):
        self._json({"error": msg}, status)

    @staticmethod
    def _plain(e):
        """入力の誤りの文。Python が作った英語だけの文（invalid literal…・'id' など）は、ふだんの言葉に言い換える"""
        msg = str(e)
        return "入力の値が正しくありません（足りない項目か、形の違う値があります）" if msg.isascii() else msg

    def _crash(self, e):
        """想定外の例外：中身（英語の例外文・サーバーの場所）は画面に出さず、サーバーの記録に残す"""
        import traceback
        print(f"[想定外のエラー] {self.command} {self.path.split('?')[0]}\n{traceback.format_exc()}", flush=True)
        return self._error(f"サーバーで想定外のエラーが起きました（{type(e).__name__}）。同じ操作で続くときは、左の「報告」から知らせてください", 500)

    def _body_limit(self, path):
        """受け取る本文の上限（攻撃への備え：以前は上限が無く、ログイン画面に巨大なデータを送ってメモリを使い切らせることができた）"""
        if path == "/api/login":
            return 16 * 1024
        if path == "/api/transcribe":
            return 16 * 1024 * 1024
        if path == "/api/feedback":
            return 12 * 1024 * 1024
        if path.endswith("/assets/upload"):
            return 60 * 1024 * 1024
        if path.endswith("/assets/voice"):
            return P.VOICE_MAX_BYTES + 64 * 1024                         # 声の見本 1 本
        if path.endswith("/cut_fix"):
            return 12 * 1024 * 1024                                     # 作り直しに添える画像 1 枚
        if path.endswith("/canvas/upload"):
            return 120 * 1024 * 1024                                    # Film Studio のキャンバスに上げる画像・動画・音（メモリに載せるので控えめに）
        if path.endswith("/short_bgm_upload"):
            return SH.UP_MAX_BYTES + 1024 * 1024                        # Shot の BGM の曲 1 つ
        if path.endswith("/canvas/drawing"):
            return 20 * 1024 * 1024                                     # 手描き・3D の配置の画
        if path == "/api/admin/frameworks":
            return 4 * 1024 * 1024
        if path == "/api/admin/bgm_library":
            return BL.MAX_BYTES * 4 // 3 + 1024 * 1024                  # BGM の書庫に送る曲 1 つ（base64）                                      # フレームワークの zip（base64。zip は 2MB まで＝framework.ZIP_MAX_BYTES）
        if path in ("/api/original/read", "/api/projects"):
            return 16 * 1024 * 1024                                     # 原作のファイル（base64）と、原作の本文を添えた作品づくり（200 万字＝UTF-8 で約 6 MB）
        return 4 * 1024 * 1024                                          # ふつうの操作（作品の編集・アシストへの送信など。大きな作品でも 2 MB 程度）

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._body_read = True
        return self.rfile.read(n) if n else b""

    def _read_json(self):
        body = self._read_body()
        return json.loads(body.decode("utf-8")) if body else {}

    # --- ログインと権限 -----------------------------
    def _client_local(self):
        if PROXY_ON:                                                   # 前段のプロキシ経由は全部「外から」とみなす（接続元は常に 127.0.0.1 になるため）
            return False
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _client_ip(self):
        """ログイン失敗の数え方に使う接続元。前段プロキシがあれば Cloudflare / Caddy が付ける本当の IP"""
        if PROXY_ON:
            return (self.headers.get("CF-Connecting-IP") or (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip() or self.client_address[0])
        return self.client_address[0]

    def _sid(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == AUTH.COOKIE:
                return v
        return ""

    def _cookie_header(self, sid, clear=False, max_age=None, name=None, path="/"):
        attrs = f"{name or AUTH.COOKIE}={'' if clear else sid}; Path={path}; HttpOnly; SameSite=Lax; Max-Age={0 if clear else (max_age or AUTH.SESSION_DAYS * 86400)}"
        https = TLS_ON or (PROXY_ON and (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https")
        if https:                                                      # 前段が HTTPS を終端する（Cloudflare / Caddy）ときも Secure。プロキシ有りでも http で直に来た（LAN の IP:ポート）なら付けない：付けると http ではブラウザが cookie を捨て、ログインできない
            attrs += "; Secure"
        return ("Set-Cookie", attrs)

    def _gate(self, path):
        """認証が有効なら、ログイン済みか確かめる。未ログインは API なら 401、画面なら /login へ。戻り値 False は応答済み"""
        self.user = None
        self.token_scopes = None                                     # v2：API トークンで入ったときの範囲（画面のログインは None＝全部）
        if not AUTH.enabled():
            AUTH.set_current(None)
            return True
        self.user = AUTH.user_of(self._sid())
        bearer = (self.headers.get("Authorization") or "").strip()
        if not self.user and bearer.lower().startswith("bearer "):      # v2：外部のツール・MCP（Authorization: Bearer dra_…）
            got = TK.verify(bearer[7:].strip())
            if not got:
                self._json({"error": "API トークンが無効か、期限切れか、取り消されています"}, 401)
                return False
            self.user, self.token_scopes, _ = got
            AUTH.set_current(self.user)
            if path.startswith(("/api/admin", "/api/users")) and "admin" not in self.token_scopes:
                self._json({"error": "このトークンには admin の範囲がありません"}, 403)
                return False
            if self.command == "POST" and path != "/mcp" and "write" not in self.token_scopes and "admin" not in self.token_scopes:   # /mcp は中で呼ぶ API が範囲を確かめる
                self._json({"error": "このトークンは読むだけです（write の範囲がありません）"}, 403)
                return False
            return True
        AUTH.set_current(self.user)
        if self.user or path in ("/login", "/api/login", "/api/me", "/favicon.ico", "/api/signup", "/static/v2/pages.js", "/static/v2/locales.js", "/static/v2/theme.css", "/static/v2/theme.js", "/manifest.webmanifest", "/sw.js", "/offline.html", "/login/link") or path.startswith("/pwa/"):   # 新規登録はログイン画面でも使う
            return True
        if path.startswith("/api/") or path.startswith("/projects/") or path == "/mcp":
            self._json({"error": "ログインが必要です", "login": True}, 401)
            return False
        self.send_response(302)
        self.send_header("Location", "/login")
        self.send_header("Content-Length", "0")                      # HTTP/1.1 なので本文なしを明示（無いとブラウザが待ち続ける）
        self.end_headers()
        return False

    def _review(self, slug, d, can_edit):
        """審査の意見：{text} で書く（共有された組織の人も）。{resolve: id, on?} で対応済みにする・戻す（編集できる人）。{delete: id} は書いた本人か編集できる人"""
        me = (self.user or {}).get("id")
        text = str(d.get("text") or "").strip()
        if text:
            if len(text) > 2000:
                return self._error("審査の意見は 2000 字までです")
            import secrets as _sec
            rec = {"id": _sec.token_hex(4), "by": me, "org": AUTH.home_org(me), "at": P.now_iso(), "text": text, "status": "open"}
            try:
                rec["ep"] = str(d["ep"])[:40] if d.get("ep") else None
            except Exception:
                rec["ep"] = None
            P.update_fresh(slug, lambda pj: pj.setdefault("reviews", []).append(rec))
        elif d.get("resolve"):
            if not can_edit:
                return self._error("対応済みにできるのは、この作品を編集できる人です", 403)

            def f(pj):
                for r in pj.get("reviews") or []:
                    if r["id"] == d["resolve"]:
                        r["status"] = "open" if d.get("on") is False else "resolved"
                        r["resolved_by"], r["resolved_at"] = me, P.now_iso()
            P.update_fresh(slug, f)
        elif d.get("delete"):
            def g(pj):
                pj["reviews"] = [r for r in pj.get("reviews") or [] if not (r["id"] == d["delete"] and (can_edit or r.get("by") == me))]
            P.update_fresh(slug, g)
        else:
            return self._error("審査の意見を書いてください")
        pj = P.load(slug)
        names = AUTH.user_names()
        return self._json({"ok": True, "reviews": [dict(r, by_name=names.get(r.get("by")) or r.get("by") or "", org_name=AUTH.team_name(r.get("org")) if r.get("org") else "") for r in pj.get("reviews") or []]})

    def _allowed(self, slug, own=False, edit=False):
        """own＝削除・共有先の変更、edit＝書き換え全般、どちらも無し＝見るだけ"""
        info = _access_info(slug)
        if info is None:
            return True                                                # 無い作品は後段の 404 に任せる
        if own:
            return AUTH.can_own(info, self.user)
        if edit:
            return AUTH.can_edit(info, self.user)
        return AUTH.can_view(info, self.user)

    def _teams_view(self):
        """組織の画面に返す中身（GET も、変えた後の POST も同じ）。一般のユーザーには全員の名前を返さない（自分と、同じ組織の人だけ。足すときは相手の ID を打つ）"""
        names = AUTH.user_names()
        teams = [dict(t, member_names=[names.get(m, m) for m in t.get("members", [])], can_manage=AUTH.can_manage_team(t, self.user)) for t in AUTH.list_teams(self.user)]
        restricted = AUTH.enabled() and not (self.user or {}).get("admin")
        if restricted:
            known = {(self.user or {}).get("id")} | {m for t in teams for m in t.get("members", [])} | {t.get("created_by") for t in teams}
            names = {k: v for k, v in names.items() if k in known}
        return {"teams": teams, "users": [{"id": k, "name": v} for k, v in names.items()], "me": self.user, "restricted": restricted}

    @staticmethod
    def _file_slug(rel):
        """projects/ からの相対パスが指すファイルの作品（slug）。作品のフォルダの中でなければ None。
        「./」「../」を解決した後の実際の場所で見る（書かれた文字の先頭で見ると「./<他人の作品>/…」が判定を抜ける）"""
        base = P.PROJECTS_DIR.resolve()
        try:
            parts = (base / str(rel or "")).resolve().relative_to(base).parts
        except (ValueError, OSError):
            return None
        return parts[0] if len(parts) >= 2 and _access_info(parts[0]) is not None else None

    def _can_import_from(self, src):
        """v2：取り込み元の作品を見てよいか（自分の作品か組織の作品。管理者の「見るだけ」では取り込めない）"""
        info = _access_info(str(src or ""))
        if info is None or not AUTH.enabled():
            return True                                                # 無い作品は後段が「ありません」と返す
        return AUTH.can_view(info, self.user) and not AUTH.is_peeking(info, self.user)

    def _forbid(self):
        if self.user and self.user.get("admin"):
            return self._error("この作品は見るだけです（持ち主でも組織の一員でもないため、変更はできません）", 403)
        return self._error("この作品を使う権限がありません（持ち主か、共有された組織の人だけ）", 403)

    # --- ルーティング -------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        mp = re.match(r"^/pubref/([A-Za-z0-9_\-]+)/(\d+)/([0-9a-f]{40})\.(?:jpg|wav|mp3|m4a|ogg|flac)$", u.path)
        if mp:                                                         # 参照画像の期限つき公開 URL（外部の生成サービスが取りに来る。ログインの外）
            return self._pubref(*mp.groups())
        m0 = re.match(r"^/api/project/([a-z][a-z0-9_]*)", u.path)
        if m0 and AUTH.enabled():                              # 管理者の「見るだけ」の読み込みでは、裏の保存も一時ファイルも作らない
            me = AUTH.user_of(self._sid())
            with P.read_only(not AUTH.can_edit(_access_info(m0.group(1)) or {}, me)):   # 見るだけの人（管理者の覗き見・審査で共有された人）の読み込みでは保存しない
                return self._do_GET(u)
        return self._do_GET(u)

    def _do_GET(self, u):
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            _FOCUS.ep = (self.headers.get("X-Motto-Ep") or "").strip() or None   # 画面が開いている話（その話のビートだけ中身を全部送る）
            if not self._gate(u.path):
                return
            if ROUTES.dispatch(self, "GET", u.path, q):                  # v2：機能ごとに分けた道（motto_studio/routes/）を先に見る
                return
            if u.path == "/login":
                if self.user:
                    self.send_response(302); self.send_header("Location", "/"); self.send_header("Content-Length", "0"); self.end_headers(); return
                return self._static("login.html")
            if u.path == "/api/me":
                return self._json({"me": self.user, "auth": AUTH.enabled()})
            if u.path == "/api/notify":                                  # 本人への通知（生成の完了・アシストの答え）
                q = urllib.parse.parse_qs(u.query)
                try:
                    after = int(q["after"][0]) if q.get("after") else None
                except ValueError:
                    after = None
                return self._json(NT.since((self.user or {}).get("id"), after))
            if u.path == "/api/admin/bgm_library":                        # 管理者：BGM の書庫の曲の一覧（このPCの bgm-library push が、向こうにある曲を確かめるのにも使う）
                if AUTH.enabled() and not (self.user and self.user.get("admin")):
                    return self._error("管理者だけが使えます", 403)
                return self._json({"tracks": [BL.public(t) for t in BL.tracks().values()]})
            if u.path == "/api/admin/efficiency":                         # 管理者：作業の効率（作品ごと・全体・週ごと・人ごと）
                if AUTH.enabled() and not (self.user and self.user.get("admin")):
                    return self._error("管理者だけが使えます", 403)
                from . import efficiency as EF
                return self._json(EF.summary())
            if u.path == "/api/feedback":                                # 報告の一覧（管理者は全部、他は自分の分）
                adm = bool(self.user and self.user.get("admin")) or not AUTH.enabled()
                return self._json({"rows": FB.list_rows(self.user, all_users=adm), "admin": adm, "counts": FB.counts() if adm else None, "kinds": FB.KINDS, "status": FB.STATUS})
            m = re.match(r"^/api/feedback/([0-9a-f]+)/image$", u.path)
            if m:
                r = FB.get(m.group(1))
                if r is None or not (not AUTH.enabled() or (self.user and (self.user.get("admin") or r.get("user") == self.user["id"]))):
                    return self._error("その報告は見られません", 403)
                path = FB.image_path(m.group(1))
                if path is None:
                    return self._error("画像がありません", 404)
                data = path.read_bytes()
                self.send_response(200); self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "image/png"); self.send_header("Content-Length", str(len(data))); self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                return
            if u.path == "/api/teams":                                   # 組織：自分が見てよい組織と、メンバー選択用の名前一覧
                return self._json(self._teams_view())
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)", u.path)
            if m and not self._allowed(m.group(1)):
                return self._forbid()
            if u.path == "/api/file":                                    # 返すのは作品のフォルダの中のファイルだけ。見てよいかは解決した後の場所の作品で決める
                fslug = self._file_slug(q.get("path"))
                if fslug is None:
                    return self._error("ファイルがありません", 404)
                if not self._allowed(fslug):
                    return self._forbid()
            if u.path in ("/", "/index.html"):
                return self._static("index.html")
            if u.path in ("/film.js", "/film.css"):                         # Film Studio の画面
                return self._static(u.path[1:], "text/javascript; charset=utf-8" if u.path.endswith(".js") else "text/css; charset=utf-8")
            if u.path == "/guide/film":                                     # Film Studio の手引き（static/guide/）
                return self._static("guide/film.html")
            m = re.match(r"^/guide/([a-z0-9_]+\.png)$", u.path)
            if m and (STATIC / "guide" / m.group(1)).is_file():
                data = (STATIC / "guide" / m.group(1)).read_bytes()
                self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=3600"); self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                return
            m = re.match(r"^/vendor/([A-Za-z0-9_./-]+\.(js|css))$", u.path)       # 同梱のオープンソース（React Flow・React・three.js。static/vendor/LICENSES.md）
            if m and ".." not in m.group(1) and (STATIC / "vendor" / m.group(1)).is_file():
                return self._static("vendor/" + m.group(1), "text/javascript; charset=utf-8" if m.group(2) == "js" else "text/css; charset=utf-8")
            if u.path == "/api/projects":
                me = self.user
                projects = [pr for pr in P.list_projects() if AUTH.can_view(pr, me)]
                trash = [pr for pr in projects if pr.get("deleted") and not pr["deleted"].get("purged_at")]   # ゴミ箱（戻せるもの）。画像・動画を消した作品は一覧に出さない（統計にだけ残る）
                projects = [pr for pr in projects if not pr.get("deleted")]
                archived_n = sum(1 for pr in projects if pr.get("archived"))     # アーカイブは数だけ返し、見るときだけ中身を送る（一覧を軽く）
                if q.get("trash") == "1":
                    projects = trash
                elif q.get("archived") != "1":
                    projects = [pr for pr in projects if not pr.get("archived")]
                names = {x["id"]: x["name"] for x in AUTH.list_users()} if AUTH.enabled() else {}
                tnames = {t["id"]: t["name"] for t in AUTH.list_teams()}
                for pr in projects:
                    pr["owner_name"] = names.get(pr.get("owner"), pr.get("owner") or "")
                    pr["can_own"] = AUTH.can_own(pr, me)
                    pr["can_edit"] = AUTH.can_edit(pr, me)
                    pr["peek"] = AUTH.is_peeking(pr, me)
                    pr["role"] = "owner" if (not AUTH.enabled() or (me or {}).get("id") == pr.get("owner")) else AUTH.share_role(pr, me) or "view"
                    pr["org_name"] = tnames.get(pr.get("org"), "") if pr.get("org") else ""
                    pr["shares"] = [dict(x, name=tnames.get(x["org"], x["org"])) for x in AUTH.shares_of(pr)]
                    pr["team_name"] = tnames.get(pr.get("team"), "") if pr.get("team") else ""
                    la = pr.get("last_activity") or {}
                    if la and not la.get("name") and la.get("user"):
                        la["name"] = names.get(la["user"], la["user"])
                mytags = UT.load((me or {}).get("id"))                   # 自分のタグ（本人にしか返さない）
                for pr in projects:
                    pr["tags"] = mytags["tags"].get(pr["slug"], [])
                return self._json({"projects": projects, "archived_count": archived_n, "trash_count": len(trash), "trash_days": P.TRASH_DAYS, "me": me, "quota": quota_for(me), "video_ready": M.video_ready(), "tag_names": mytags["names"], "auth": AUTH.enabled(), "key": F.key_status(), "queue": queue_public(queue_overview(), me), "catalog": presets.catalog(), "models": video_model_table(),
                                   "teams": [{"id": t["id"], "name": t["name"]} for t in AUTH.list_teams(me)],
                                   "feedback_counts": FB.counts() if (me and me.get("admin")) or not AUTH.enabled() else None,
                                   "assist_models": A.MODEL_CHOICES, "assist_efforts": A.EFFORT_CHOICES, "assist_auth": A.ui_auth(), "assist_mode": A.MODE})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)$", u.path)
            if m:
                if not AUTH.is_peeking(_access_info(m.group(1)) or {}, self.user):   # 管理者の「見るだけ」は閲覧中に出さない（本人に分からないように）
                    _touch_presence(m.group(1), self.user)
                sig = view_sig(m.group(1)) + "|" + (getattr(_FOCUS, "ep", None) or "-")   # 開いている話が変われば中身も変わる
                if q.get("sig") and q.get("sig") == sig:                 # 前回から変わっていない → 中身を送らない
                    return self._json({"unchanged": True, "sig": sig})
                return self._json({**project_view(m.group(1)), "sig": sig})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/activity$", u.path)
            if m:                                                        # 変更の履歴：新しい順。?user=id で絞る
                rows = P.read_activity(m.group(1), limit=int(q.get("limit") or 300), user=q.get("user") or None)
                seen = {r.get("user") for r in (P.read_activity(m.group(1), limit=100000) if q.get("user") else rows)}   # 名前は、この作品の履歴に出てくる人の分だけ（全員の ID と名前を返さない。人で絞っても選択肢は減らさない）
                return self._json({"rows": rows, "users": {k: v for k, v in AUTH.user_names().items() if k in seen}})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/assist$", u.path)
            if m:
                sig = A.state_sig(m.group(1))
                if q.get("sig") and q.get("sig") == sig:                 # 会話も状態も変わっていない → 中身（会話 数百 KB）を送らない
                    return self._json({"unchanged": True, "sig": sig})
                return self._json({**A.state(m.group(1)), "sig": sig})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/export_joined$", u.path)
            if m:                                                        # ビートを結合した 1 本の .mp4。?check=1 は状態だけ返す（作っていなければ作り始める）
                pj = P.load(m.group(1))
                ep = next((e for e in pj.get("episodes", []) if e["id"] == q.get("ep")), None) or (pj.get("episodes") or [None])[0]
                if ep is None:
                    return self._error("エピソードがありません", 404)
                files, missing, broken = _join_inputs(pj, ep)
                if not files:
                    return self._error("つなげる動画がありません（動画が無いか、採用中の動画の中身が空です）", 409)
                out = _join_target(pj, ep, files)
                key = (pj["slug"], str(out))
                if q.get("preview"):                                     # 作り始めずに中身だけ（空の動画・動画の無いビートを先に警告するため）
                    return self._json({"beats": len(files), "missing": missing, "broken": broken, "ready": out.exists()})
                if q.get("check"):
                    if out.exists():
                        return self._json({"ready": True, "beats": len(files), "missing": missing, "broken": broken})
                    with _join_lock:
                        st = _join_state.get(key)
                        if st and st["status"] == "error":
                            _join_state.pop(key, None)
                            return self._error("結合に失敗しました：" + st["error"], 500)
                        if not st or st["status"] != "building":
                            _join_state[key] = {"status": "building", "started_at": time.time()}
                            threading.Thread(target=_join_build, args=(pj["slug"], ep["id"], out), daemon=True).start()
                    return self._json({"ready": False, "building": True, "beats": len(files), "missing": missing, "broken": broken, "prog": _join_prog(_join_state.get(key), len(files))})
                if not out.exists():
                    return self._error("まだ結合できていません", 409)
                name = f"{pj.get('title_ja') or pj['slug']}_第{ep.get('n', 1)}話.mp4"
                size = out.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", f"attachment; filename=\"{pj['slug']}_ep{ep.get('n', 1)}.mp4\"; filename*=UTF-8''{urllib.parse.quote(name)}")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(out, "rb") as f:
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            return
                return
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/export$", u.path)
            if m:                                                        # エクスポート（ビートごとに書き出し .zip）
                pj = P.load(m.group(1))
                ep = next((e for e in pj.get("episodes", []) if e["id"] == q.get("ep")), None) or (pj.get("episodes") or [None])[0]
                if ep is None:
                    return self._error("エピソードがありません", 404)
                data, name = export_beats_zip(pj, ep)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"; filename*=UTF-8''{urllib.parse.quote(name)}")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/screenplay$", u.path)
            if m:                                                        # 脚本形式（英語）の書き出し
                pj = P.load(m.group(1))
                ep = next((e for e in pj.get("episodes", []) if e["id"] == q.get("ep")), None) or (pj.get("episodes") or [None])[0]
                if ep is None:
                    return self._error("エピソードがありません", 404)
                return self._json({"text": P.screenplay_text(pj, ep), "episode": ep["id"]})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/asset/([a-z][a-z0-9_]*(?::[a-z0-9_]+)?)/prompt$", urllib.parse.unquote(u.path))   # 外見の id（yui:work）は画面が %3A にして送る（そのままだと「見つかりません」になる）
            if m:                                                        # 素材（人物・舞台・小道具）の生成プロンプト全文（別の AI に貼る用。送信はしない）
                pj = P.load(m.group(1))
                found = P.find_asset(pj, m.group(2))
                if not found:
                    return self._error("素材がありません", 404)
                kind, asset = found
                fam = M.image_family(pj)
                return self._json({"prompt": images.asset_prompt(pj, kind, asset), "kind": kind, "id": m.group(2),
                                   "model": fam["name_ja"], "aspect": images.asset_aspect(pj, kind)})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/cut/(\d+)/prompt$", u.path)
            if m:                                                        # 動画モデルに送る全文のプレビュー（送信はしない）
                pj = P.load(m.group(1))
                cut = P.get_cut(pj, int(m.group(2)))
                model = M.video_model(pj)
                prompt, refs, uses_board = PR.render_video(pj, cut, model)
                return self._json({"prompt": prompt, "model": model.name_ja, "refs": [{"kind": k, "id": a["id"], "path": im["path"]} for k, a, im in refs], "uses_board": uses_board})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/cut/(\d+)/shots$", u.path)
            if m:                                                        # 版の実際のカットの帯（部分差し替え）：?ver=K（省略で採用中の版）
                pj = P.load(m.group(1))
                cut = P.get_cut(pj, int(m.group(2)))
                k = int(q.get("ver") or ((cut["video"].get("selected") or 0) + 1))
                try:
                    return self._json(video.shots_of(pj, int(m.group(2)), k) | {"presets": [{"key": key, "ja": ja} for key, (ja, _) in PR.FIX_PRESETS.items()]})
                except (IndexError, FileNotFoundError) as e:
                    return self._error(str(e), 404)
            m = re.match(r"^/api/job/([0-9a-f]+)$", u.path)
            if m:
                job = J.get(m.group(1))
                if job and not self._allowed(job.slug):
                    return self._forbid()
                return self._json(job.to_dict(tail=int(q.get("tail", 60)))) if job else self._error("ジョブがありません", 404)
            if u.path == "/api/file":
                return self._file(q.get("path", ""), int(q.get("w") or 0), q.get("name") or "")
            if u.path == "/api/bgm":                          # Shot の BGM：曲の一覧（作品の BGM のそろい → アップロードした曲 → BGM の書庫）
                slug = q.get("slug") or ""
                own = bool(slug) and self._allowed(slug) and (P.PROJECTS_DIR / slug / "project.json").exists()
                roles = MU.roles_of(P.load(slug)) if own else []          # 作品の BGM の役目（FW の bgm.roles。書かなければ 16）
                mine = ([{"rel": SH.SET_PREFIX + f"{r}.mp3", "mood": f"この作品の BGM（{len(roles)} 曲）", "title": ja, "author": "", "credit": "", "duration": 0, "set": True}
                         for r, ja in roles if MU.track_file(slug, r)] + SH.uploads(slug)) if own else []   # 作品の BGM のそろい→ アップロードした曲
                return self._json({"library": mine + SH.bgm_library(), "vols": list(SH.BGM_VOLS), "max_mb": SH.UP_MAX_BYTES // 1024 // 1024})
            if u.path == "/api/bgm_library":                  # BGM の書庫：その役目の候補（BGM のタブで試聴して選ぶ）
                slug, role = q.get("slug") or "", q.get("role") or ""
                if not slug or not self._allowed(slug):
                    return self._forbid()
                cur = ((((P.load(slug).get("bgm_set") or {}).get("tracks") or {}).get(role) or {}).get("source") or {}).get("id")
                return self._json({"tracks": [BL.public(t) for t in BL.candidates(role)[:100]], "current": cur})
            if u.path == "/api/bgm_library_file":             # BGM の書庫の曲の試聴（ログインした人だけ）
                f = BL.file_of(q.get("id") or "")
                return self._file(f.name, root=f.parent) if f else self._error("曲がありません", 404)
            if u.path == "/api/bgm_file":                     # 曲の試聴
                rel, slug = q.get("rel") or "", q.get("slug") or ""
                if rel.startswith((SH.UP_PREFIX, SH.SET_PREFIX)):
                    if not slug or not self._allowed(slug):
                        return self._forbid()
                    f = SH.bgm_file(rel, slug)
                    return self._file(f.name, root=f.parent) if f else self._error("曲がありません", 404)
                f = SH.bgm_file(rel)
                return self._file(str(f.relative_to(SH.BGM_DIR.resolve())), root=SH.BGM_DIR) if f else self._error("曲がありません", 404)
            if u.path == "/api/queue":                       # 動画の順番待ちと生成中の本数（refresh=1 でキャッシュを飛ばす）
                return self._json(queue_public(queue_overview(refresh=bool(q.get("refresh"))), self.user))
            if u.path == "/api/assets_all":                  # 他作品から取り込むための一覧
                out = []
                for pr in P.list_projects():
                    if pr.get("error") or pr["slug"] == q.get("exclude") or pr.get("deleted"):
                        continue
                    if not AUTH.can_view(pr, self.user) or (AUTH.enabled() and AUTH.is_peeking(pr, self.user)):   # v2：自分の作品と組織の作品だけ（管理者の「見るだけ」の作品も出さない）
                        continue
                    pj2 = P.load(pr["slug"])
                    for k in P.ASSET_KINDS:
                        if q.get("kind") and k != q["kind"]:
                            continue
                        for a in pj2["assets"].get(k, []):
                            im = P.primary_image(a)
                            if q.get("with_image") and not im:
                                continue
                            out.append({"slug": pr["slug"], "title_ja": pr["title_ja"], "kind": k, "id": a["id"], "name_ja": a.get("name_ja", a["id"]),
                                        "description_en": a.get("description_en", ""), "appearance_ja": a.get("appearance_ja", ""),
                                        "looks": [lk.get("name_ja") or lk.get("look", "") for lk in (a.get("looks") or [])],
                                        "updated_at": pj2.get("updated_at", ""), "image": (pr["slug"] + "/" + im["path"]) if im else None})
                out.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
                return self._json({"assets": out})
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/short_dl$", u.path)
            if m:                                                        # Shot の保存：最後に終わりの画面を付けた版。初回は作るので約 10 秒
                slug = m.group(1)
                if not self._allowed(slug):
                    return self._forbid()
                rel = q.get("path") or ""
                if self._file_slug(f"{slug}/{rel}") != slug:             # この作品のフォルダの外（../<他の作品>/…）は返さない
                    return self._error("ファイルがありません", 404)
                try:
                    out = SH.finalize(slug, rel)                           # いいね促し（入れる設定なら）→ 終わりの画面（付ける設定なら）
                except Exception as e:
                    print(f"[Shot] 保存用の動画を作れませんでした（{slug} {rel}）:", e, flush=True)
                    out = rel                                            # 付けられなければ元の動画を保存する（保存できないよりよい）
                return self._file(f"{slug}/{out}", 0, q.get("name") or "")
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)/sent$", u.path)
            if m:                                                        # 版の「送った文」（作品の中身からは外してあるので、開いたときにだけ取る）
                if not self._allowed(m.group(1)):
                    return self._forbid()
                try:
                    pj = P.load(m.group(1))
                    c = P.get_cut(pj, int(q.get("n") or 0))
                    vs = c["video"].get("versions") or []
                    k = int(q.get("ver") or 0)
                    if not 0 < k <= len(vs):
                        raise IndexError(k)
                    ver = vs[k - 1]
                except (FileNotFoundError, KeyError, ValueError, IndexError):
                    return self._error("その版はありません", 404)
                return self._json({k2: ver.get(k2) or "" for k2 in SENT_FIELDS})
            if u.path == "/api/help":                            # 用語集（templates/help.md）。画面の「？ ヘルプ」。lang=zh は中国語版 help.zh.md（無ければ日本語）
                lg = q.get("lang") if q.get("lang") in ("zh", "en") else None   # v2：英語版 help.en.md（無ければ日本語）
                tr = P.ROOT / "templates" / f"help.{lg}.md" if lg else None
                f = tr if tr and tr.is_file() else P.ROOT / "templates" / "help.md"
                return self._json({"text": f.read_text(encoding="utf-8"), "lang": lg if f is tr else "ja"})   # lang：どの言語の文か（日本語なら画面の辞書で訳す）
            if u.path == "/api/browse" and AUTH.enabled() and not (self.user and self.user.get("admin")):
                return self._error("管理者だけが使えます", 403)                # サーバーのフォルダの一覧は管理者だけ
            if u.path == "/api/settings":
                return self._json({"key": F.key_status(), "models": video_model_table(), "image_models": M.image_model_table()})
            if u.path == "/api/browse":
                return self._browse(q.get("dir", ""), q.get("kind", "audio"))
            return self._error("見つかりません", 404)
        except FileNotFoundError as e:
            return self._error(str(e), 404)
        except ValueError as e:                                           # ?limit=abc など、値の形が違う（POST と同じ扱い）
            return self._error(self._plain(e), 400)
        except Exception as e:
            return self._crash(e)

    def do_POST(self):
        self._body_read = False
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        path = urlparse(self.path).path
        if n < 0 or n > self._body_limit(path):                           # 大きすぎる・壊れた長さは読まずに断って接続を切る
            self._body_read = True
            self.close_connection = True
            return self._error("送るデータが大きすぎます" if n > 0 else "送るデータの長さが正しくありません", 413 if n > 0 else 400)
        try:
            return self._do_POST()
        finally:                                                         # 断った（403 など）ときも本文を読み捨てる。読まないと同じ接続の次の要求に混ざって 501 になる（見るだけで断った直後の要求が壊れた）
            if not self._body_read:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if 0 < n <= 64 * 1024 * 1024:
                        self.rfile.read(n)
                except Exception:
                    self.close_connection = True

    def _do_POST(self):
        u = urlparse(self.path)
        try:
            _FOCUS.ep = (self.headers.get("X-Motto-Ep") or "").strip() or None   # 画面が開いている話（その話のビートだけ中身を全部送る）
            if not self._gate(u.path):
                return
            if ROUTES.dispatch(self, "POST", u.path, {k: v[0] for k, v in parse_qs(u.query).items()}):   # v2：motto_studio/routes/
                return
            if u.path == "/api/login":
                d = self._read_json()
                try:
                    sid = AUTH.login(d.get("id"), d.get("password"), ip=self._client_ip(), ua=self.headers.get("User-Agent", ""))
                except PermissionError as e:
                    return self._error(str(e), 401)
                return self._json({"ok": True, "me": AUTH.user_of(sid)}, headers=[self._cookie_header(sid)])
            if u.path == "/api/logout":
                self._read_json()                                        # 本文（{}）を読み捨てる。読まないと keep-alive の次の要求が「{}GET」になり 501 だった
                AUTH.logout(self._sid())
                return self._json({"ok": True}, headers=[self._cookie_header("", clear=True)])
            if u.path == "/api/transcribe":                              # 音声入力（アシストへの依頼を声で書き込む）：録音（webm/mp4/wav）→ 手元の whisper で文字に。外部には送らない
                body = self._read_body()
                if not body:
                    return self._error("音声がありません")
                if len(body) > 15 * 1024 * 1024:
                    return self._error("録音は 15 MB までにしてください（長すぎます）")
                ctype = self.headers.get("Content-Type", "")
                ext = ".webm" if "webm" in ctype else ".mp4" if ("mp4" in ctype or "m4a" in ctype or "aac" in ctype) else ".ogg" if "ogg" in ctype else ".wav"
                tmp = P.PROJECTS_DIR / "_tmp"
                tmp.mkdir(parents=True, exist_ok=True)
                src = tmp / f"voice_{uuid.uuid4().hex[:8]}{ext}"
                try:
                    src.write_bytes(body)
                    from . import review as RV
                    tr = RV.transcribe(src, language="ja")
                finally:
                    src.unlink(missing_ok=True)
                if tr is None:
                    return self._error("文字起こしの部品（faster_whisper）がこのサーバーに入っていません", 501)
                if tr.get("error"):
                    return self._error("文字起こしに失敗しました：" + str(tr["error"])[:200], 500)
                text = "".join(t for _, _, t in tr["segments"]).strip()
                return self._json({"text": text, "model": tr.get("model")})
            if u.path == "/api/tags":                                    # 自分のタグ：{slug, tags:[…]} で付け替え、{forget: 名前} で名前ごと消す。見られる作品なら誰でも（本人だけのもの）
                d = self._read_json()
                uid = (self.user or {}).get("id")
                try:
                    if d.get("forget"):
                        UT.forget_name(uid, str(d["forget"]))
                        return self._json({"ok": True, **UT.load(uid)})
                    if d.get("add"):                                     # タグの名前だけ作る（「タグの編集」画面）
                        UT.add_name(uid, str(d["add"]))
                        return self._json({"ok": True, **UT.load(uid)})
                    if d.get("rename"):                                  # 名前を変える（付けてある作品のタグも変わる）
                        UT.rename(uid, str(d["rename"]), str(d.get("to") or ""))
                        return self._json({"ok": True, **UT.load(uid)})
                except (ValueError, KeyError) as e:
                    return self._error(str(e).strip("'"), 400)
                slug = str(d.get("slug") or "")
                if not re.match(r"^[a-z][a-z0-9_]*$", slug) or not P.project_path(slug).exists():
                    return self._error("作品がありません", 404)
                if not self._allowed(slug):
                    return self._forbid()
                tags = UT.set_tags(uid, slug, d.get("tags") or [])
                return self._json({"ok": True, "tags": tags, "names": UT.load(uid)["names"]})
            if u.path == "/api/feedback":                                # 報告を送る：JSON {kind, text, context} か multipart（file 付き）
                ctype = self.headers.get("Content-Type", "")
                img, ext = None, None
                if "multipart/form-data" in ctype:
                    body = self._read_body()
                    msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
                    d = {}
                    for part in msg.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        if part.get_filename():
                            ext = Path(part.get_filename()).suffix.lower()
                            if ext in IMAGE_EXT:
                                img = part.get_payload(decode=True)
                                if len(img) > 8 * 1024 * 1024:
                                    return self._error("画像は 8 MB までにしてください")
                        else:
                            d[name] = part.get_payload(decode=True).decode("utf-8")
                    try:
                        d["context"] = json.loads(d.get("context") or "{}")
                    except Exception:
                        d["context"] = {}
                else:
                    d = self._read_json()
                try:
                    row = FB.add(d.get("kind"), d.get("text"), d.get("context") or {}, user=self.user, image_bytes=img, image_ext=ext if img else None)
                except ValueError as e:
                    return self._error(str(e))
                slug = (row["context"] or {}).get("slug")
                if slug and P.project_path(slug).exists() and not AUTH.is_peeking(_access_info(slug) or {}, self.user):   # 見るだけで開いていた作品の履歴には残さない
                    _log(slug, "報告を送った", f"{FB.KINDS[row['kind']]}: {row['text'][:80]}")
                if AUTH.enabled():                                        # 管理者に「報告が届いた」を通知
                    for adm in AUTH.list_users():
                        if adm.get("admin") and adm["id"] != (self.user or {}).get("id"):
                            NT.push(adm["id"], "feedback", f"報告が届きました（{FB.KINDS.get(row['kind'], row['kind'])}）", f"{row.get('name') or row.get('user') or ''}：{row['text'][:80]}", slug=slug, fid=row["id"])
                return self._json({"ok": True, "row": row})
            if u.path == "/api/admin/bgm_library":                       # 管理者：BGM の書庫に曲を入れる・外す（手元で集めた曲を送る口）
                if AUTH.enabled() and not (self.user and self.user.get("admin")):
                    return self._error("管理者だけが使えます", 403)
                d = self._read_json()
                if d.get("op") == "remove":
                    return self._json({"ok": BL.remove(str(d.get("id") or ""))})
                if d.get("op") != "add":
                    return self._error("op は add か remove です")
                import base64 as _b64
                tmp = BL.DIR / ".up" / f"{os.getpid()}.{threading.get_ident()}.mp3"   # 一時ファイルはプロセスごとの別名
                try:
                    tmp.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(_b64.b64decode(d.get("audio_b64") or ""))
                    r, tid = BL.add(d.get("meta") or {}, tmp, move=True)
                except ValueError as e:
                    return self._error(str(e))
                finally:
                    tmp.unlink(missing_ok=True)
                return self._json({"ok": True, "result": r, "id": tid})
            m = re.match(r"^/api/feedback/([0-9a-f]+)$", u.path)
            if m:                                                        # 管理者：状態と返事
                if AUTH.enabled() and not (self.user and self.user.get("admin")):
                    return self._error("管理者だけが使えます", 403)
                d = self._read_json()
                try:
                    row = FB.update(m.group(1), status=d.get("status"), reply=d.get("reply"), by=self.user)
                except KeyError as e:
                    return self._error(str(e), 404)
                return self._json({"ok": True, "row": row})
            if u.path == "/api/teams":                                   # 組織の作成・名前・メンバー・削除
                if AUTH.enabled() and not self.user:
                    return self._error("ログインが必要です", 401)
                d = self._read_json()
                op, tid = d.get("op"), (d.get("id") or "").strip().lower()
                if op == "add":
                    t = AUTH.add_team(tid, d.get("name"), (self.user or {}).get("id"), members=d.get("members") or [])
                else:
                    t = AUTH.get_team(tid)
                    if t is None:
                        return self._error("その組織はありません", 404)
                    if not AUTH.can_manage_team(t, self.user):
                        return self._error("この組織を変えられるのは、作った人と管理者だけです", 403)
                    if op == "rename":
                        AUTH.rename_team(tid, d.get("name"))
                    elif op == "member":
                        who = AUTH.resolve_user(d.get("uid"))            # ユーザー ID でもメールアドレスでも
                        if not who:
                            return self._error("その人が見つかりません（メールアドレスかユーザー ID を確かめてください）", 404)
                        AUTH.set_member(tid, who, bool(d.get("on", True)))
                    elif op == "delete":
                        AUTH.delete_team(tid)
                        def _unshare(pj):                                # team（古い形）と shares（編集・審査）の両方から外す。残すと、同じ ID で作り直した組織に見えてしまう
                            if pj.get("team") == tid:
                                pj["team"] = None
                            if isinstance(pj.get("shares"), list):
                                pj["shares"] = [x for x in pj["shares"] if not (isinstance(x, dict) and x.get("org") == tid)]
                        for pr in P.list_projects():                     # その組織に共有していた作品は「自分だけ」に戻す
                            if pr.get("team") == tid or any(isinstance(x, dict) and x.get("org") == tid for x in (pr.get("shares") or [])):
                                P.update_fresh(pr["slug"], _unshare)
                                _access_cache.pop(pr["slug"], None)
                    else:
                        return self._error("不明な操作です")
                return self._json({"ok": True, **self._teams_view()})
            if u.path == "/api/open" and AUTH.enabled() and not self._client_local():
                return self._error("フォルダを開くのはサーバーの PC でだけできます", 403)
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)(/[a-z_/]*)?$", u.path)
            if m and (m.group(2) or "") == "/review":                   # v2：審査の意見（共有された組織の人も書ける。書き換えの権限は要らない）
                slug = m.group(1)
                info = _access_info(slug)
                if info is None:
                    return self._error("作品がありません", 404)
                if not AUTH.can_review(info, self.user):
                    return self._error("この作品に審査の意見を書く権限がありません", 403)
                return self._review(slug, self._read_json(), AUTH.can_edit(info, self.user))
            if m and not self._allowed(m.group(1), own=(m.group(2) or "") in ("/delete", "/team", "/archive", "/restore", "/purge"), edit=True):   # POST は全部「書き換え」扱い（管理者の覗き見は 403）
                return self._forbid()
            if m and (m.group(2) or "") not in ("/restore", "/purge", "/delete") and (P.PROJECTS_DIR / m.group(1) / "project.json").exists() \
                    and P.is_deleted(P.load(m.group(1))):              # ゴミ箱の作品は書き換えない（戻してから）
                return self._error("この作品はゴミ箱に入っています。戻してから操作してください", 409)
            if u.path == "/api/original/read":                           # 原作のファイルを本文にする（文字コード・zip・ルビや注記を直す）
                d = self._read_json()
                try:
                    data = base64.b64decode(d.get("data_b64") or "", validate=True)
                    r = P.read_original(data, d.get("name") or "")
                except binascii.Error:
                    return self._error("ファイルを読めませんでした")
                except ValueError as e:                                  # 文字コードが分からない・zip に .txt が無い・中身が空
                    return self._error(str(e))
                if len(r["text"]) > P.ORIGINAL_MAX_CHARS:
                    return self._error(f"原作が長すぎます（{len(r['text']):,} 字。{P.ORIGINAL_MAX_CHARS:,} 字まで）")
                return self._json(r)
            if u.path == "/api/projects":
                return self._create_project(self._read_json())
            m = re.match(r"^/api/project/([a-z][a-z0-9_]*)(/[a-z_/]*)?$", u.path)
            if m:
                slug, action = m.group(1), (m.group(2) or "")
                return self._project_post(slug, action)
            m = re.match(r"^/api/job/([0-9a-f]+)/cancel$", u.path)
            if m:
                job = J.get(m.group(1))
                if not job:
                    return self._error("ジョブがありません", 404)
                if not self._allowed(job.slug, edit=True):
                    return self._forbid()
                job.cancel()
                return self._json({"ok": True})
            if u.path == "/api/open":
                d = self._read_json()
                return self._open(d.get("path", ""))
            return self._error("見つかりません", 404)
        except (ValueError, KeyError, IndexError, FileExistsError, RuntimeError) as e:
            return self._error(self._plain(e), 400)
        except FileNotFoundError as e:
            return self._error(str(e), 404)
        except Exception as e:
            return self._crash(e)

    def _pubref(self, enc, exp, sig):
        from . import pubref
        f = pubref.resolve(enc, exp, sig)
        if not f:
            return self._error("ありません", 404)
        try:
            data, ctype = pubref.payload(f)                            # 画像は長辺 1600px の JPEG（送る量を抑えた縮小版）、声の見本はそのまま
        except Exception:
            return self._error("読めません", 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=600")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    # --- 作品に対する操作 ---------------------------------------------
    def _project_post(self, slug, action):
        ctype = self.headers.get("Content-Type", "")
        if action == "/assets/voice":                                        # 人物の声の見本（アップロードして人物に紐付ける）
            return self._voice(slug, ctype)
        if action == "/assets/upload":
            return self._upload(slug, ctype)
        if action == "/cut_fix":
            return self._cut_fix(slug, ctype)
        if action in ("/canvas/upload", "/canvas/drawing"):
            return self._canvas_file(slug, action, ctype)
        if action == "/short_bgm_upload":                                   # Shot：手元の音楽を BGM 用に上げる（作品の bgm/）
            if "multipart/form-data" not in ctype:
                return self._error("multipart/form-data で送ってください")
            body = self._read_body()
            msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
            filename, data = None, None
            for part in msg.iter_parts():
                if part.get_filename():
                    filename, data = part.get_filename(), part.get_payload(decode=True)
            if not data or not filename:
                return self._error("ファイルがありません")
            try:
                rel = SH.add_upload(slug, filename, data)
            except ValueError as e:
                return self._error(str(e))
            _log(slug, "BGM の曲をアップロードした", filename)
            return self._json({"rel": rel, "library": SH.uploads(slug) + SH.bgm_library()})
        d = self._read_json()
        if action == "/short_bgm_delete":                                   # アップロードした曲を消す（使っていないものだけ）
            try:
                SH.delete_upload(P.load(slug), str(d.get("rel") or ""))
            except ValueError as e:
                return self._error(str(e), 409)
            _log(slug, "BGM の曲を消した", str(d.get("rel") or ""))
            return self._json({"library": SH.uploads(slug) + SH.bgm_library()})
        if action == "/canvas":
            return self._canvas(slug, d)
        if action == "/delete":                                       # ゴミ箱に入れる（前はフォルダごと消していた）。動いている一括生成・順番待ちは止める
            if J.running_for(slug):
                return self._error("処理中の作品はゴミ箱に入れられません。終わってからもう一度押してください", 409)
            stop_make_rest(slug)
            P.trash(slug, user=AUTH.current())
            return self._json({"ok": True, "trash_days": P.TRASH_DAYS})
        if action == "/restore":
            try:
                P.restore(slug, user=AUTH.current())
            except ValueError as e:
                return self._error(str(e), 409)
            return self._json({"ok": True})
        if action == "/purge":                                        # 画像・動画を今すぐ消す（記録と費用は残す）
            try:
                freed = P.purge(slug, user=AUTH.current())
            except ValueError as e:
                return self._error(str(e), 409)
            return self._json({"ok": True, "freed": freed})
        if action.startswith("/assist/"):
            return self._assist(slug, action, d)
        if action == "/rate":                                                # 版の星（1〜3、0 で消す）。差分保存でアシスト中・生成中でも通す
            def _rate(pj):
                c = P.get_cut(pj, int(d["n"]))
                c["video"]["versions"][int(d["idx"])]["stars"] = max(0, min(3, int(d.get("stars") or 0)))
            P.update_fresh(slug, _rate)
            _log(slug, "版に★を付けた", f"{P.beat_label(P.load(slug), int(d['n']))} v{int(d['idx']) + 1} ★{int(d.get('stars') or 0)}")
            return self._json(project_view(slug))
        if action == "/unattended":                                          # 全ビート一括動画生成：{op:start, ep, targets, max_parallel, max_retries, confirm} / {op:stop}
            if d.get("op") == "stop":
                stop_make_rest(slug)
                _log(slug, "一括生成を止めた")
                return self._json(project_view(slug))
            pj = P.load(slug)
            if (pj.get("unattended") or {}).get("active"):
                return self._error("全ビート一括動画生成はすでに動いています", 409)
            missing = assist_missing(pj)
            if missing:
                return self._error(assist_missing_text(missing, "全ビート一括動画生成"), 409)
            ep_id = d.get("ep") or ((pj.get("episodes") or [{}])[0].get("id"))
            ep_cuts = [c for c in pj["cuts"] if c.get("episode") == ep_id]
            tg = d.get("targets", "missing")
            if isinstance(tg, list):
                targets = [int(x) for x in tg if any(c["n"] == int(x) for c in ep_cuts)]
            elif tg == "all":
                targets = [c["n"] for c in ep_cuts]
            else:
                targets = [c["n"] for c in ep_cuts if P.selected_version(c, "video") is None]
            if not targets:
                return self._error("対象のビートがありません", 409)
            need = _confirm_needed(pj, "video", targets, True)
            if need and not d.get("confirm"):
                return self._json({"confirm": need}, 409)
            mp = int(d.get("max_parallel") or video_parallel())        # 一度に順番待ちへ出しておく本数（既定は全体の同時生成の上限）
            _unattended_start(slug, ep_id, targets, max(1, min(mp, 8)), max(0, min(int(d.get("max_retries", 3)), 5)))
            threading.Thread(target=_unattended_step, args=(slug,), daemon=True).start()   # すぐ 1 周（応答を待たせない）
            _log(slug, "残りの動画を作り始めた", f"ビート {', '.join(map(str, targets))}")
            return self._json(project_view(slug))
        if action in ("/route", "/route_decide"):                          # ビートごとの動画モデルの振り分け（main＝作品のモデル／モデルのキー）と、アシストの提案の承認・見送り。管理者だけ
            if not _admin_ok(self.user):
                return self._error("動画の振り分けは管理者だけが変えられます", 403)
            n = int(d.get("n") or 0)
            try:
                if action == "/route":
                    r = d.get("route") or "main"
                    P.update_fresh(slug, lambda pj2: P.set_route(pj2, n, r, by=(self.user or {}).get("id")))
                    _log(slug, "動画の振り分けを変えた", f"{P.beat_label(P.load(slug), n)} → {M.ROUTES.get(r) or (M.VIDEO_MODELS[r].name_ja if r in M.VIDEO_MODELS else r)}")
                else:
                    ok = bool(d.get("approve"))
                    P.update_fresh(slug, lambda pj2: P.decide_route(pj2, n, ok, by=(self.user or {}).get("id")))
                    _log(slug, "振り分けの提案を承認した" if ok else "振り分けの提案を見送った", P.beat_label(P.load(slug), n))
            except (ValueError, KeyError) as e:
                return self._error(str(e), 409)
            return self._json(project_view(slug))
        if action in ("/gate", "/act", "/bible"):                           # 長編：章の承認の印・幕・バイブル
            try:
                if action == "/gate":
                    LF.set_gate(slug, int(d["n"]), d.get("gate") or "", on=bool(d.get("on", True)), user=(self.user or {}).get("id"))
                    _log(slug, "承認の印を付けた" if d.get("on", True) else "承認の印を外した", f"第 {d['n']} 章・{dict(LF.GATES).get(d.get('gate'), d.get('gate'))}")
                elif action == "/act":
                    LF.set_act(slug, int(d["n"]), int(d["act"]) if d.get("act") else None)
                else:
                    LF.set_bible(slug, d.get("text") or "")
                    _log(slug, "バイブルを直した")
            except (ValueError, KeyError) as e:
                return self._error(str(e), 409)
            return self._json(project_view(slug))
        if action == "/autopilot":                                           # 全自動で動画まで：{op:start, eps?} / {op:stop} / {op:upto, n}＝第 n 話まで作る（作る話数 settings.make_until を上げて続きを作る）
            if d.get("op") == "upto":                                         # 第 n 話まで作る（話の一覧で、作る話数の先の話を押した）
                missing = assist_missing(P.load(slug))
                if missing:
                    return self._error(assist_missing_text(missing), 409)
                res = {}
                try:
                    P.update_fresh(slug, lambda pj2: res.update(r=make_upto(pj2, d.get("n") or 0, user=AUTH.current_id())))
                except (ValueError, TypeError) as e:
                    return self._error(str(e), 409)
                if res.get("r") == "start":
                    threading.Thread(target=_autopilot_step, args=(slug,), daemon=True).start()
                _log(slug, f"第 {d.get('n')} 話まで作る")
                v = project_view(slug); v["autopilot_result"] = res.get("r")
                return self._json(v)
            if d.get("op") == "stop":                                         # 「一括生成」の「止める」は、プロンプト書き・一括生成・話の順番待ちをまとめて止める
                stop_make_rest(slug)
                _log(slug, "一括生成を止めた")
                return self._json(project_view(slug))
            missing = assist_missing(P.load(slug))
            if missing:
                return self._error(assist_missing_text(missing), 409)
            res = {}
            try:                                                            # 動いていれば順番待ちに足す。一括生成が動いていれば、終わるのを待ってから始まる
                P.update_fresh(slug, lambda pj2: res.update(r=autopilot_start(pj2, d.get("eps"), user=AUTH.current_id(),
                                                                         max_retries=d.get("max_retries", 3), redo_all=d.get("targets") == "all")))
            except ValueError as e:
                return self._error(str(e), 409)
            if res.get("r") == "none":
                return self._error("その話はもう「一括生成」の順番に入っています", 409)
            if res.get("r") == "start":
                threading.Thread(target=_autopilot_step, args=(slug,), daemon=True).start()
            _log(slug, "一括生成を始めた" if res.get("r") == "start" else "一括生成の順番待ちに足した",
                 "、".join(f"第 {e['n']} 話" for e in P.load(slug).get("episodes") or [] if e["id"] in (d.get("eps") or [])))
            v = project_view(slug); v["autopilot_result"] = res.get("r")
            return self._json(v)
        if action == "/archive":                                             # アーカイブにする／戻す（持ち主か管理者）：{archived: bool}
            P.set_archived(slug, bool(d.get("archived")), user=AUTH.current())
            return self._json({"ok": True})
        if action == "/team":                                                # 組織への共有（持ち主か管理者）：{shares: [{org, role: edit|review}]}。今までの {team: id|null} も受ける
            if d.get("shares") is not None:
                shares, seen = [], set()
                for x in (d.get("shares") or []):
                    tid, role = str((x or {}).get("org") or "").strip().lower(), (x or {}).get("role") or "edit"
                    if not tid or tid in seen:
                        continue
                    if role not in AUTH.ROLES:
                        return self._error("共有の権限は edit（編集）か review（審査）です")
                    if AUTH.get_team(tid) is None:
                        return self._error("その組織はありません", 404)
                    seen.add(tid)
                    shares.append({"org": tid, "role": role})
            else:
                tid = (d.get("team") or "").strip().lower() or None
                if tid and AUTH.get_team(tid) is None:
                    return self._error("その組織はありません", 404)
                shares = [{"org": tid, "role": "edit"}] if tid else []

            def put(pj):
                pj["shares"] = shares
                pj["team"] = next((x["org"] for x in shares if x["role"] == "edit"), None)   # 互換：最初の編集の共有先
            P.update_fresh(slug, put)                                        # 持ち主（owner）・組織（org）・費用の付け先は変えない
            _access_cache.pop(slug, None)
            _log(slug, "共有先を変えた" if shares else "共有をやめた", "、".join(f"{AUTH.team_name(x['org'])}（{'編集' if x['role'] == 'edit' else '審査'}）" for x in shares))
            return self._json(project_view(slug))
        if action == "/ack":                                                 # 警告の承知：{n, text, undo?}。差分保存でアシスト中・生成中でも通す
            hit = {}
            P.update_fresh(slug, lambda pj: hit.setdefault("w", P.ack_warning(pj, int(d["n"]), d.get("text") or "", undo=bool(d.get("undo")))))
            if hit.get("w") is None:
                return self._error("その警告は見つかりません（本文が変わったか、すでに消えています）", 404)
            _log(slug, "警告を戻した" if d.get("undo") else "警告を承知した", f"{P.beat_label(P.load(slug), int(d['n']))}: {str(d.get('text') or '')[:60]}")
            return self._json(project_view(slug))
        if action == "/select" and d.get("kind") == "video":              # 動画の版の採用は video.selected だけを差分保存（アシスト中・生成中でもプレビューを自由に）
            P.update_fresh(slug, lambda pj: P.select_version(pj, int(d["n"]), "video", int(d["idx"])))
            _log(slug, "動画の版を採用した", f"{P.beat_label(P.load(slug), int(d['n']))} v{int(d['idx']) + 1}")
            return self._json(project_view(slug))
        if action in ("", "/swap", "/select", "/video_pending", "/assets/add", "/assets/delete", "/assets/looks", "/assets/primary", "/assets/ref", "/assets/remove_image", "/mark_dirty", "/cuts", "/episodes"):
            if _blocking_job(slug):
                return self._error("生成中は編集できません。終わるまで待ってください", 409)
            if action == "/assets/delete" and P.find_asset(P.load(slug), d.get("id", "")) and P.find_asset(P.load(slug), d["id"])[1].get("status") == "running":
                return self._error("生成中の素材は削除できません", 409)
            if A.running(slug):
                return self._error("AI アシストが応答中は編集できません。終わるまで待つか、停止してください", 409)
            with _edit_lock:
                pj = P.load(slug)
                if action == "":
                    P.update_fields(pj, d)
                elif action == "/swap":
                    PR.swap_asset(pj, int(d["n"]), d["old"], d["new"])
                elif action == "/select":
                    P.select_version(pj, int(d["n"]), d["kind"], int(d["idx"]))
                    if d["kind"] == "board":
                        P.mark_dirty(pj, int(d["n"]), board=False, video=True)
                elif action == "/video_pending":                              # 生成キューの操作：cancel＝見張りを止める（向こうの処理は続くことがある）、delete＝失敗・中止の枠を消す
                    cut = P.get_cut(pj, int(d["n"]))
                    entry = next((e for e in cut["video"].get("pending", []) if e["id"] == d.get("id")), None)
                    if entry is None:
                        return self._error("そのキューは見つかりません（すでに完成したか消えています）", 404)
                    if d.get("op") == "cancel" and entry.get("status") == video.LOCAL_WAIT:   # Motto Studio の順番待ち：まだ送っていないのでその場で取り消す
                        entry.update(status="cancelled", error="順番待ちを取り消しました", progress=None)
                    elif d.get("op") == "cancel":
                        if entry.get("status") != "submitted":
                            return self._error("このキューは動いていません", 409)
                        entry["cancel_requested"] = True                     # 見張っているジョブが次の確認で拾って cancelled にする
                        if entry.get("request_id"):                          # 生成先にも中止を伝える。伝えないと向こうの待ち行列に残って後の生成を待たせる
                            threading.Thread(target=video.cancel_remote, args=(entry["request_id"],), daemon=True).start()
                        if d.get("id") not in J.running_entries(slug):        # 誰も見張っていなければ今ここで止める
                            entry.update(status="cancelled", error="中止しました（向こうの処理は続くことがあります）")
                            entry.pop("progress", None)
                    elif d.get("op") == "delete":
                        if entry.get("status") in ("submitted", video.LOCAL_WAIT):
                            return self._error("動いているキューは先に中止してください", 409)
                        cut["video"]["pending"] = [e for e in cut["video"]["pending"] if e["id"] != d.get("id")]
                    else:
                        return self._error("不明な操作です")
                    P.refresh_video_status(cut)
                elif action == "/assets/add":
                    P.add_asset(pj, d["kind"], d["id"], d.get("name_ja", ""), d.get("description_en", ""),
                                d.get("role_ja", ""), d.get("voice_en", ""), d.get("staging_en", ""),
                                d.get("appearance_ja", ""), d.get("personality_ja", ""), d.get("extras_ja", ""), d.get("extras_en", ""))
                    if d.get("short_en"):
                        _need_asset(pj, d["id"])[1]["short_en"] = d["short_en"]
                elif action == "/assets/delete":
                    P.delete_asset(pj, d["id"])
                elif action == "/assets/looks":                  # 人物の外見：追加・削除・メインにする
                    op = d.get("op")
                    if op == "add":
                        P.add_look(pj, d["id"], d.get("look", ""), d.get("name_ja", ""), d.get("appearance_ja", ""), d.get("description_en", ""))
                    elif op == "delete":
                        P.delete_look(pj, d["id"])
                    elif op == "main":
                        P.set_main_look(pj, d["id"])
                    else:
                        raise ValueError("不明な外見の操作です")
                elif action == "/assets/primary":
                    P.set_primary(pj, d["id"], int(d["idx"]))
                elif action == "/assets/ref":
                    P.toggle_ref(pj, d["id"], int(d["idx"]), bool(d.get("on", True)))
                elif action == "/assets/remove_image":                         # 画像を 1 枚だけ削除
                    P.remove_image(pj, d["id"], int(d["idx"]))
                elif action == "/mark_dirty":
                    P.mark_dirty(pj, int(d["n"]), board=bool(d.get("board", True)), video=True)
                elif action == "/cuts":                      # カットの追加・削除・移動
                    op = d.get("op")
                    if op == "insert":
                        new_n = P.insert_cut(pj, int(d.get("after") or 0))["n"]
                    elif op == "delete":
                        P.delete_cut(pj, int(d["n"]))
                    elif op == "move":
                        P.move_cut(pj, int(d["n"]), int(d.get("direction", 1)))
                    else:
                        raise ValueError("不明なカット操作です")
                elif action == "/episodes":                  # エピソードの追加・削除
                    op = d.get("op")
                    if op == "add":
                        new_ep = P.add_episode(pj)["id"]
                    elif op == "delete":
                        P.delete_episode(pj, d["id"])
                    elif op == "split_scenes":                    # 場面ごとに別の話（Film Studio のシーン）に分ける
                        P.split_scenes_to_episodes(pj, d["id"])
                    elif op == "insert_beat":                     # ビート帯の「＋」：after_n の後ろ（None なら先頭）にビートを足す（脚本にも行を足す）
                        new_n = P.insert_beat(pj, d["id"], d.get("after_n"), d.get("seconds", 5))
                    elif op == "delete_beat":                     # ビートを削除（脚本の行も消す）
                        P.delete_beat(pj, d["id"], int(d["n"]))
                    elif op == "reset_refs":                      # 手直しの固定を全ビート解除して、宣言／脚本から参照を作り直す
                        for c in pj["cuts"]:
                            if c.get("episode") == d["id"]:
                                c["refs_manual"] = False
                        synced = P.sync_cuts_from_scenes(pj, d["id"])
                    elif op == "sync_cuts":                       # 脚本のショットからカットを作る／更新する（動画制作画面を開くとき）
                        synced = P.sync_cuts_from_scenes(pj, d["id"])
                    else:
                        raise ValueError("不明なエピソード操作です")
                P.save(pj)
            _log(slug, *_describe_edit(action, d, pj))
            view = project_view(slug)
            if action == "/cuts" and d.get("op") == "insert":
                view["new_n"] = new_n
            if action == "/episodes" and d.get("op") == "insert_beat":
                view["new_n"] = new_n
            if action == "/episodes" and d.get("op") == "add":
                view["new_ep"] = new_ep
            if action == "/episodes" and d.get("op") == "sync_cuts":
                view["synced"] = synced
            return self._json(view)
        if action == "/assets/import_images":                         # ボードからインポート：画像だけ（設定はそのまま。生成中でもよい）
            if not self._can_import_from(d.get("src")):
                return self._forbid()
            P.update_fresh(slug, lambda pj: images.import_images_from(pj, d["src"], d["src_id"], d["id"]))
            _log(slug, "ボードから画像を取り込んだ", f"{d.get('src')} の {d.get('src_id')} → {d.get('id')}")
            return self._json(project_view(slug))
        if action == "/assets/import_from":
            if not self._can_import_from(d.get("src")):
                return self._forbid()
            if J.running_for(slug):
                return self._error("生成中は編集できません", 409)
            with _edit_lock:
                pj = P.load(slug)
                images.import_from_project(pj, d["src"], d["id"], d.get("new_id"), into=d.get("into"))   # into＝既存の人物に見た目だけ当てる
            _log(slug, "ライブラリから素材を当てた", f"{d.get('src')} の {d.get('id')} → {d.get('into') or d.get('new_id') or d.get('id')}")
            return self._json(project_view(slug))
        if action == "/thumbnail":                                           # サムネイル：{op: generate, extra, with_title, title} / {op: primary, idx} / {op: badge, idx} / {op: delete, idx} / {op: prompt}
            op = d.get("op")
            pj = P.load(slug)
            t = pj.get("thumbnails") or {}
            if op == "prompt":
                return self._json({"prompt": TH.thumb_prompt(pj, d.get("extra") or "", bool(d.get("with_title", True)), d.get("title")), "refs": [str(c["path"].relative_to(P.PROJECTS_DIR / slug)) for c in TH.candidates(pj)]})   # refs＝素材の候補（使うものは作るときに Terra が選ぶ）
            if op == "generate":
                if t.get("status") == "running" and time.time() - float(t.get("started_at") or 0) < 900:
                    return self._error("いまサムネイルを作っています。終わるまで待ってください", 409)
                job = J.start(slug, "thumbnail", "サムネイルを作る", lambda j: TH.generate(P.load(slug), d.get("extra") or "", bool(d.get("with_title", True)), report=j.report, title=d.get("title")), exclusive=False)
                _log(slug, "サムネイルを作り始めた", (d.get("extra") or "")[:60])
                return self._json({"job": job.to_dict()})
            idx = int(d.get("idx", -1))
            if not (0 <= idx < len(t.get("images") or [])):
                return self._error("そのサムネイルはありません", 404)
            if op == "primary":
                P.update_fresh(slug, lambda pj: pj["thumbnails"].__setitem__("primary", idx))
                _log(slug, "代表のサムネイルを変えた", f"#{idx + 1}")
                return self._json(project_view(slug))
            if op == "badge":                                               # オリジナルの印（ロゴ）を付けた 1 枚を足す（あとから付けられる）
                if (t["images"][idx] or {}).get("badge"):
                    return self._error("このサムネイルには、もう印が付いています", 409)
                job = J.start(slug, "thumbnail_badge", "サムネイルに motto オリジナルの印を付ける", lambda j: TH.add_badge(P.load(slug), idx, report=j.report), exclusive=False)
                _log(slug, "サムネイルに motto オリジナルの印を付け始めた", f"#{idx + 1}")
                return self._json({"job": job.to_dict()})
            if op == "delete":
                def _del(pj):
                    tt = pj["thumbnails"]
                    rec = tt["images"].pop(idx)
                    try:
                        (P.PROJECTS_DIR / slug / rec["path"]).unlink()
                    except OSError:
                        pass
                    pr = int(tt.get("primary") or 0)
                    tt["primary"] = 0 if pr == idx else (pr - 1 if pr > idx else pr)
                P.update_fresh(slug, _del)
                _log(slug, "サムネイルを削除した", f"#{idx + 1}")
                return self._json(project_view(slug))
            return self._error("不明な操作です")
        if action == "/work_info":                                           # プロジェクト概要：{op: generate, fields?} / {op: save, fields}
            op = d.get("op")
            if op == "generate":                                              # AI で記入：空欄だけを埋める（fields があれば先に保存）
                if WI.running(P.load(slug)):
                    return self._error("いまプロジェクト概要を書いています。終わるまで待ってください", 409)
                if d.get("fields"):
                    WI.save(slug, d["fields"])
                if not WI.blanks(P.load(slug)):
                    return self._error("空欄がありません。AI に書かせたい項目を空にしてから押してください", 409)
                job = J.start(slug, "work_info", "プロジェクト概要を書く", lambda j: WI.generate(slug, report=j.report), exclusive=False)
                _log(slug, "プロジェクト概要を書き始めた", "")
                return self._json({"job": job.to_dict()})
            if op == "save":
                WI.save(slug, d.get("fields") or {})
                _log(slug, "プロジェクト概要を直した", ",".join(k for k in (d.get("fields") or {}) if k in WI.FIELDS))
                return self._json(project_view(slug))
            return self._error("不明な操作です")
        if action == "/assets/generate":
            aid = d["id"]
            ig = images.gen_state(P.load(slug))
            if not ig["ok"]:                                              # 止めているときはジョブを始めない
                return self._error(ig["why"], 409)
            kind, asset = _need_asset(P.load(slug), aid)
            if asset.get("status") == "running":
                return self._error("この素材はいま生成中です", 409)
            if d.get("image_model"):                                  # ▾ で選んだモデルで作る（作品の画像モデル設定を切り替える）
                if d["image_model"] not in {im["key"] for im in M.image_model_table()}:
                    return self._error("不明な画像モデルです")
                with _edit_lock:
                    pj = P.load(slug)
                    pj["settings"]["image_model"] = d["image_model"]
                    P.save(pj)
            cnt = int(d.get("count") or 1)
            job = J.start(slug, "assets", f"素材 {aid} を生成", lambda j: images.generate_asset(P.load(slug), kind, aid, d.get("prompt_en"), report=j.report, count=cnt), exclusive=False)
            _log(slug, "素材の生成を始めた", f"{aid}（{cnt} 枚）")
            return self._json({"job": job.to_dict()})
        if action == "/assets/genrefs":                                # 生成のお手本（参照画像）と使い方
            def _gr(pj):
                images.set_gen_refs(pj, d["id"], d.get("refs") if isinstance(d.get("refs"), list) else None, d.get("note"))
            P.update_fresh(slug, _gr)
            _log(slug, "生成のお手本を設定した", d["id"])
            return self._json(project_view(slug))
        if action == "/assets/angle":
            kind, aid = _need_asset(P.load(slug), d["id"])[0], d["id"].lstrip("@")
            job = J.start(slug, "assets", f"素材 {aid} の別アングルを生成",
                          lambda j: images.angle_asset(P.load(slug), kind, aid, d["angle_en"], d.get("base_idx"), report=j.report))
            return self._json({"job": job.to_dict()})
        if action == "/assets/edit":
            aid = d["id"]
            kind, _ = _need_asset(P.load(slug), aid)
            job = J.start(slug, "assets", f"素材 {aid} を微修正",
                          lambda j: images.edit_asset(P.load(slug), kind, aid, d["instruction"], d.get("base_idx"), report=j.report))
            return self._json({"job": job.to_dict()})
        if action == "/short_finish":                                  # Motto Studio Shot：「完成」（1 本に書き出した印。書き出し自体は export_joined）
            ep_f = d.get("ep") or _short_ep(P.load(slug))               # 完成の印は話ごと（複数話）
            P.update_fresh(slug, lambda p2: p2.setdefault("short_finished", {}).__setitem__(ep_f, P.now_iso()))
            P.log_activity(slug, "完成にした", "Motto Studio Shot", user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Motto Studio Shot")
            return self._json(project_view(slug))
        if action == "/short_publish":                                 # 発行先（motto_studio/publishers.py）へ、まだ出していない話を出す {target?, eps?: [話の番号]}
            from . import publishers as PUB
            only = None
            if d.get("eps") is not None:
                try:
                    only = {int(x) for x in d.get("eps") or []}
                except (TypeError, ValueError):
                    return self._error("話の番号が不正です")
            try:
                PUB.start(slug, target=d.get("target") or None, user=self.user, only=only)
            except PUB.PublishError as e:
                return self._error(str(e), 409)
            P.log_activity(slug, "発行した", str(d.get("target") or PUB.DEFAULT), user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Motto Studio Shot")
            return self._json(project_view(slug))
        if action == "/short_sub_style":                               # Shot：作品の字幕の見た目 {size, chars, pos}（作品のどの話の回にも同じ見た目で効く）
            st = {}
            for k, (lo, hi) in SH.sub_range(P.load(slug)).items():   # 範囲は作品の向きに合わせる（横は 1 行の文字数が多い）
                if lo == hi:                                           # 縦の作品は固定：送られても変えない
                    continue
                try:
                    v = int(d.get(k))
                except (TypeError, ValueError):
                    return self._error("字幕の見た目の値が不正です")
                if not lo <= v <= hi:
                    return self._error(f"字幕の見た目の値が範囲の外です（{lo}〜{hi}）")
                st[k] = v
            if "intro_fx" in d:                                        # 人物の紹介の出方（選べる）
                if d["intro_fx"] not in SH.INTRO_FX:
                    return self._error("人物紹介の出方の値が不正です")
                st["intro_fx"] = d["intro_fx"]
            def put(p2):
                if {k: SH.sub_style(p2)[k] for k in st} != st:              # 変わったときだけ（変えた時刻より前に焼いた字幕つきは焼き直しになる）
                    p2["sub_style"] = dict(st, at=time.time(), **({} if "intro_fx" in st else {"intro_fx": SH.sub_style(p2)["intro_fx"]}))   # 出方を送らない呼び出しでは今の出方を残す
            P.update_fresh(slug, put)
            return self._json(project_view(slug))
        if action == "/short_like":                                    # Shot：保存する動画のいいね促し。{on: true, ep, after}＝このビートの後ろに入れる、{on: false}＝外す（タイムラインでカットを選んで、その後ろに入れる）
            user = AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None
            on = bool(d.get("on"))
            ep_id, after = str(d.get("ep") or ""), int(d.get("after") or 0)
            pj = P.load(slug)
            if on and after:
                if not any(e["id"] == ep_id for e in pj.get("episodes") or []):
                    return self._error("話が見つかりません")
                if not any(c["n"] == after and c.get("episode") == ep_id for c in pj.get("cuts") or []):
                    return self._error("ビートが見つかりません")
            def f(p2):
                st = p2.setdefault("settings", {})
                st["short_like"] = on
                if on and after:
                    st.setdefault("short_like_after", {})[ep_id] = after
            P.update_fresh(slug, f)
            P.log_activity(slug, "保存の途中のいいね促し", f"{P.beat_label(pj, after)} の後ろに入れる" if on and after else "入れる" if on else "外す", user=user, source="Shot")
            return self._json(project_view(slug))
        if action == "/short_cutin":                                   # Shot：話の最後のカットインの 1 コマ。{ep, n, off}＝ビート n の頭から off 秒のコマにする、{ep, on: false}＝外す（各話の最後に 1 秒ほど入れる）
            user = AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None
            ep_id = str(d.get("ep") or "")
            pj = P.load(slug)
            if not any(e["id"] == ep_id for e in pj.get("episodes") or []):
                return self._error("話が見つかりません")
            if d.get("on") is False:
                P.update_fresh(slug, lambda p2: (p2.setdefault("settings", {}).setdefault("short_cutin", {})).pop(ep_id, None))
                P.log_activity(slug, "話の最後のカットイン", "外す", user=user, source="Shot")
                return self._json(project_view(slug))
            n = int(d.get("n") or 0)
            c = next((x for x in pj.get("cuts") or [] if x["n"] == n and x.get("episode") == ep_id), None)
            v = P.selected_version(c, "video") if c else None
            if not v or not v.get("path") or not (P.PROJECTS_DIR / slug / v["path"]).exists():
                return self._error("そのビートの動画が見つかりません")
            try:
                off = max(0.0, float(d.get("off") or 0))
            except (TypeError, ValueError):
                return self._error("時刻が読めません")
            pick = {"n": n, "path": v["path"], "off": round(off, 2)}     # 採用中の動画のファイルで覚える（あとで作り直しても、選んだ画のまま）
            P.update_fresh(slug, lambda p2: p2.setdefault("settings", {}).setdefault("short_cutin", {}).__setitem__(ep_id, pick))
            P.log_activity(slug, "話の最後のカットイン", f"{P.beat_label(pj, n)} の {off:.1f} 秒のコマにする", user=user, source="Shot")
            return self._json(project_view(slug))
        if action == "/short_endcard":                                 # Shot：保存する動画の最後に motto の画面を付けるか（{on}）
            on = bool(d.get("on"))
            P.update_fresh(slug, lambda p2: p2.setdefault("settings", {}).update(short_endcard=on))
            P.log_activity(slug, "保存の最後の motto の画面", "付ける" if on else "付けない",
                           user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
            return self._json(project_view(slug))
        if action == "/short_bgm_set":                                 # 作品の BGM のそろい（16 曲）を作る（無い曲だけ。respec＝指定から書き直す。最初に全部作っておく）
            if d.get("role") and d.get("id"):                          # 役目の曲を書庫の決まった曲にする（候補を試聴して選ぶ）
                try:
                    src = MU.choose(slug, str(d["role"]), str(d["id"]))
                except ValueError as e:
                    return self._error(str(e))
                except RuntimeError as e:
                    return self._error(str(e), 409)
                P.log_activity(slug, "BGM の曲を書庫から選んだ", f"{dict(MU.roles_of(P.load(slug))).get(d['role'], '')}：{src['title']}",
                               user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
                return self._json(project_view(slug))
            if d.get("role"):                                          # 1 曲だけ書庫から選び直す（BGM のタブから）
                try:
                    ok = MU.redo_one(slug, str(d["role"]))
                except ValueError as e:
                    return self._error(str(e))
                if not ok:
                    return self._error("いまほかの曲を選んでいます。終わってからもう一度", 409)
                P.log_activity(slug, "BGM の曲を選び直し始めた", dict(MU.roles_of(P.load(slug))).get(d["role"], ""),
                               user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
                return self._json(project_view(slug))
            if not MU.start(slug, respec=bool(d.get("respec"))):
                return self._error("いま選んでいます", 409)
            P.log_activity(slug, "BGM のそろいを書庫から選び始めた", "全部選び直す" if d.get("respec") else "",
                           user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
            return self._json(project_view(slug))
        if action == "/short_bgm":                                     # Shot：話の BGM を決める（rel＝曲、空なら無し。vol＝low｜lowmid｜mid｜high。loop＝曲が短いとき繰り返すか）
            pj = P.load(slug)
            ep = d.get("ep") or ((pj.get("episodes") or [{}])[0].get("id"))
            if not any(e["id"] == ep for e in pj.get("episodes") or []):
                return self._error("話がありません")
            if d.get("auto"):                                          # ビートの区間ごとに作品のそろいの曲を当てる（アシストが選ぶ。すでに自動なら reassign のときだけ当て直し、音量だけ変える）
                if not MU.ready(pj):
                    return self._error(f"作品の BGM（{len(MU.roles_of(pj))} 曲）がまだそろっていません", 409)
                cur = (pj.get("short_bgm") or {}).get(ep) or {}
                if d.get("vol") in SH.BGM_VOLS:                         # 音量は先に入れる（当て直しはこの音量を引き継ぐ）
                    P.update_fresh(slug, lambda p2: p2.setdefault("short_bgm", {}).setdefault(ep, {}).update(vol=d["vol"]))
                if d.get("reassign") or not cur.get("auto"):
                    MU.assign_start(slug, ep)
                    P.log_activity(slug, "BGM を区間ごとに当てた", P.ep_name(pj, P.episode_no(pj, ep)),
                                   user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
                return self._json(project_view(slug))
            if d.get("role") is not None:                              # 自動の当て方の 1 区間だけ曲を変える（range＝区間の番号、0 から）
                try:
                    MU.set_role(slug, ep, int(d.get("range")), str(d.get("role")))
                    if d.get("vol") in SH.BGM_VOLS:
                        P.update_fresh(slug, lambda p2: p2["short_bgm"][ep].update(vol=d["vol"]))
                except (ValueError, TypeError) as e:
                    return self._error(str(e))
                return self._json(project_view(slug))
            rel, vol, loop = (d.get("rel") or "").strip(), d.get("vol") or "mid", d.get("loop") is not False   # 送られなければ繰り返す
            if rel and not SH.bgm_file(rel, slug):
                return self._error("その曲はありません")
            if vol not in SH.BGM_VOLS:
                return self._error("音量が不正です")
            def _set(p2):
                m = p2.setdefault("short_bgm", {})
                if rel:
                    m[ep] = {"rel": rel, "vol": vol, "loop": loop}
                else:
                    m.pop(ep, None)
            P.update_fresh(slug, _set)
            if not rel:                                                # なしにした：その話の BGM 入りの動画（字幕つき・速くしたものも）は消す
                for r in SH.rounds(pj, ep):
                    for old in (P.PROJECTS_DIR / slug / "exports").glob(f"round{r['n']}_b*.mp4"):
                        old.unlink(missing_ok=True)
            P.log_activity(slug, "BGM を決めた" if rel else "BGM をなしにした", f"{P.ep_name(pj, P.episode_no(pj, ep))}" + (f"：{rel}（{SH.BGM_VOL_JA[vol]}{'' if loop else '・繰り返さない'}）" if rel else ""),
                           user=AUTH.public(AUTH.get_user(AUTH.current_id())) if AUTH.current_id() else None, source="Shot")
            return self._json(project_view(slug))
        if action == "/short_subtitle":                                # Motto Studio Shot：回 n の動画に字幕を焼き込む。本文 d は上で読み済み
            try:
                n = int(d.get("n"))
            except (TypeError, ValueError):
                return self._error("回の番号が不正です")
            pj = P.load(slug)
            r = next((x for x in SH.rounds(pj) if x["n"] == n), None)
            if not r:
                return self._error("その回がありません", 404)
            if not r.get("srt"):
                SH.ensure_subtitles(slug, n)
                return self._error("字幕をまだ作っています。少し待ってからもう一度押してください", 409)
            SH.burn(slug, n)
            return self._json(project_view(slug))
        if action == "/short_subtitle_redo":                           # Shot：回 n の字幕を消して聞き取りから組み直す
            try:
                n = int(d.get("n"))
            except (TypeError, ValueError):
                return self._error("回の番号が不正です")
            if not any(x["n"] == n for x in SH.rounds(P.load(slug))):
                return self._error("その回がありません", 404)
            if not SH.reset_subtitles(slug, n):
                return self._error("字幕を作っている途中です。終わってからもう一度押してください", 409)
            return self._json(project_view(slug))
        if action == "/short_intro_redo":                              # Shot：回 n の話の人物紹介を今の決まりで付け直し、字幕を作り直す（古い作り方のテロップを今の仕組みにそろえる）
            try:
                n = int(d.get("n"))
            except (TypeError, ValueError):
                return self._error("回の番号が不正です")
            pj = P.load(slug)
            if not any(x["n"] == n for x in SH.rounds(pj)):
                return self._error("その回がありません", 404)
            if not FW.intro_framework(pj):
                return self._error("この作品は、人物紹介を付け直せません（フレームワークの編集の段がありません）", 409)
            if not SH.redo_intros(slug, n):
                return self._error("人物紹介を付け直しているか、字幕を作っている途中です。終わってからもう一度押してください", 409)
            return self._json(project_view(slug))
        if action == "/short_reedit":                                  # Shot：回 n を今の編集（遷移・回想の見え方）でつなぎ直す
            try:
                n = int(d.get("n"))
            except (TypeError, ValueError):
                return self._error("回の番号が不正です")
            if not any(x["n"] == n for x in SH.rounds(P.load(slug))):
                return self._error("その回がありません", 404)
            if SH.working(slug, n, "sub") or SH.working(slug, n, "burn") or SH.working(slug, n, "bgm"):
                return self._error("この回の字幕か BGM を作っている途中です。終わってからもう一度押してください", 409)
            if not SH.reedit(slug, n):
                return self._error("この回を編集し直している途中です", 409)
            return self._json(project_view(slug))
        if action == "/short_fix":                                     # Motto Studio Shot：選んだビート／カットを文の指示でまとめて作り直す。本文 d は上で読み済み（二度読むと止まる）
            pj = P.load(slug)
            if not P.is_short(pj):
                return self._error("Motto Studio Shot の作品だけです", 409)
            uid = AUTH.current_id()
            try:
                if _short_fix_busy(pj):                                # 作っている最中：順番待ちに入れ、今の話の動画ができた切れ目で先に直す
                    _short_fix_queue(slug, d.get("items") or [], uid)
                    view = project_view(slug)
                    view["fix_queued"] = True
                    return self._json(view)
                _short_fix_begin(slug, d.get("items") or [], uid)
            except ValueError as e:
                return self._error(str(e), 409)
            return self._json(project_view(slug))
        if action == "/human_review":                                          # 人の審査：{op: put|regen|trim|exit|finish, ep, n, kind, t, note, a, b, how}。コマンド human-review と同じ関数（motto_studio/human_review.py）
            pj = P.load(slug)
            if not HR.on(pj):
                return self._error("この作品のフレームワークは人の審査を使いません", 409)
            ep_id, op, uid = d.get("ep") or _short_ep(pj), d.get("op"), AUTH.current_id()
            try:
                if op == "put":
                    HR.put(slug, d.get("n"), d.get("kind") or None, d.get("t"), d.get("note") or "", user=uid)
                elif op == "regen":
                    HR.regen(slug, ep_id, uid)
                elif op == "trim":
                    HR.trim(slug, d.get("n"), d.get("a"), d.get("b"), user=uid)
                elif op == "exit":
                    HR.choose_exit(slug, d.get("n"), d.get("how"), user=uid)
                elif op == "finish":
                    HR.finish(slug, ep_id, user=uid)
                else:
                    return self._error("不明な操作です", 400)
            except (ValueError, IndexError, FileNotFoundError) as e:
                return self._error(str(e), 409)
            return self._json(project_view(slug))
        if action == "/run":
            return self._run(slug, d)
        return self._error("不明な操作です", 404)

    def _create_project(self, d, after=None):
        """作品を作る（画面の POST /api/projects と v2 の POST /api/v1/projects が同じものを呼ぶ）。after(slug) は作ったあとに呼び、戻り値を応答に足す（v1 の start）"""
        if ((d.get("settings") or {}).get("studio") not in OPEN_STUDIOS) and not _admin_ok(self.user):   # Shot 以外は管理者だけ（studio が無い＝Studio）
            return self._error("Shot 以外の作品は管理者だけが作れます", 403)
        vr = M.video_ready()                                         # 動画を作る先が無いうちは作品を作らせない（作ってから失敗するより前で止める）
        if not vr["short"]:
            return self._error("使える動画モデルがありません。管理者が管理画面の「供給元とモデル」でモデルの供給元を追加・接続してください", 409)
        concept = (d.get("concept_ja") or "").strip()
        title = (d.get("title_ja") or "").strip() or (concept.splitlines()[0][:24] if concept else "")   # 題名が無ければ構想の冒頭を仮題にする
        if (d.get("settings") or {}).get("from_concept"):               # 構想から作る：構想の文を原作の欄に置き、フレームワークの原作の段（企画 → 原作）が原作に書き換える。その先は原作から作る作品と同じ
            try:
                total = int((d.get("settings") or {}).get("concept_episodes") or 0)
            except (TypeError, ValueError):
                total = 0
            _cid = (d.get("settings") or {}).get("framework")
            if not (_cid and FW.novel_part(FW.get(_cid))):
                return self._error("「構想から作る」は、原作の段のあるフレームワークを選んでください", 409)
            _picks, _pset = FW.picks_of(FW.get(_cid)), {}
            if _picks:                                                   # 構想をタップで選ぶ版：選んだジャンルとターゲットを構想の文にする（文は受け取らない）
                try:
                    _cp = (d.get("settings") or {}).get("concept_picks")
                    _cp = _cp if isinstance(_cp, dict) else {}
                    concept, _pg, _pt = FW.concept_from_picks(_picks, _cp.get("genres"), _cp.get("target"))
                except ValueError as e:
                    return self._error(str(e))
                _pset = {"concept_picks": {"genres": _pg, "target": _pt}}   # 選んだ物の控え（settings.genres・target_ja には入れない＝前の流れのカードや色合いの処理を動かさない）
                title = (d.get("title_ja") or "").strip() or "・".join(_pg)[:24]   # 仮題＝選んだジャンル（企画の段が題を付ける）
            if len(concept) < FW.CONCEPT_MIN:
                return self._error("構想を入れてください")
            if not FW.CONCEPT_EPISODES[0] <= total <= FW.CONCEPT_EPISODES[1]:
                return self._error("全部の話数を選んでください")
            d = dict(d, settings=dict(d["settings"], from_original=True, from_concept=True, concept_episodes=total, **_pset), original={"name": "構想.md", "text": concept, "readings": {}})
        orig = d.get("original") if (d.get("settings") or {}).get("from_original") else None   # 原作から作る：{name, text}
        if (d.get("settings") or {}).get("from_original") and not ((orig or {}).get("text") or "").strip():
            return self._error("原作のファイルを選んでください")      # 作品を作る前に止める（空の作品を残さない）
        if orig and len(orig.get("text") or "") > P.ORIGINAL_MAX_CHARS:
            return self._error(f"原作が長すぎます（{P.ORIGINAL_MAX_CHARS:,} 字まで）")
        did = (d.get("settings") or {}).get("framework")                # フレームワーク：原作から作る作品で、そのフレームワークが使える動画生成モデル（engines）のときだけ
        _st = d.get("settings") or {}
        _eng = FW.engine_for(dict(_st, video_model=_st.get("video_model") if _st.get("video_model") in M.usable_video_models() else None)) if P.is_short({"settings": _st}) else None   # 依頼文の種類（いま使えないモデルは下で受け取らないので、既定のモデルで見る）
        _fw = FW.get(did) if did else None
        if did and FW.is_hidden(did):                                    # 管理画面で隠したフレームワークは新しい作品に使わせない（作っている作品は続けられる）
            return self._error("そのフレームワークは管理者が隠しています（管理画面の「フレームワーク」で戻せます）", 409)
        if did and not (_fw and orig and _eng in _fw["engines"]):
            return self._error("このフレームワークは、原作から作る作品で、対応する動画生成モデルでだけ選べます" if _fw else "そのフレームワークはありません")
        if _fw and FW.unready(_fw):                                     # 段の送り先がこのサーバーで使えない：作ってから最初の段で止まるより前で止める
            return self._error("このフレームワークは、このサーバーではまだ使えません：" + "／".join(FW.unready(_fw)) + "（管理者が管理画面の「① 供給元とモデル」で足してください）", 409)
        slug = d.get("slug", "")
        if P.ID_RE.match(slug or "") and P.project_path(slug).exists():   # v2：ID が重なった（同じ秒に作った・ほかの人の作品）：あることを知らせずに末尾を足す
            import secrets as _sec
            slug = f"{slug}_{_sec.token_hex(2)}"
        pj = P.new_project(slug, title, concept, owner=(self.user or {}).get("id"))
        pj["org"] = AUTH.home_org((self.user or {}).get("id"))       # v2：作品は作った人の組織のもの（共有しても変わらない）
        # 新しい作品は「自分だけ」で始める（共有はカードの ⋯ → 組織で共有する）
        if d.get("settings"):                                        # スタート欄で選んだモデル・話数など（動画モデルは下で、いま使えるものだけ受け取る）
            P.update_fields(pj, {"settings": {k: v for k, v in d["settings"].items() if k != "video_model"}})
            if orig:                                                 # 原作から作る作品の 1 話の長さは選ばせない（2 分 30 秒）。FW の作品は FW の limits.episode_seconds
                pj["settings"]["target_seconds"] = FW.limit(pj, "episode_seconds", None) or P.ep_seconds_choice(d["settings"].get("target_seconds")) or P.ORIGINAL_EP_SECONDS   # FW が決めていればそれ、無ければ画面で選んだ長さ
            if (d["settings"].get("video_model") or "") in M.usable_video_models():   # 最初の画面で選んだ動画生成モデル（いま使えるものだけ）
                pj["settings"]["video_model"] = d["settings"]["video_model"]
            if FW.styles_of(pj) and pj["style"].get("art_style") not in FW.styles_of(pj):   # FW が画風を決めている：最初の 1 つにしておく（画面は作ったあとに選んだ画風を送る）
                P.update_fields(pj, {"style": {"art_style": FW.styles_of(pj)[0]}})
            if orig:                                                 # 原作を作品のフォルダ（original/原作.md）に置く
                P.save_original(pj, orig.get("name"), orig.get("text"), orig.get("readings"))   # 読み＝原作のルビ（/api/original/read が返したもの）
            P.save(pj)
        _log(pj["slug"], "作品を作った", title + ("（構想から）" if P.is_concept(pj) else "（原作から）" if orig else ""))
        extra = after(pj["slug"]) if after else {}
        return self._json(dict({"ok": True, "slug": pj["slug"]}, **(extra or {})))

    def _assist(self, slug, action, d):
        """AI アシスタントとの会話"""
        if action == "/assist/send":
            if _blocking_job(slug):                                  # 絵コンテなど、project.json を丸ごと書くジョブの間だけ止める
                return self._error("この処理（絵コンテ）の間はアシストに送れません。終わるまで待ってください", 409)
            A.send(slug, d.get("text", ""), context=d.get("context", ""), user=self.user, label=d.get("label"), notify=True,
                   lang=(self.user or {}).get("lang") or (self.headers.get("X-Motto-Lang") if self.headers.get("X-Motto-Lang") in ("zh", "en") else None))   # v2：返事の言語
            _log(slug, "アシストに依頼した", (d.get("label") or d.get("text") or "").strip().replace("\n", " ")[:120])
            return self._json(A.state(slug))
        if action == "/assist/stop":
            A.stop(slug)
            return self._json(A.state(slug))
        if action == "/assist/reset":
            A.reset(slug)
            _log(slug, "アシストの会話を新しくした")
            return self._json(A.state(slug))
        if action == "/assist/auth":
            return self._json({"auth": A.auth_status(force=True)})
        return self._error("不明な操作です", 404)

    def _run(self, slug, d):
        step = d.get("step")
        cuts = [int(x) for x in d.get("cuts", [])] or None
        force = bool(d.get("force"))
        pj = P.load(slug)
        if step == "assets":
            fn = lambda j: images.generate_missing(P.load(slug), ids=d.get("ids"), force=force, report=j.report, cancel=j.cancelled)
            label = "素材を生成"
        elif step == "boards":
            cnt = int(d.get("count") or 1)
            fn = lambda j: images.make_boards(P.load(slug), cuts=cuts, force=force, report=j.report, cancel=j.cancelled, count=cnt)
            label = "絵コンテを生成"
        elif step == "video":
            if _blocking_job(slug):
                return self._error("絵コンテの処理が終わるまで待ってください", 409)
            cuts = sorted(set(cuts)) if cuts else [c["n"] for c in video.targets_for(pj)]   # 生成＝キューに足す。同じビートでも別のキューとして同時に走る
            if not cuts:
                return self._error("生成するビートがありません（すべて完成しているか、生成中です）", 409)
            need = _confirm_needed(pj, "video", cuts, force)
            if need and not d.get("confirm"):
                return self._json({"confirm": need}, 409)
            by_model = _split_by_model(pj, cuts)                          # ビートごとの動画モデル（ビートで別のモデルを指定していればそのモデル）
            if d.get("cuts"):                                             # ビートを指定して押したときは、押した時点で検証する（一括は従来どおり、だめなビートだけ番が来て失敗）
                errs = [x for key, ns in by_model.items() for x in video.precheck_errors(pj, ns, key)]
                if errs:
                    if FS.is_film(pj):                                    # Film Studio の言葉に（「素材の段階」は Drama Studio の画面の言葉）
                        errs = [re.sub(r"^カット (\d+)", lambda m: "ビート " + P.label_of_cut(pj, int(m.group(1))), e).replace("（素材の段階で作ってください）", "（人物の札の下の「外見」の欄で「画像を作る」か「画像を取り込む」）" if re.search(r"@[a-z0-9_]+:[a-z0-9_]+ に画像", e) else "（札の「画像を作る」か「画像を取り込む」で入れてください）")
                                .replace("（絵コンテの段階で作ってください）", "（シーン札の「絵コンテ」で作ってください）") for e in errs]
                    return self._error("生成できません：" + "／".join(dict.fromkeys(errs))[:400], 409)
            try:                                                          # 順番待ちに入れ、空きを見て送る（生成先の同時実行の枠を超えて送らない）
                ids, dup = enqueue_video(pj, cuts)
            except ValueError as e:
                return self._error(str(e), 409)
            added = [n for n in cuts if n not in dup]
            if added:
                _log(slug, "動画の生成を順番待ちに入れた", "ビート " + ", ".join(map(str, added)))
            return self._json({"queued": ids, "cuts": added, "duplicate": dup})
        else:
            return self._error("不明な工程です")
        job = J.start(slug, step, label, fn, exclusive=(step not in ("assets", "video")), cuts=(cuts if step == "video" else None))   # 素材と動画（ビート単位）は同時に動いてよい
        _log(slug, label + "を始めた")
        return self._json({"job": job.to_dict()})

    def _cut_fix(self, slug, ctype):
        """ビートの一部のカットだけを直す（部分差し替え）。JSON か multipart（画像 1 枚を添えるとき）：
        {n, ver, shot, shot_to（省略で shot と同じ。続いたカットの範囲）, mode: "trim"|"recut", text_ja, presets:[…], force}。trim はすぐ新しい版、recut は順番待ち（優先の段）に入れる"""
        image_data, image_name = None, None
        if "multipart/form-data" in ctype:
            body = self._read_body()
            msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
            d = {}
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if part.get_filename():
                    image_name, image_data = part.get_filename(), part.get_payload(decode=True)
                else:
                    d[name] = part.get_payload(decode=True).decode("utf-8")
            d["presets"] = [x for x in (d.get("presets") or "").split(",") if x]
        else:
            d = self._read_json()
        try:
            n, k, i = int(d["n"]), int(d["ver"]), int(d["shot"])
            j = int(d["shot_to"]) if str(d.get("shot_to", "")).strip() not in ("", "None") else i
        except (KeyError, ValueError, TypeError):
            return self._error("n・ver・shot を数で指定してください")
        if _blocking_job(slug):
            return self._error("絵コンテの処理が終わるまで待ってください", 409)
        pj = P.load(slug)
        try:
            if d.get("mode") == "trim":
                kk = video.trim_version(pj, n, k, i, j, force=str(d.get("force")).lower() in ("1", "true"))
                return self._json(project_view(slug) | {"new_ver": kk})
            if d.get("mode") != "recut":
                return self._error("mode は trim か recut です")
            image = None
            if image_data:
                ext = Path(image_name or "").suffix.lower()
                if ext not in IMAGE_EXT:
                    return self._error("PNG / JPG / WebP の画像を選んでください")
                dest = P.paths(pj)["clips"] / "frames" / f"fix_{uuid.uuid4().hex[:8]}{ext}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(image_data)
                image = str(dest.relative_to(P.PROJECTS_DIR / slug))
            presets = d.get("presets") or []
            if isinstance(presets, str):
                presets = [x for x in presets.split(",") if x]
            eid = video.enqueue_fix(pj, n, k, i, text_ja=d.get("text_ja") or "", presets=presets, image=image, j=j)
        except (ValueError, IndexError, FileNotFoundError) as e:
            return self._error(str(e), 409)
        _queue_cache["at"] = 0                                           # 順番待ち（優先の段）から送る
        kick_dispatch()
        return self._json(project_view(slug) | {"queued": eid})

    def _canvas(self, slug, d):
        """Film Studio のキャンバス。op ごとに film.py の同じ関数を呼ぶ"""
        op = d.get("op") or ""
        try:
            if op in ("gen_image", "storyboard", "export"):                  # 時間のかかるもの：ジョブで動かす（画面は進み具合を見る）
                pj0 = P.load(slug)                                            # 始める前に確かめる（だめなら、ジョブを始めずにすぐ理由を返す）
                if op in ("gen_image", "storyboard"):
                    ig = images.gen_state(pj0)
                    if not ig["ok"]:
                        raise ValueError(ig["why"])
                if op == "export" and not [c for c in FS.timeline_items(pj0) if c["track"] in ("v1", "v2")]:
                    raise ValueError("Timeline に動画がありません（動画の札を Timeline へドラッグしてください）")
                if op == "gen_image":
                    n0 = FS.find_node(pj0, d["id"])
                    if not d.get("mode") and not (d.get("prompt") or (n0.get("data") or {}).get("prompt") or "").strip():
                        raise ValueError("作りたい画像の説明を書いてください")
                    def claim(pj):                                             # 二度押しで 2 本動かないよう、始める前に「作っています」にする（鍵の中で確かめて付ける）
                        m = FS.find_node(pj, d["id"])
                        if FS.is_running(m.get("data")):
                            raise ValueError("この札は今作っています。終わるまで待ってください")
                        m.setdefault("data", {}).update(status="running", started_at=time.time(), error=None)
                    P.update_fresh(slug, claim)
                if op == "storyboard":
                    FS.cut_by_id(pj0, d["cut"])
                if op == "gen_image":
                    nid = d["id"]
                    fn = lambda j: FS.generate_image(slug, nid, d.get("prompt"), int(d.get("count") or 1), d.get("mode") or None, report=j.report)
                    label = "画像を生成（キャンバス）"
                elif op == "storyboard":
                    cid = d["cut"]
                    fn = lambda j: FS.make_storyboard(slug, cid, report=j.report)
                    label = "絵コンテを生成（キャンバス）"
                else:
                    fn = lambda j: FS.timeline_export(slug, report=j.report)
                    label = "Timeline を書き出し"
                exp = FS.export_expected(pj0) if op == "export" else images.expected_image_secs(pj0, int(d.get("count") or 1) if op == "gen_image" else 1)
                job = J.start(slug, "canvas_" + op, label, fn, exclusive=False, expected=exp)
                _log(slug, label + "を始めた")
                return self._json({**project_view(slug), "job": job.to_dict()})
            made = {}                                                     # 足した札の id（画面が「最後の札」と取り違えないように返す）
            pre = None                                                    # 時間のかかるファイル作り（ffmpeg）は保存の鍵の外で先に
            if op in ("capture", "split_audio", "voice"):
                pj0 = P.load(slug)
                pre = (FS.capture_file(pj0, d["cut"], float(d.get("t") or 0), d.get("ver")) if op == "capture"
                       else FS.split_audio_file(pj0, d["cut"], d.get("ver")) if op == "split_audio"
                       else FS.voice_file(pj0, d["id"], d["aid"], d.get("start") or 0, d.get("seconds")))

            def fn(pj):
                FS.canvas(pj)
                if op == "sync":
                    FS.sync(pj)
                elif op == "organize":
                    FS.sync(pj)
                    if isinstance(d.get("sizes"), dict):
                        FS.set_sizes(pj, d["sizes"])
                    FS.organize(pj, sizes=d.get("sizes") if isinstance(d.get("sizes"), dict) else None)
                elif op == "to_asset":                                       # 画像の札 → 素材・外見の画像
                    FS.image_to_asset(pj, d["id"], d.get("aid") or "")
                elif op == "image_engine":                                   # 画像を作る送り先・モデル
                    FS.set_image_engine(pj, d.get("engine") or "")
                elif op == "sizes":                                          # 画面で測った札の実寸（新しい札を重ならずに置くため）
                    FS.set_sizes(pj, d.get("sizes") if isinstance(d.get("sizes"), dict) else {})
                elif op == "move":
                    FS.move_nodes(pj, d.get("moves"))
                elif op == "add":
                    made["id"] = FS.add_node(pj, d.get("type"), d.get("x"), d.get("y"), d.get("data") or {}, d.get("title"))["id"]
                elif op == "update":
                    FS.update_node(pj, d["id"], d.get("patch") or {})
                    FS.refresh_film_refs(pj)
                elif op == "delete":
                    FS.delete_node(pj, d["id"])
                    FS.refresh_film_refs(pj)
                elif op == "restore":
                    FS.restore_node(pj, d.get("node"), d.get("edges") or [])
                    FS.refresh_film_refs(pj)
                elif op == "duplicate":
                    made["id"] = FS.duplicate_node(pj, d["id"])["id"]
                elif op == "edge_add":
                    FS.add_edge(pj, d["from"], d["to"])
                    FS.refresh_film_refs(pj)
                elif op == "edge_del":
                    FS.delete_edge(pj, d["id"])
                    FS.refresh_film_refs(pj)
                elif op == "direction":
                    FS.set_direction(pj, d["cut"], d.get("patch") or {})
                elif op == "res":
                    c = FS.cut_by_id(pj, d["cut"])
                    if d.get("res") in ("480p", "720p"):
                        c["res"] = d["res"]
                    else:
                        c.pop("res", None)
                elif op == "capture":
                    FS.capture(pj, d["cut"], float(d.get("t") or 0), d.get("ver"), made=pre)
                elif op == "split_audio":
                    FS.split_audio(pj, d["cut"], d.get("ver"), made=pre)
                elif op == "voice":
                    FS.audio_to_voice(pj, d["id"], d["aid"], made=pre)
                elif op == "palette":
                    FS.palette(pj, d["id"])
                elif op == "apply_palette":
                    FS.apply_palette(pj, d.get("colors") or [])
                elif op == "style_samples":
                    FS.set_style_samples(pj, d.get("ids") or [])
                elif op == "timeline":
                    FS.timeline_set(pj, d.get("clips"), d.get("tracks"), d.get("magnet"), d.get("aspect"))
                elif op == "timeline_add":
                    made["id"] = FS.timeline_add(pj, d.get("cut"), d.get("node"), d.get("track"), d.get("start"))["id"]
                else:
                    raise ValueError("不明な操作です")
            P.update_fresh(slug, fn)
            if op not in ("move", "update", "timeline"):
                _log(slug, "キャンバスを操作した", op)
        except KeyError as e:
            return self._error(str(e.args[0] if e.args else e), 404)
        except (ValueError, RuntimeError) as e:
            return self._error(str(e), 409)
        return self._json({**project_view(slug), **({"node_id": made["id"]} if made.get("id") else {})})

    def _canvas_file(self, slug, action, ctype):
        """キャンバスに画像・動画・音を上げる（multipart: file, x, y）／手描き・3D の画を保存（multipart: id, file, strokes）"""
        if "multipart/form-data" not in ctype:
            return self._error("multipart/form-data で送ってください")
        body = self._read_body()
        msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
        fields, filename, data = {}, None, None
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                filename, data = part.get_filename(), part.get_payload(decode=True)
            else:
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        if not data:
            return self._error("ファイルがありません")
        num = lambda k: float(fields[k]) if fields.get(k) not in (None, "", "null") else None
        try:
            if action == "/canvas/upload":
                up = FS.upload_file(P.load(slug), data, filename or "upload.bin")      # ファイルは鍵の外で書く
                P.update_fresh(slug, lambda pj: FS.save_upload(pj, data, filename or "upload.bin", None, num("x"), num("y"), made=up))
                _log(slug, "キャンバスに上げた", filename or "")
            else:
                strokes = json.loads(fields["strokes"]) if fields.get("strokes") else None
                P.update_fresh(slug, lambda pj: FS.save_drawing(pj, fields.get("id", ""), data, strokes))
                P.update_fresh(slug, FS.refresh_film_refs)
        except KeyError as e:
            return self._error(str(e.args[0] if e.args else e), 404)
        except ValueError as e:
            return self._error(str(e), 409)
        return self._json(project_view(slug))

    def _voice(self, slug, ctype):
        """声の見本：multipart（id, file）で付ける／JSON {id, op: "delete"} で外す。人物ごとに 1 つ"""
        if "multipart/form-data" not in ctype:
            d = self._read_json()
            if d.get("op") == "generate":                                  # AI で作る（OpenAI 互換の音声合成。画面・コマンド・全自動とも voice_sample.generate）
                from . import voice_sample as VS
                pid = str(d.get("id", "")).lstrip("@").split(":")[0]
                f = P.find_asset(P.load(slug), pid)
                if not f or f[0] != "characters":
                    return self._error("人物が見つかりません", 404)
                if not VS.instruct_of(f[1]):
                    return self._error("この人物には声の説明がありません。先に声の説明を書いてください", 409)
                ok, why = VS.available()
                if not ok:
                    return self._error("声の見本を作れません：" + why, 409)
                if any(j.slug == slug and j.status == "running" and j.label.startswith(VOICE_JOB) for j in list(J._jobs.values())):
                    return self._error("声の見本を作っている途中です", 409)
                J.start(slug, "assets", f"{VOICE_JOB}（{f[1].get('name_ja') or pid}）", lambda j: VS.generate(P.load(slug), pid, report=j.report, cancel=j.cancelled), exclusive=False)
                _log(slug, "声の見本を AI で作り始めた", pid)
                return self._json(project_view(slug))
            if d.get("op") != "delete":
                return self._error("multipart/form-data で送ってください")
            try:
                P.update_fresh(slug, lambda pj: P.clear_voice(pj, d.get("id", "")))
            except KeyError as e:
                return self._error(str(e), 404)
            _log(slug, "声の見本を外した", d.get("id", ""))
            return self._json(project_view(slug))
        body = self._read_body()
        msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
        fields, filename, data = {}, None, None
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                filename, data = part.get_filename(), part.get_payload(decode=True)
            else:
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        if not data or not filename:
            return self._error("ファイルがありません")
        ext = Path(filename).suffix.lower()
        if ext not in P.VOICE_EXT:
            return self._error("音声ファイル（wav・mp3・m4a・ogg・flac）を選んでください")
        if len(data) > P.VOICE_MAX_BYTES:
            return self._error(f"声の見本は {P.VOICE_MAX_BYTES // (1024 * 1024)} MB までです", 413)
        pid = str(fields.get("id", "")).lstrip("@").split(":")[0]
        pj = P.load(slug)
        found = P.find_asset(pj, pid)
        if not found or found[0] != "characters":
            return self._error("人物が見つかりません", 404)
        rel = f"assets/characters/{pid}/voice_{time.strftime('%Y%m%d_%H%M%S')}{ext}"
        dest = P.PROJECTS_DIR / slug / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        try:
            secs = FF.duration(dest)
        except Exception:
            secs = 0.0
        lo, hi = P.VOICE_SECONDS
        if not (lo <= secs <= hi):
            dest.unlink(missing_ok=True)
            return self._error(f"声の見本は {lo:g}〜{hi:g} 秒にしてください（このファイルは {secs:.1f} 秒）", 409)
        P.update_fresh(slug, lambda pj2: P.set_voice(pj2, pid, rel, filename, secs))
        _log(slug, "声の見本をアップロードした", f"{pid}（{filename}・{secs:.1f} 秒）")
        return self._json(project_view(slug))

    def _upload(self, slug, ctype):
        """画像ファイルの取り込み（multipart/form-data: id, file）"""
        if "multipart/form-data" not in ctype:
            return self._error("multipart/form-data で送ってください")
        body = self._read_body()
        msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
        fields, filename, data = {}, None, None
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                filename, data = part.get_filename(), part.get_payload(decode=True)
            else:
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        if not data or not filename:
            return self._error("ファイルがありません")
        ext = Path(filename).suffix.lower()
        if ext not in IMAGE_EXT:
            return self._error("PNG / JPG / WebP の画像を選んでください")
        aid = fields.get("id", "")
        if _blocking_job(slug):                                  # 動画・絵コンテの生成中だけ止める（素材の生成中は update_fresh で共存できるので許可）
            return self._error("動画・絵コンテの生成中は取り込めません。終わるまで待ってください", 409)
        if P.find_asset(P.load(slug), aid) and P.find_asset(P.load(slug), aid)[1].get("status") == "running":
            return self._error("この素材はいま生成中です。終わってから取り込んでください", 409)
        if fields.get("as") == "ref":                                    # 生成のお手本の画像として取り込む（素材の画像には入れない）
            pj0 = P.load(slug)
            found = P.find_asset(pj0, aid)
            if not found:
                return self._error("素材がありません", 404)
            dest = images._next_path(images._asset_dir(pj0, found[0], aid) / "refs", "ref", ext=ext)
            dest.write_bytes(data)
            rel = "file:" + str(dest.relative_to(P.PROJECTS_DIR / slug))

            def _add(pj):
                a = P.find_asset(pj, aid)[1]
                images.set_gen_refs(pj, aid, list(a.get("gen_refs") or []) + [rel])
            P.update_fresh(slug, _add)
            _log(slug, "生成のお手本の画像を取り込んだ", f"{aid}（{filename}）")
            return self._json(project_view(slug))
        tmp = P.paths(P.load(slug))["assets"] / f"_upload_{uuid.uuid4().hex[:8]}{ext}"   # 同時アップロードで名前がぶつからないように
        tmp.write_bytes(data)
        try:
            with _edit_lock:
                pj = P.load(slug)
                images.import_asset(pj, None, aid, tmp, note_ja=fields.get("note_ja", ""))
        finally:
            tmp.unlink(missing_ok=True)
        _log(slug, "画像をアップロードした", f"{aid}（{filename}）")
        return self._json(project_view(slug))

    # --- ファイル配信 -------------------------------------------------
    def _static(self, name, ctype="text/html; charset=utf-8"):
        """画面のファイル。v2：ETag で「変わっていなければ 304」、大きいものは gzip（毎回 1.3 MB を取り直していた）。
        no-cache なので毎回確かめはする（出し直した画面はすぐ届く）"""
        path = STATIC / name
        st = path.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        data = _static_bytes(path, st, "gzip" in (self.headers.get("Accept-Encoding") or "") and st.st_size >= 2048)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if data[:2] == b"\x1f\x8b":
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _file(self, rel, w=0, name="", root=None):
        """projects/ 配下のファイルだけを Range 対応で返す（動画のシークに必須）。
        w＞0 なら長辺 w px の縮小 JPEG（画像はそのまま縮小、動画は 0.1 秒のコマ）を返す。
        ETag・Last-Modified を付け、同じなら 304（以前はトップだけで元の PNG 130 枚・223 MB を毎回取り直していた）"""
        base = (root or P.PROJECTS_DIR).resolve()                       # root：BGM の置き場（Shot の BGM の試聴）
        path = (base / rel).resolve()
        if base not in path.parents or not path.is_file():
            return self._error("ファイルがありません", 404)
        if w > 0:
            try:
                path = _thumb_for(base, path, w)
            except Exception as e:                                       # 縮小に失敗したら元のファイルを返す（表示は出る）
                print(f"[縮小版] {rel}: {e}", flush=True)
        st = path.stat()
        size = st.st_size
        etag = f'"{st.st_mtime_ns:x}-{size:x}"'
        if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if (b and a) else size - 1
            end = min(end, size - 1)
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "private, max-age=300" if w > 0 else "private, no-cache")   # 縮小版は 5 分は確かめに来ない（一覧の表紙 30 枚の確かめが、重い処理と重なって 1 枚 1 秒かかっていた）。ほかは毎回「同じか」を確かめ、同じなら 304
        self.send_header("ETag", etag)
        name = re.sub(r'[\x00-\x1f/\\"]', "", name or "")[:150]        # name＝保存するときの名前（ダウンロードのボタン用）
        if name and not w:
            self.send_header("Content-Disposition", f"attachment; filename=\"download{path.suffix}\"; filename*=UTF-8''{urllib.parse.quote(name)}")
        self.send_header("Last-Modified", time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(st.st_mtime)))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def _browse(self, d, kind):
        """BGM や画像を選ぶためのフォルダ一覧"""
        base = Path(d).expanduser() if d else Path.home()
        if not base.is_dir():
            return self._error("フォルダがありません", 404)
        exts = AUDIO_EXT if kind == "audio" else IMAGE_EXT
        dirs, files = [], []
        try:
            for e in sorted(base.iterdir(), key=lambda x: x.name.lower()):
                if e.name.startswith("."):
                    continue
                if e.is_dir():
                    dirs.append(e.name)
                elif e.suffix.lower() in exts:
                    files.append({"name": e.name, "size": e.stat().st_size})
        except PermissionError:
            return self._error("読めないフォルダです", 403)
        return self._json({"dir": str(base), "parent": str(base.parent), "dirs": dirs, "files": files})

    def _open(self, rel):
        base = P.PROJECTS_DIR.resolve()
        path = (base / rel).resolve()
        if base not in path.parents and path != base:
            return self._error("開けない場所です", 403)
        target = path if path.is_dir() else path.parent
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return self._json({"ok": True, "path": str(target)})


# ----------------------------------------------------------------------
# 起動
# ----------------------------------------------------------------------

def find_port(preferred=8770):
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("空いているポートが見つかりません")


TLS_ON = False                            # HTTPS で動いているか（cookie の Secure 属性に使う）
PROXY_ON = False                          # 前段のプロキシ（Cloudflare Tunnel / Caddy）の後ろで動いているか
CERT_DIR = P.ROOT / "cert"


def lan_ip():
    """この PC の LAN アドレス（案内表示用）"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 1))                         # 文書用のアドレス（UDP の connect は送らないので、経路の決まった自分の住所だけ分かる）
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def serve(port=8770, open_browser=True, host="127.0.0.1", tls=False, proxy=False):
    global TLS_ON, PROXY_ON
    PROXY_ON = bool(proxy)
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"エラー: {tool} が見つかりません。'sudo apt install ffmpeg' で入れてください。")
            return 1
    public = host not in ("127.0.0.1", "localhost", "::1") or proxy
    if public and not AUTH.enabled():                                # LAN・インターネットに公開するときはログイン必須
        print("エラー: 外から使えるようにするにはユーザー登録が必要です。先に  python -m motto_studio user add <ID> --admin  を実行してください。")
        return 1
    import ssl                                                     # 下の if tls でも使う（関数の頭で）
    if tls:
        crt, key = CERT_DIR / "motto.crt", CERT_DIR / "motto.key"
        if not (crt.exists() and key.exists()):
            print(f"エラー: 証明書がありません。  python -m motto_studio cert  で作ってください（{CERT_DIR}）")
            return 1
    port = find_port(port)
    scheme = "https" if tls else "http"
    url = f"{scheme}://127.0.0.1:{port}/"
    server = QuietServer((host, port), Handler)                   # 既定は自分の PC からのみ。--host 0.0.0.0 で LAN から
    server.daemon_threads = True
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(crt), str(key))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        TLS_ON = True
    print("=" * 58)
    print("  Motto Studio — AI ドラマ制作ツール")
    print(f"  ブラウザで開く: {url}")
    if proxy:
        print(f"  前段プロキシ（Cloudflare Tunnel / Caddy）経由で公開。ログイン必須。ユーザー: {', '.join(x['id'] for x in AUTH.list_users())}")
    elif public:
        print(f"  LAN から: {scheme}://{lan_ip()}:{port}/  （ログイン必須。ユーザー: {', '.join(x['id'] for x in AUTH.list_users())}）")
    elif AUTH.enabled():
        print("  ログイン: 有効（ユーザー登録あり）")
    print(f"  モード: {F.MODE}" + ("（疑似素材・課金なし）" if F.MODE == "mock" else "（送信せず表示のみ）" if F.MODE == "dry" else ""))
    print(f"  動画の送り先: {'設定済み' if F.key_status()['configured'] else '未設定（管理画面の「供給元とモデル」か .env の MOTTO_VIDEO_API_KEY）'}")
    print("  AI アシスト: " + ("疑似応答（--mock）" if A.MODE == "mock" else "管理画面の「AI」のアカウントで動きます"))
    print("  終了するには Ctrl+C を押してください")
    print("=" * 58, flush=True)
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        clear_stale_assets()                                          # 前のサーバーで途中で止まった素材の「生成中」を片付ける（まだ要求を受けていないので先に）
    except Exception as e:
        print("[素材の片付け] エラー:", e, flush=True)
    try:
        clear_stale_dispatch()                                        # 前のサーバーで送る途中で止まった順番待ちの「送り出し中」を外す（見張りが送り出しを始める前に）
    except Exception as e:
        print("[順番待ちの片付け] エラー:", e, flush=True)
    threading.Thread(target=_auto_watch_loop, daemon=True, name="auto-watch").start()   # 送信済みビートの見張りを自動で再開
    from . import factory as FAC                                       # v2：工場（制作リストの物語を人が押さずに作って公開する）
    FAC.start(f"{'https' if TLS_ON else 'http'}://127.0.0.1:{port}", tick_sec=int(os.environ.get("MOTTO_FACTORY_TICK") or FAC.TICK_SEC))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n終了しました。")
    finally:
        server.server_close()
    return 0
