"""カット動画の生成：全カットを一括送信 → 15 秒ごとに状態確認 → 完了分をダウンロード。中断しても再開できる"""
import os
import re
import time
import uuid
from pathlib import Path

from . import project as P
from . import models as M
from . import prompts as PR
from . import generation as F
from . import failures as FL
from . import ffmpeg_utils as FF
from . import dub as DUB

POLL_SEC = 15          # 状態確認の間隔（既定）
POLL_BY_STAGE = {"in_progress": 4, "downloading": 2, "submitted": 6, "queued": 10}   # 生成中は短く（完成を早く拾う）、順番待ちは普通に
POLL_WAITING = 30      # 生成先で順番待ちの間は長く（向こうのサーバーに負荷をかけない。空くのは分単位）
POLL_NET_DOWN = 60     # 生成先と通信できていない間はさらに長く（応答しない API に、多数の見張りが数秒ごとに待ちの要求を重ねないように）
MAX_ATTEMPTS = 3       # 一時的な失敗の自動再試行回数


def _noop(msg, done=None, total=None):
    pass


def _mock_fail_plan():
    """動作確認用：MOTTO_MOCK_FAIL="2:blocked,3:failed" でカット 2 をブロック、3 を失敗にする"""
    plan = {}
    for item in os.environ.get("MOTTO_MOCK_FAIL", "").split(","):
        if ":" in item:
            n, kind = item.split(":", 1)
            plan[int(n)] = kind.strip()
    return plan


def targets_for(project, cuts=None, force=False):
    """今回生成するカット。指定なしなら未完成・dirty・失敗（試行上限内）のもの（生成中のキューがあるものは除く）。
    指定ありなら、生成中でも構わず新しいキューを足す（同じビートを複数同時に生成できる）"""
    out = []
    for c in project["cuts"]:
        v = c["video"]
        if cuts and c["n"] not in cuts:
            continue
        if cuts or force:
            out.append(c)
            continue
        if any(e.get("status") in ("submitted", LOCAL_WAIT) for e in v.get("pending", [])):
            continue
        if v["status"] == "done" and not v.get("dirty"):
            continue
        if v["status"] == "blocked":
            continue
        if v["status"] == "failed" and len([e for e in v.get("pending", []) if e.get("status") in ("failed", "blocked")]) >= MAX_ATTEMPTS:
            continue
        out.append(c)
    return out


def _clip_path(project, cut, entry_id):
    """クリップの保存先。同じビートの複数のキューが同時に完成しても衝突しないよう、キューの id を付ける"""
    ver = len(cut["video"]["versions"]) + 1
    return P.paths(project)["clips"] / f"{P.cut_file_stem(cut)}_v{ver}_{entry_id}.mp4"


def _new_entry(model, secs, res, prompt, status="submitted"):
    return {"id": uuid.uuid4().hex[:8], "status": status, "endpoint": None, "request_id": None, "submitted_at": P.now_iso(),
            "model": model.key, "seconds": secs, "resolution": res, "prompt_sent": prompt, "attempts": 1, "error": None,
            "progress": {"started_at": time.time(), "stage": "submitted", "position": None, "expected": None}}


NET_ERROR_RE = re.compile(r"届きません|timed out|Connection|urlopen error|接続")


def _is_net_error(e):
    """通信の失敗（相手に届いていない・返事が無い）か"""
    return bool(NET_ERROR_RE.search(str(e)))


def cancel_remote(rid):
    """送り先にも中止を伝える（中止の口を持つバックエンドだけ）。伝えられたら True"""
    return F.cancel(rid)


def _notify_entry(project, cut, entry, ok, detail=""):
    """生成を始めた本人に通知する（自分が始めた生成キューが完了したら知らせる）。始めた人が分からない古いキューは、ログインありなら送らない"""
    try:
        from . import auth as _AUTH, notify as _N
        by = entry.get("by")
        if by is None and _AUTH.enabled():
            return
        if entry.get("batch") or P.is_short(project):                   # 一括生成の分と Motto Studio Shot は、終わったときにまとめて知らせる
            return
        label = P.beat_label(project, cut["n"])
        title = project.get("title_ja") or project["slug"]
        if ok:
            _N.push(by, "video_done", "動画ができました", f"{title}：{label} {detail}".strip(), slug=project["slug"], n=cut["n"])
        else:
            what = "ブロックされました" if entry.get("status") == "blocked" else "失敗しました"
            _N.push(by, "video_failed", f"動画の生成が{what}", f"{title}：{label}" + (f"（{str(detail)[:120]}）" if detail else ""), slug=project["slug"], n=cut["n"])
    except Exception:
        pass


ON_SLOT_FREE = None        # 1 本が終わったときに呼ぶ（server が kick_dispatch を入れる：空いた瞬間に次を送る）


LOCAL_WAIT = "waiting"     # Motto Studio の中で順番待ち（まだ生成先に送っていない）。生成先の並行数の上限を見て、あふれないように送る


def enqueue_local(project, cuts, model, batch=False, priority=0, by=None, save=True, fix=None):
    """指定ビートを Motto Studio の順番待ちに入れる（生成先にはまだ送らない）。server._dispatch_tick が空きを見て順に送る。返り値はキュー id のリスト。
    batch=True は「一括生成」（一括）の分＝非優先の段。by は始めた人（省略でログイン中の人）"""
    from . import auth as _AUTH
    by = by or _AUTH.current_id()
    from . import generation as _F, usage as _U
    _U.check(_U.payer_of(project.get("slug"), by), mode=_F.MODE, gens=max(1, len(cuts or [])))           # v2：順番待ちに入れる前に月の上限
    ids = []
    for n in cuts:
        cut = P.get_cut(project, n)
        entry = _new_entry(model, M.cut_seconds(project, model, cut), M.resolution_for(project, model, cut), None, status=LOCAL_WAIT)
        entry.update({"by": by, "queued_at": time.time(), "submitted_at": None, "progress": None, "src_sig": P.prompt_sig(cut), "priority": int(priority or 0)})   # priority 1＝管理者の割り込み
        if batch:
            entry["batch"] = True
        if fix:                                                         # 部分差し替え（カットだけ作り直す）
            entry.update(fix=fix, seconds=fix["gen_secs"])
        cut["video"].setdefault("pending", []).append(entry)
        P.refresh_video_status(cut)
        ids.append(entry["id"])
    if save:                                                           # save=False は呼び出し側の P.update_fresh の中（その保存で一緒に書く）
        _save_video(project, set(ids))
    return ids


def waiting_entries(project):
    """Motto Studio の順番待ちの要素（cut, entry）"""
    return [(c, e) for c in project["cuts"] for e in c["video"].get("pending", []) if e.get("status") == LOCAL_WAIT]


def _submit_cut(project, cut, model, report, batch=False, entry=None):
    """1 カットを送信して、キュー（video.pending）に 1 件足す。返り値はその要素（送信に失敗した要素も足す）"""
    n = cut["n"]
    rc = fix_shot_cut(project, cut, entry["fix"]) if entry and entry.get("fix") else cut   # 部分差し替え：そのカットだけの写しで送る文を作る（キューの状態は元のビートに書く）
    if entry and (entry.get("dub") or {}).get("voice_path"):            # 声を重ねる 2 段目（映像用）：映っていない人の声の行を外した写しで送る（dub.py）
        rc = DUB.silent_cut(project, cut, entry["dub"].get("lines"))
    elif not (entry and entry.get("fix")):                             # 声を重ねる 1 段目（声用）：語り手が映っていない語りのカットには、声用にだけ語り手を映す（声が別の人になるのを防ぐ。dub.voice_cut）
        rc = DUB.voice_cut(project, cut)
    prompt, refs, uses_board = PR.render_video(project, rc, model)
    board = P.selected_version(rc, "board") if uses_board else None
    board_url = F.ref_url(project, board) if board else None             # バックエンドにはローカルのパスで渡す（mock は印）
    ref_urls = [F.ref_url(project, img) for _, _, img in refs]
    last_url = None
    if rc.get("link_to_next") and board_url and model.flf_endpoint:      # 次カットの絵コンテを終わりの絵にする
        nxt = next((c for c in project["cuts"] if c["n"] == cut["n"] + 1), None)
        nb = P.selected_version(nxt, "board") if nxt else None
        if nb:
            last_url = F.ref_url(project, nb)
            prompt = prompt + "\nThe shot ends on the last frame: " + PR.expand_mentions(project, (nxt.get("prompt_en") or "")[:300], None) + \
                     "\nContinuous motion from the first frame to the last frame, no cut in between."
        else:
            report(f"カット {n}: 次のカットの絵コンテが無いので、開始フレームのみで生成します")
    voices = [P.PROJECTS_DIR / project["slug"] / v["path"] for _who, v in PR.voice_refs(project, rc, model.key)] if F.MODE == "real" else []   # 声の見本（送る文の「Audio N」と同じ順）
    endpoint, args = M.build_video_args(project, model, prompt, ref_urls, board_url=board_url, cut=rc,
                                        last_url=last_url, negative=PR.negative_text(project, cut) if last_url else None, audio_paths=voices)
    queued = entry is not None                                         # Motto Studio の順番待ちから送る（要素は作らず、同じ id のまま submitted にする）
    if queued:
        entry.update(_new_entry(model, M.cut_seconds(project, model, rc), M.resolution_for(project, model, rc), prompt) | {"id": entry["id"], "by": entry.get("by")})
        entry.pop("dispatched_at", None)
    else:
        entry = _new_entry(model, M.cut_seconds(project, model, cut), M.resolution_for(project, model, cut), prompt)
        try:                                                           # 始めた人（完了の通知先）
            from . import auth as _AUTH
            entry["by"] = _AUTH.current_id()
        except Exception:
            entry["by"] = None
    if batch:
        entry["batch"] = True                                          # 全ビート一括動画生成の分：動画ごとには知らせず、全部終わったときに 1 回
    entry["src_sig"] = P.prompt_sig(cut)                               # どのプロンプト（prompt_en）で作ったか。生成ボタンを光らせる判定に使う
    entry["endpoint"] = endpoint
    entry["progress"]["expected"] = M.expected_gen_seconds(project, model.key)
    if not queued:
        cut["video"].setdefault("pending", []).append(entry)
    try:
        rid = F.submit(endpoint, args)
    except (F.GenBlocked, F.GenFailed) as e:
        if queued and isinstance(e, F.GenFailed) and _is_net_error(e):  # 順番待ちから送って届かなかった → 失敗にせず順番待ちに戻す（次の周で送り直す）
            entry.update(status=LOCAL_WAIT, error=f"送れなかったので順番待ちに戻しました（{str(e)[:120]}）", progress=None, request_id=None)
            entry["net_fails"] = int(entry.get("net_fails") or 0) + 1
            P.refresh_video_status(cut)
            report(f"カット {n}: 送れなかったので順番待ちに戻します（{e}）")
            return entry
        entry["status"] = "blocked" if isinstance(e, F.GenBlocked) else "failed"
        entry["error"] = str(e)
        entry.pop("progress", None)
        FL.record_failed(project, cut, entry, e)                        # 生成できなかった記録
        P.refresh_video_status(cut)
        report(f"カット {n}: 送信できませんでした（{entry['status']}）{e}")
        _notify_entry(project, cut, entry, False, e)
        return entry
    entry["request_id"] = rid
    P.refresh_video_status(cut)
    report(f"カット {n}: 送信しました（{model.name_ja}、{entry['seconds']} 秒）→ キュー {entry['id']}")
    return entry


def _finish_entry(project, cut, entry, result, report, on_version=None):
    """完成した結果をダウンロードしてバージョンに追加し、キューから外す"""
    n = cut["n"]
    v = cut["video"]
    try:                                                                  # 別の見張り（他のサーバーやコマンド）が先に同じジョブを取り込んでいたら二重に追加しない
        fresh = P.load(project["slug"])
        fc = next((c2 for c2 in fresh.get("cuts", []) if c2.get("id") == cut.get("id")), None)
        if fc and entry.get("request_id") and any(ver.get("request_id") == entry["request_id"] for ver in (fc.get("video") or {}).get("versions", [])):
            entry["status"] = "done"
            report(f"カット {n}: 別の見張りが先に取り込み済みなので、そのまま採用します")
            return
    except Exception:
        pass
    dest = _clip_path(project, cut, entry["id"])
    fix = entry.get("fix")
    out = dest
    if fix:                                                            # 部分差し替え：生成したカットは _gen に置き、元の版に差し込んだものを新しい版にする
        dest = dest.with_name(dest.stem + "_gen.mp4")
    model = M.VIDEO_MODELS[entry.get("model") or project["settings"]["video_model"]]
    if F.MODE == "mock":
        time.sleep(3)                                                  # 画面の進捗表示を確かめられる程度に待つ
        plan = _mock_fail_plan()
        if plan.get(n) == "blocked":
            raise F.GenBlocked("mock: content_policy_violation")
        if plan.get(n) == "failed" and entry.get("attempts", 1) < 2:
            raise F.GenFailed("mock: temporary error")
        if plan.get(n) == "net" and (P.PROJECTS_DIR / ".mock_net_down").exists():   # 生成先に届かない状態の再現（印のファイルがある間だけ）
            raise F.GenFailed("生成先に届きません（mock）：<urlopen error [Errno 110] Connection timed out>")
        w, h = (1920, 1080) if P.aspect_of(project) == "16:9" else (1080, 1920)   # 長編は横
        FF.run(FF.mock_clip_cmd(dest, entry.get("seconds", 8), f"CUT {n}", tone_hz=330 + 40 * n, width=w, height=h))
        url = None
    else:
        url = M.video_url_from_result(result)
        F.download(url, dest)
    vs, as_ = FF.streams(dest)
    dur = FF.duration(dest)
    if vs is None or not (2.0 <= dur <= 40.0):
        raise F.GenFailed(f"ダウンロードした動画が不正です（映像 {bool(vs)}, 長さ {dur:.1f} 秒）")
    if as_ is None and not fix:
        report(f"カット {n}: 注意 音声トラックがありません")
    usd = M.estimate_video_usd(model, entry.get("resolution", "720p"), dur)
    usd_actual = result.get("usd_actual") if isinstance(result, dict) else None   # 送り先が返した実額（返す生成先だけ）
    extra = {"usd_actual": round(float(usd_actual), 4)} if usd_actual is not None else {}
    base = P.PROJECTS_DIR / project["slug"]
    dub = entry.get("dub") or {}
    ver_usd = usd                                                         # 版に書く費用（声を重ねた版は 2 本分）
    if not fix and not dub.get("voice_path"):
        lines = DUB.dub_lines(project, cut)
        if lines:                                                         # 声を重ねる 1 段目（声用）ができた：版にはせず、同じ要素のまま映像用を順番待ちに入れる（一括生成は同じ id で版を待つ）
            vdest = dest.with_name(dest.stem + "_voice.mp4")
            os.replace(dest, vdest)
            entry["dub"] = {"voice_path": str(vdest.relative_to(base)), "voice_prompt": entry.get("prompt_sent", ""), "voice_request_id": entry.get("request_id"),
                            "voice_model": model.key, "voice_usd": round(usd, 3), "lines": lines}
            F.log_cost(project, entry.get("endpoint", ""), usd, "video", cut=n, seconds=round(dur, 2), request_id=entry.get("request_id"), usd_actual=usd_actual)
            if entry.get("queued_at"):                                    # Motto Studio の順番待ちから来た分：順番待ちに戻し、送り出しが空きを見て送る
                entry.update(status=LOCAL_WAIT, request_id=None, progress=None, error=None)
                for k in ("submitted_at", "dispatched_at"):
                    entry.pop(k, None)
                P.refresh_video_status(cut)
                report(f"カット {n}: 声用ができました（映っていない人の声 {len(lines)} 行）→ 口を閉じた映像用を順番待ちに入れます")
            else:                                                         # 直接送る分：同じ要素のまますぐ送る（見張りは同じ id のまま続けて見る）
                report(f"カット {n}: 声用ができました（映っていない人の声 {len(lines)} 行）→ 口を閉じた映像用を送ります")
                _submit_cut(project, cut, model, report, batch=bool(entry.get("batch")), entry=entry)
            return
    if dub.get("voice_path"):                                             # 2 段目（映像用）ができた：声用の声をその行の区間だけ重ねて 1 本にする
        voice = base / dub["voice_path"]
        if not voice.exists():
            raise F.GenFailed("声を重ねる元（声用の動画）が見つかりません")
        pic = dest.with_name(dest.stem + "_pic.mp4")
        os.replace(dest, pic)
        try:
            spans, how = DUB.voice_spans(voice, dub.get("lines") or [], FF.duration(pic))
            DUB.merge(pic, voice, spans, dest)
            overlap = DUB.picture_overlap(pic, spans)
        except Exception as ex:                                           # 見張りが受けるのは GenFailed だけ（ほかの例外だとジョブごと止まる）
            raise F.GenFailed(f"声を重ねられませんでした（{str(ex)[:200]}）") from ex
        extra["dub"] = {**{k: dub.get(k) for k in ("voice_path", "voice_prompt", "voice_request_id", "voice_model", "voice_usd")},
                        "picture_path": str(pic.relative_to(base)), "lines": [{"who": x["who"], "text": x["text"]} for x in dub.get("lines") or []],
                        "spans": spans, "how": how, **({"overlap": overlap} if overlap >= DUB.OVERLAP_WARN else {})}
        ver_usd = usd + float(dub.get("voice_usd") or 0)
        if overlap >= DUB.OVERLAP_WARN:
            report(f"カット {n}: 注意 重ねた声の区間に、映っている人のセリフが {overlap} 秒重なっています")
        dur = FF.duration(dest)
    if fix:
        orig = P.PROJECTS_DIR / project["slug"] / fix["from_path"]
        if not orig.exists():
            raise F.GenFailed(f"差し込む元の版（v{fix['from_ver']}）の動画が見つかりません")
        a, b = fix["range"]
        fix["src_off"] = gen_offset(dest, b - a)
        take = b - a
        if fix.get("voice"):                                             # セリフごと作り直し：生成のセリフが切れないよう、話し終わり＋0.4 秒まで使う（版の長さが少し変わることがある）
            spans, _by = speech_spans(dest)
            if any(s < fix["src_off"] - 0.1 for s, _ in spans):          # 飛ばす冒頭にセリフがあるなら飛ばさない
                fix["src_off"] = 0.0
            last = max((e for _, e in spans), default=0.0)
            take = min(FF.duration(dest) - fix["src_off"], max(b - a, last - fix["src_off"] + 0.4))
            fix["take"] = round(take, 2)
        FF.splice(orig, dest, a, b, out, src_off=fix["src_off"], take=take, voice=bool(fix.get("voice")))   # 生成の src_off 秒から take 秒を使う。voice でなければ音声は元のまま
        src = next((ver for ver in v.get("versions") or [] if ver.get("path") == fix["from_path"]), {})
        extra.update({"fix": {k: x for k, x in fix.items() if k != "from_path"}, "gen_path": str(dest.relative_to(P.PROJECTS_DIR / project["slug"]))})
        entry["src_sig"] = src.get("src_sig") or entry.get("src_sig")    # 元の版と同じプロンプトから作った扱い（生成ボタンを光らせない）
        dest, dur = out, FF.duration(out)
    prog = entry.get("progress") or {}
    started = prog.get("started_at")
    P.add_version(project, n, "video", {
        "path": str(dest.relative_to(P.PROJECTS_DIR / project["slug"])), "url": url, "model": model.key,
        "prompt_sent": entry.get("prompt_sent", ""), "duration": round(dur, 2), "usd": round(ver_usd, 3),
        "resolution": entry.get("resolution"),                       # 費用の根拠（どの解像度の単価で見積もったか）
        "prompt_expanded": (result.get("expanded_prompt") if isinstance(result, dict) else None),   # 生成先が書き換えて実際にモデルへ送った文（返す生成先だけ）
        **({"model_note": str(result["note"])[:1200]} if isinstance(result, dict) and result.get("note") else {}),   # 作った側の確認メモ（返す生成先だけ）
        **({"work_seconds": int(result["work_seconds"])} if isinstance(result, dict) and result.get("work_seconds") else {}),   # 実際に作っていた時間（順番待ちを含まない）
        "request_id": entry.get("request_id"), "entry_id": entry["id"], "src_sig": entry.get("src_sig"), "by": entry.get("by"),
        "gen_seconds": int(time.time() - started) if started else None,   # 実測（次回の予想に使う）
        **({"profile": entry["profile"]} if entry.get("profile") else {}),   # 速い設定で作った版
        "wait_seconds": int(prog.get("running_at") - started) if started and prog.get("running_at") else None,   # 送信→生成開始までの待ち（生成先の空き待ちの実績）
        **extra,
    })
    entry["status"] = "done"
    F.log_cost(project, entry.get("endpoint", ""), usd, "video", cut=n, seconds=round(dur, 2), request_id=entry.get("request_id"), usd_actual=usd_actual)
    report(f"カット {n}: 完了 {dest.name}（{dur:.1f} 秒）")
    try:                                                                  # 履歴：動画ができた（生成を始めた人が付く）
        from . import auth as _AUTH
        if fix:
            P.log_activity(project["slug"], "カットを作り直した", f"{P.beat_label(project, n)} v{fix['from_ver']} の{_range_label(fix['shot'], fix.get('shot_to', fix['shot']))} → v{len(v.get('versions') or [])}", user=_AUTH.current(), source="生成")
        else:
            P.log_activity(project["slug"], "動画ができた", f"{P.beat_label(project, n)} v{len(v.get('versions') or [])}（{entry.get('model') or ''}）", user=_AUTH.current(), source="生成")   # v 番号は自分の写し（追加後）から。fresh は追加前なので 1 つ小さかった
    except Exception:
        pass
    _notify_entry(project, cut, entry, True, f"v{len(v.get('versions') or [])}")
    if on_version:                                                        # 版ができたことをサーバーに知らせる（自動レビュー用。生成スレッドは止めない）
        try:
            on_version(n, len(v.get("versions") or []))
        except Exception as ex:
            report(f"カット {n}: 完了通知に失敗（{ex}）")


def _save_video(project, own=None):
    """生成スレッドの変更を最新の project.json に写して保存する：担当キュー（own＝キュー id の集合）の要素と、それが作ったバージョンだけ。
    丸ごと保存すると生成中に画面やアシストが書いた内容を消し、他の同時ジョブのキューを古い写しで上書きしてしまう"""
    mine = P.all_assets(project)
    own = set(own) if own is not None else None

    def merge(fresh):
        by_id = {c["id"]: c for c in fresh.get("cuts", [])}
        for c in project["cuts"]:
            f = by_id.get(c["id"])
            if f is None:
                continue
            mv, fv = c["video"], f["video"]
            fv.setdefault("pending", [])
            my_entries = [e for e in mv.get("pending", []) if own is None or e["id"] in own]
            my_ids = {e["id"] for e in my_entries}
            flags = {e["id"]: e.get("cancel_requested") for e in fv["pending"]}        # 画面の「中止」の印は自分の写しで消さない
            requeue = {e["id"] for e in fv["pending"] if e.get("requeue_requested")}   # 「順番待ちに戻す」の印も（送信中のまま、まだ自分が扱っていないときだけ）
            for e in my_entries:
                if flags.get(e["id"]):
                    e["cancel_requested"] = True
                if e["id"] in requeue and e.get("status") == "submitted" and "requeue_requested" not in e:
                    e["requeue_requested"] = True
            fv["pending"] = [e for e in fv["pending"] if e["id"] not in my_ids and (own is None or e["id"] not in own)] + [e for e in my_entries if e.get("status") != "done"]
            have = {ver.get("path") for ver in fv["versions"]}
            for ver in mv["versions"]:                                   # 自分が足したバージョンだけ追加して採用する
                if ver.get("path") not in have and (own is None or ver.get("entry_id") in own):
                    fv["versions"].append(ver)
                    fv["selected"] = len(fv["versions"]) - 1
                    fv["dirty"] = False
            P.refresh_video_status(f)
        theirs = P.all_assets(fresh)
        for aid, (_, a) in mine.items():
            fa = theirs.get(aid)
            if not fa:
                continue
            for img, fimg in zip(a.get("images", []), fa[1].get("images", [])):
                if img.get("path") != fimg.get("path"):
                    continue
                for key in ("upload_url", "upload_url_at", "local_file_id", "local_file_url", "local_file_at"):
                    if img.get(key) is not None:
                        fimg[key] = img[key]
    P.update_fresh(project["slug"], merge)


def _poll_all(project, report, cancel, own, on_version=None, on_own=None):
    """担当キュー（own）の submitted を完了まで見張る。画面からの「中止」（cancel_requested）は最新の project.json で確かめる"""
    started = time.time()
    seen = None                                                           # 前の周に読んだ project.json の印と、そのときの印（中止・順番待ちに戻す）
    while True:
        entries = [(c, e) for c in project["cuts"] for e in c["video"].get("pending", []) if e["id"] in own and e.get("status") == "submitted"]
        if not entries:
            return
        if cancel and cancel():
            report("中止しました（送信済みのキューは見張りが自動で再開します）")
            return
        stamp = P._file_stamp(P.project_path(project["slug"]))
        if seen and seen[0] == stamp and stamp is not None:               # ファイルが変わっていなければ読み直さない（見張りが多いと、毎周大きな作品を読み直してサーバーの応答が遅くなる）
            flags, requeue = seen[1], seen[2]
        else:
            try:                                                          # 画面の「中止」と、優先の 1 本のための「順番待ちに戻す」を拾う
                fresh = P.load(project["slug"])
                fp = [e for c in fresh.get("cuts", []) for e in c["video"].get("pending", [])]
                flags = {e["id"]: e.get("cancel_requested") for e in fp}
                requeue = {e["id"] for e in fp if e.get("requeue_requested")}
                seen = (stamp, flags, requeue)
            except Exception:
                flags, requeue = {}, set()
        dirty = False                                                     # この 1 周で保存すべき変化があったか（変化の無い確認では保存しない。見張りが多いと、数秒おきに大きな作品を読み直し・保存してサーバーの応答が遅くなる）
        for c, e in entries:
            if e["id"] in requeue and e.get("requeue_requested") is not False:   # 印は保存のたびに手元の写しにも写るので、「まだ試していない」＝False でないこと
                dirty = True
                if cancel_remote(e.get("request_id")):                    # まだ始まっていなかった → 同じ id のまま順番待ちに戻す
                    e.update(status=LOCAL_WAIT, progress=None, request_id=None, error=None)
                    for k in ("submitted_at", "dispatched_at", "requeue_requested"):
                        e.pop(k, None)
                    report(f"カット {c['n']}: 優先の 1 本を先に作るため、順番待ちに戻しました")
                    P.refresh_video_status(c)
                    continue
                e["requeue_requested"] = False                            # もう始まっていた：そのまま作る（印を残して何度も試さない）
            if flags.get(e["id"]):
                e["status"], e["error"] = "cancelled", ("中止しました" if cancel_remote(e.get("request_id")) else "中止しました（向こうの処理は続くことがあります）")
                e.pop("progress", None)
                report(f"カット {c['n']}: キュー {e['id']} を中止しました")
                P.refresh_video_status(c)
                dirty = True
                continue
            try:
                res = F.poll(e["endpoint"], e["request_id"])
                st = F.STATUS.get(e["request_id"]) or {}
                before = dict(e.get("progress") or {})                    # 進み具合が変わったときだけ保存する
                if e.get("progress") is not None and st:
                    e["progress"].update({"stage": "downloading" if res is not None else st.get("stage"), "position": st.get("position"),
                                          **({"pct": st["pct"]} if st.get("pct") is not None else {}),
                                          **({"raw": st["raw"]} if st.get("raw") else {}),                  # 送り先の生の状態
                                          "note": st.get("note")})
                    if st.get("stage") in ("in_progress", "downloading") and not e["progress"].get("running_at"):
                        e["progress"]["running_at"] = time.time()                                          # 待ちが終わって生成が始まった時刻（待ち時間の実績に使う）
                if res is None:
                    dirty = dirty or (e.get("progress") or {}) != before
                    continue
                _finish_entry(project, c, e, res, report, on_version)
            except F.DownloadStalled as ex:                               # 完成済みで受け取りだけ止まった：失敗にせず（作り直すと二重にお金がかかる）、次の周で続きから受け取る
                report(f"カット {c['n']}: {ex}")
                continue
            except F.GenBlocked as ex:
                e["status"], e["error"] = "blocked", str(ex)
                e.pop("progress", None)
                FL.record_failed(project, c, e, ex)                       # 生成できなかった記録
                report(f"カット {c['n']}: ブロックされました（プロンプトを直して作り直してください）{ex}")
                _notify_entry(project, c, e, False, ex)
            except F.GenFailed as ex:
                e["status"], e["error"] = "failed", str(ex)
                e.pop("progress", None)
                FL.record_failed(project, c, e, ex)                       # 生成できなかった記録
                report(f"カット {c['n']}: 失敗 {ex}")
                _notify_entry(project, c, e, False, ex)
            P.refresh_video_status(c)
            _save_video(project, own)
        freed = [e for _, e in entries if e.get("status") != "submitted" and e.get("dispatched_at")]
        if dirty or (freed and ON_SLOT_FREE):                              # 1 周の変化をまとめて 1 回だけ保存（順番待ちから送った 1 本が終わったときは、次を送る前に保存）
            _save_video(project, own)
        if freed and ON_SLOT_FREE:                                         # 順番待ちから送った 1 本が終わった（完成・失敗・ブロック・中止）→ すぐ次を送る
            try:
                ON_SLOT_FREE()
            except Exception as ex:
                report(f"次の送り出しを呼べませんでした（{ex}）")
        done = sum(1 for c in project["cuts"] for ver in c["video"]["versions"] if ver.get("entry_id") in own)
        left = sum(1 for c in project["cuts"] for e in c["video"].get("pending", []) if e["id"] in own and e.get("status") == "submitted")
        report(f"生成中 {left} 本 / 完了 {done} 本（経過 {int(time.time() - started)} 秒）", done=done, total=done + left)
        if left:
            if F.MODE == "mock":
                time.sleep(0.2)
            else:                                                          # 担当キューの中で最も「急ぐ」段階に合わせる
                waits = []
                for c, e in entries:
                    if e.get("status") != "submitted":
                        continue
                    pr = e.get("progress") or {}
                    if "通信できません" in str(pr.get("note") or ""):        # 届いていない間は 60 秒に 1 回だけ試す
                        waits.append(POLL_NET_DOWN)
                    else:
                        waits.append(POLL_WAITING if pr.get("raw") == "waiting_for_toonflow" else POLL_BY_STAGE.get(pr.get("stage"), POLL_SEC))
                time.sleep(min(waits) if waits else POLL_SEC)


def precheck_errors(project, cuts, model_key=None):
    """押した時点の生成前の検証（順番待ちに入れる前。素材の画像が無いのに順番待ちに入り、番が来てから失敗しないように）。
    generate と同じ検証で、指定のビート以外のエラーは除く"""
    if not cuts:
        return []
    import re as _re
    model = M.VIDEO_MODELS[model_key] if model_key else M.video_model(project)
    errors, _ = P.validate(project, for_generation=True, model_max_refs=model.max_refs,
                           allowed_seconds=M.allowed_seconds(model), board_only_model=model.max_refs <= 1, japanese_prompt_ok=model.japanese_prompt_ok)
    ns = set(cuts)
    return [e for e in errors if not (_re.match(r"カット (\d+): ", e) and int(_re.match(r"カット (\d+): ", e).group(1)) not in ns)]


def generate(project, cuts=None, model_key=None, force=False, yes=False, report=_noop, cancel=None, confirm=None,
             resume_ids=None, only_resume=False, on_own=None, on_version=None, batch=False, waiting_ids=None):
    """カット動画を生成する（キューに足して見張る）。返り値 0 = 正常終了、1 = 検証エラー、2 = 予算未確認。
    resume_ids：見張り直すキューの id。only_resume=True なら新しく送らず見張るだけ。on_own(ids) で担当キューをジョブに知らせる"""
    if not model_key and waiting_ids:                                  # 順番待ちから送る分は、入れたときのモデルで（作品とは別のモデルに回したビート）
        mk = {e.get("model") for c in project["cuts"] for e in c["video"].get("pending", []) if e["id"] in waiting_ids}
        if len(mk) == 1 and next(iter(mk)) in M.VIDEO_MODELS:
            model_key = next(iter(mk))
    model = M.VIDEO_MODELS[model_key] if model_key else M.video_model(project)   # model_key＝その回だけのモデル（作品の設定は書き換えない）
    errors, warnings = P.validate(project, for_generation=True, model_max_refs=model.max_refs,
                                  allowed_seconds=M.allowed_seconds(model), board_only_model=model.max_refs <= 1, japanese_prompt_ok=model.japanese_prompt_ok)
    queued = {}                                                        # Motto Studio の順番待ちから送る分：キュー id → (カット, 要素)
    if waiting_ids:
        for c, e in waiting_entries(project):
            if e["id"] in waiting_ids:
                queued[e["id"]] = (c, e)
        cuts = sorted({c["n"] for c, _ in queued.values()}) or cuts
    targets = [] if only_resume else targets_for(project, cuts, force)
    own = set()
    for c in project["cuts"]:                                              # 見張り直すキュー
        for e in c["video"].get("pending", []):
            if e.get("status") == "submitted" and e.get("request_id") and (
                    (resume_ids and e["id"] in resume_ids) or (resume_ids is None and cuts is None and not only_resume)):
                own.add(e["id"])
            if e.get("status") == "failed" and e.get("request_id") and (c in targets or (resume_ids and e["id"] in resume_ids)):
                rid = str(e["request_id"])                                 # 通信エラーで失敗扱いにしたが、向こうでジョブが生きている → 作り直さず引き継ぐ
                from . import backends as _BK
                b = _BK.for_request(rid)
                try:
                    alive = bool(b and hasattr(b, "job_alive") and b.job_alive(rid))
                except Exception:
                    alive = False
                if alive:
                    e.update({"status": "submitted", "error": None})
                    e.setdefault("progress", {"started_at": time.time(), "stage": "queued", "position": None, "expected": M.expected_gen_seconds(project, e.get("model") or model.key)})
                    own.add(e["id"])
                    report(f"カット {c['n']}: 進行中のジョブ {e['id']} を引き継ぎます（作り直しません）")
    if cuts:                                                              # 指定カットだけ作るときは、他のカットのエラーで止めない
        import re as _re
        target_ns = {c["n"] for c in targets}
        target_eps = {P.episode_no(project, c.get("episode")) for c in targets if c.get("episode")}
        errors = [e for e in errors if not (_re.match(r"カット (\d+): ", e) and int(_re.match(r"カット (\d+): ", e).group(1)) not in target_ns)]
        errors = [e for e in errors if not (_re.match(r"第 (\d+) 話", e) and int(_re.match(r"第 (\d+) 話", e).group(1)) not in target_eps)]   # ほかの話のエラー（「第 4 話 シーン 1: ビート 6 が…短い」）でも止めない（止めると、完成した話のエラーのせいで次の話が作れない）
        used = {str(x).lstrip("@").split(":")[0] for c in targets for x in (c.get("characters") or [])}   # このビートに映る人物
        errors = [e for e in errors if not (_re.match(r"人物 '([^']+)'", e) and _re.match(r"人物 '([^']+)'", e).group(1) not in used)]   # まだ出ない人物の外見の説明が無いだけで止めない（後の話の人物の説明が無いだけで、第 1 話の動画が作れなくなる）
    if errors and targets:
        for e in errors:
            report("エラー: " + e)
        if queued:                                                     # 順番待ちの要素は失敗にして理由を残す（画面の枠に出る）
            shared = [x for x in errors if not re.match(r"カット \d+: ", x)]         # ビート番号の付かないエラー（「第 1 話 シーン 1: ビート 2 が 3 秒で…」など）。どのビートも止めるので、どのビートの理由にも出す（出さないと理由が空で原因が分からない）
            for c, e in queued.values():
                own_err = [x for x in errors if x.startswith(f"カット {c['n']}: ")]   # このビートのエラー
                e.update(status="failed", error="生成前の検証エラー：" + "／".join(own_err + shared)[:300], progress=None)
                P.refresh_video_status(c)
            _save_video(project, set(queued))
        return 1
    warnings, _acked = P.split_acked(project, warnings)                  # 承知済みの警告は報告しない
    for w in warnings:
        report("警告: " + w)
    est = sum(M.estimate_video_usd(model, M.resolution_for(project, model, c), M.cut_seconds(project, model, c)) * DUB.gens(project, c) for c in targets)   # 声を重ねるビートは 2 本分
    spent = F.spent_usd(project)
    budget = float(project["settings"].get("budget_usd", 0))
    if F.MODE == "real" and targets and spent + est > budget and not yes:
        msg = f"見積 ${est:.2f} を足すと予算 ${budget:.2f} を超えます（実績 ${spent:.2f}）。"
        if confirm and confirm(msg):
            pass
        else:
            report(msg + " --yes を付けるか予算を増やしてください")
            return 2
    if on_own:
        on_own(set(own))
    report(f"対象 {len(targets)} 本（合計約 ${est:.2f}）、再開 {len(own)} 本")
    if queued:
        targets = []
    for eid, (c, e) in queued.items():                                     # 順番待ちの要素を、その id のまま送る
        try:
            entry = _submit_cut(project, c, model, report, batch=bool(e.get("batch")), entry=e)
        except Exception as ex:                                            # 送る前の予期しない例外（参照画像が無い等）：失敗にして理由を残す。送り出し中の印が残ると生成先への送信が全員 15 分止まり、それを繰り返す
            e.update(status="failed", error=f"送る前に止まりました：{str(ex)[:200]}", progress=None)
            e.pop("dispatched_at", None)
            P.refresh_video_status(c)
            report(f"カット {c['n']}: 送る前に止まりました（{ex}）")
            _notify_entry(project, c, e, False, ex)
            _save_video(project, own | {eid})
            if ON_SLOT_FREE:                                               # 空いた枠ですぐ次を送る
                ON_SLOT_FREE()
            continue
        own.add(entry["id"])
        if on_own:
            on_own(set(own))
        _save_video(project, own)
    for c in targets:
        entry = _submit_cut(project, c, model, report, batch=batch)
        own.add(entry["id"])
        if on_own:
            on_own(set(own))                                               # 保存より先に担当を知らせる（見張りの自動再開に拾われない）
        _save_video(project, own)
    if F.MODE == "dry":
        report("dry-run: 送信内容を表示しました（実際には送っていません）")
        for c in targets:
            c["video"]["pending"] = [e for e in c["video"].get("pending", []) if e["id"] not in own]
            P.refresh_video_status(c)
        _save_video(project, own)
        return 0
    _poll_all(project, report, cancel, own, on_version, on_own)
    _save_video(project, own)
    blocked = sorted({c["n"] for c in project["cuts"] for e in c["video"].get("pending", []) if e["id"] in own and e.get("status") == "blocked"})
    failed = sorted({c["n"] for c in project["cuts"] for e in c["video"].get("pending", []) if e["id"] in own and e.get("status") == "failed"})
    if blocked:
        report(f"ブロックされたカット: {blocked}（内容を直してから作り直してください）")
    if failed:
        report(f"失敗したカット: {failed}（もう一度実行すると再試行します）")
    return 0


# ---------------------------------------------------------------- ビートの一部だけを直す（部分差し替え）
# 版の実際のカット（場面検出で測った切れ目）を出し、選んだカットを「切り落とす」か「そこだけ作り直して差し込む」。どちらも新しい版として足す（旧版は消さない）

SPEECH_OVERLAP = 0.25      # これより長く声と重なるカットは「声と重なる」扱い（作り直し不可・切り落としは警告）。文字起こしの区間の端は 0.1〜0.2 秒ずれることがある


def speech_spans(src):
    """話している区間 [(始, 終)] と測り方。手元の文字起こし（whisper。1 本 1〜3 秒）の区間を使う：音の大きさ（silencedetect）では効果音・物音も「声」に数えてしまい、
    セリフの無いカットまで作り直せなくなる。文字起こしが使えないときだけ音の大きさで測る"""
    from . import review as RV
    tr = RV.transcribe(src)
    if tr is not None and not tr.get("error"):
        return [[a, b] for a, b, _ in tr.get("segments") or []], "whisper"
    return [list(x) for x in FF.speech_spans(src)], "silence"


def _ver_of(cut, k):
    """K（1 始まり）番目の版"""
    vers = cut["video"].get("versions") or []
    if not 1 <= int(k) <= len(vers):
        raise IndexError(f"版 v{k} はありません（版は {len(vers)} 個）")
    return vers[int(k) - 1]


def _overlap(a, b, spans):
    return sum(max(0.0, min(b, e) - max(a, s)) for s, e in spans)


def shots_of(project, n, k):
    """ビート n の版 vK の実際のカットの帯。初回に切れ目（shots_at）と声の区間（speech_at）を測って版に保存する。
    返り値 {ver, duration, plan_stale, shots:[{i, start, end, plan, label, on_screen, has_speech, has_lines, can_trim, can_recut, why_trim, why_recut, warn}]}"""
    cut = P.get_cut(project, n)
    ver = _ver_of(cut, k)
    src = P.PROJECTS_DIR / project["slug"] / ver["path"]
    if not src.exists():
        raise FileNotFoundError(f"版 v{k} の動画ファイルが見つかりません")
    if ver.get("shots_at") is None or ver.get("speech_by") is None:      # speech_by が無い＝音の大きさで測った古い記録（測り直す）
        cuts_at, (speech, by) = FF.scene_cuts(src), speech_spans(src)
        def save(pj):
            for vv in P.get_cut(pj, n)["video"].get("versions") or []:
                if vv.get("path") == ver["path"]:
                    vv.update(shots_at=cuts_at, speech_at=speech, speech_by=by)
        if not P.is_read_only():
            P.update_fresh(project["slug"], save)
        ver.update(shots_at=cuts_at, speech_at=speech, speech_by=by)
    dur = float(ver.get("duration") or FF.duration(src))
    edges = [0.0] + list(ver["shots_at"]) + [dur]
    segs = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)]
    plan = PR.parse_shots(cut.get("prompt_en") or "", cut.get("seconds"))
    total = max((sh["end"] for sh in plan), default=0) or dur
    scaled = [(sh["start"] * dur / total, sh["end"] * dur / total) for sh in plan]
    owner = {}                                                         # 計画のカット → いちばん重なる実際のカット
    for p, (pa, pb) in enumerate(scaled):
        best = max(range(len(segs)), key=lambda i: min(pb, segs[i][1]) - max(pa, segs[i][0]))
        owner.setdefault(best, []).append(p)
    if len(segs) == len(plan):                                         # 数が同じなら 1 対 1
        owner = {i: [i] for i in range(len(segs))}
    speech = [tuple(x) for x in ver.get("speech_at") or []]
    out = []
    for i, (a, b) in enumerate(segs):
        ps = owner.get(i, [])
        p = ps[0] if len(ps) == 1 else None
        sh = plan[p] if p is not None else None
        lines = bool(p is not None and PR.one_shot_cut(project, cut, p, 4)["dialogue"])
        talk = _overlap(a, b, speech) > SPEECH_OVERLAP
        edge = i in (0, len(segs) - 1) and len(segs) > 1
        why_trim = "" if edge else ("カットが 1 つしかありません" if len(segs) == 1 else "途中のカットは切り落とせません（前後がつながらない）")
        if len(ps) > 1:
            why_recut = "計画の複数のカットが 1 つに映っています"
        elif p is None:
            why_recut = "計画に無いカットです（切り落としてください）"
        elif talk or lines:
            why_recut = "声と重なるカットは作り直せません（元の声と口の動きがずれるため）"
        elif b - a > 15:
            why_recut = "15 秒より長いカットは作り直せません"
        else:
            why_recut = ""
        out.append({"i": i, "start": round(a, 2), "end": round(b, 2), "plan": p, "plans": ps, "label": (sh or {}).get("label", ""),
                    "on_screen": [x.lstrip("@") for x in (sh or {}).get("on_screen") or []], "has_speech": talk, "has_lines": lines,
                    "can_trim": not why_trim, "why_trim": why_trim, "can_recut": not why_recut, "why_recut": why_recut,
                    "warn": "このカットには声があります。切り落とすとセリフも消えます" if (talk and not why_trim) else ""})
    strip = P.paths(project)["clips"] / "frames" / f"{Path(ver['path']).stem}_strip.png"   # クリップ編集の範囲選びの帯（版ごとに 1 回だけ作る）
    if not strip.exists() and not P.is_read_only():
        try:
            FF.filmstrip(src, strip)
        except Exception:
            pass
    return {"ver": int(k), "duration": round(dur, 2), "plan_stale": bool(ver.get("src_sig") and ver.get("src_sig") != P.prompt_sig(cut)), "shots": out,
            "strip": str(strip.relative_to(P.PROJECTS_DIR / project["slug"])) if strip.exists() else None, "speech": speech}


def _cuts_line(spans, a, b, tol=SPEECH_OVERLAP):
    """話している区間のどれかが、範囲の端 a・b をまたいでいるか（セリフの途中で声が入れ替わってしまう）"""
    return any(s < t - tol and e > t + tol for s, e in spans for t in (a, b))


def range_check(info, i, j=None):
    """版の実際のカット i〜j（0 始まり・両端を含む）を、切り落とせるか・作り直せるか。画面・API・コマンドが同じ判定を使う。
    返り値 {i, j, start, end, shots, can_trim, why_trim, warn, can_recut, why_recut}"""
    shots = info["shots"]
    j = i if j is None else j
    if not (0 <= int(i) <= int(j) < len(shots)):
        raise IndexError(f"カット {int(i) + 1}〜{int(j) + 1} はありません（この版のカットは {len(shots)} 個）")
    sel = shots[int(i):int(j) + 1]
    a, b = sel[0]["start"], sel[-1]["end"]
    voice = any(x["has_speech"] or x["has_lines"] for x in sel)       # セリフのある範囲はセリフごと作り直す（新しい映像と新しい声）
    talk = any(x["has_speech"] for x in sel)
    head, tail = int(i) == 0, int(j) == len(shots) - 1
    if head and tail:
        why_trim = "全部は切り落とせません"
    elif head or tail:
        why_trim = ""
    else:
        why_trim = "途中のカットは切り落とせません（前後がつながらない）。先頭か最後を含めて選んでください"
    plans = [x["plan"] for x in sel]
    if any(len(x["plans"]) > 1 for x in sel):
        why_recut = "計画の複数のカットが 1 つに映っているカットがあります"
    elif any(p is None for p in plans):
        why_recut = "計画に無いカットが入っています（切り落としてください）"
    elif voice and _cuts_line(info.get("speech") or [], a, b):
        why_recut = "セリフの途中で区切られています。セリフ全体が入るように範囲を広げてください"
    elif plans != list(range(plans[0], plans[0] + len(plans))):
        why_recut = "計画のカットの順番と合いません"
    elif b - a > 15:
        why_recut = "15 秒より長い範囲は作り直せません"
    else:
        why_recut = ""
    return {"i": int(i), "j": int(j), "start": a, "end": b, "shots": sel, "voice": voice, "can_trim": not why_trim, "why_trim": why_trim,
            "warn": "声のあるカットが入っています。切り落とすとセリフも消えます" if (talk and not why_trim) else "",
            "can_recut": not why_recut, "why_recut": why_recut}


def _range_label(i, j):
    return f"カット {i + 1}" if i == j else f"カット {i + 1}〜{j + 1}"


def trim_version(project, n, k, i, j=None, force=False, report=_noop):
    """版 vK のカット i〜j（0 始まり。先頭か末尾を含む範囲）を切り落とした新しい版を足す（生成なし・すぐ終わる）。返り値は新しい版の番号"""
    info = shots_of(project, n, k)
    r = range_check(info, i, j)
    if not r["can_trim"]:
        raise ValueError(r["why_trim"])
    if r["warn"] and not force:
        raise ValueError(r["warn"] + "（それでも切り落とすなら確認してください）")
    cut = P.get_cut(project, n)
    src_ver = _ver_of(cut, k)
    a, b = (r["end"], info["duration"]) if r["i"] == 0 else (0.0, r["start"])   # 残す範囲
    src = P.PROJECTS_DIR / project["slug"] / src_ver["path"]
    out = P.paths(project)["clips"] / f"{P.cut_file_stem(cut)}_v{k}_trim_{uuid.uuid4().hex[:8]}.mp4"
    FF.trim(src, a, b, out)
    dur = FF.duration(out)
    rel = str(out.relative_to(P.PROJECTS_DIR / project["slug"]))
    from . import auth as _AUTH
    new = {k2: src_ver.get(k2) for k2 in ("model", "prompt_sent", "resolution", "src_sig", "prompt_expanded")}
    new.update(path=rel, url=None, duration=round(dur, 2), usd=0.0, request_id=None, entry_id=None, by=_AUTH.current_id(),
               fix={"kind": "trim", "from_ver": int(k), "shot": r["i"], "shot_to": r["j"], "range": [r["start"], r["end"]]})
    box = {}
    def add(pj):
        P.add_version(pj, n, "video", dict(new))
        box["k"] = len(P.get_cut(pj, n)["video"]["versions"])
    P.update_fresh(project["slug"], add)
    lab = _range_label(r["i"], r["j"])
    P.log_activity(project["slug"], "カットを切り落とした", f"{P.beat_label(project, n)} v{k} の{lab} → v{box['k']}", user=_AUTH.current())
    report(f"カット {n}: v{k} の{lab}（{r['start']:.2f}〜{r['end']:.2f} 秒）を切り落として v{box['k']}（{dur:.2f} 秒）")
    return box["k"]


TRIM_HEAD_MAX = 1.5                     # 冒頭の混入として切り落としてよい長さ（秒）


def trim_head(project, n, k):
    """版 vK の冒頭の短い混入（計画に無い画。最初のカットが TRIM_HEAD_MAX 秒以内・セリフ無し）を切り落とした新しい版を作り、番号を返す"""
    shots = shots_of(project, n, k)["shots"]
    if len(shots) < 2:
        raise ValueError("切れ目が見つからず、冒頭だけを切り落とせません")
    head = shots[0]["end"] - shots[0]["start"]
    if head > TRIM_HEAD_MAX:
        raise ValueError(f"冒頭の画が {head:.1f} 秒あり、切り落とせる長さ（{TRIM_HEAD_MAX} 秒まで）を超えています")
    return trim_version(project, n, k, 0)                              # セリフがかかっていれば trim_version が断る


def trim_head_at(project, n, k, t):
    """版 vK の頭 t 秒（素材がそのまま出たコマ。review.head_leak_end が探す）を切り落とした新しい版を作り、番号を返す（フレームワークの審査の段）。
    t が TRIM_HEAD_MAX を超える・切る所にセリフがかかるときは断る（作り直しになる）"""
    t = float(t)
    if not 0 < t <= TRIM_HEAD_MAX:
        raise ValueError(f"切り落とす長さ {t:.2f} 秒は範囲（0〜{TRIM_HEAD_MAX} 秒）の外です")
    cut = P.get_cut(project, n)
    src_ver = _ver_of(cut, k)
    src = P.PROJECTS_DIR / project["slug"] / src_ver["path"]
    speech, _by = speech_spans(src)
    if any(float(a) < t for a, _b in speech):
        raise ValueError("切り落とす所にセリフがかかっています")
    a = t + 0.02                                                          # 変わったコマの頭から（コマ数への丸めで素材のコマが残らないように）
    out = P.paths(project)["clips"] / f"{P.cut_file_stem(cut)}_v{k}_headcut_{uuid.uuid4().hex[:8]}.mp4"
    FF.trim(src, a, FF.duration(src), out)
    dur = FF.duration(out)
    from . import auth as _AUTH
    new = {k2: src_ver.get(k2) for k2 in ("model", "prompt_sent", "resolution", "src_sig", "prompt_expanded")}
    new.update(path=str(out.relative_to(P.PROJECTS_DIR / project["slug"])), url=None, duration=round(dur, 2), usd=0.0, request_id=None, entry_id=None,
               by=_AUTH.current_id(), fix={"kind": "head_asset", "from_ver": int(k), "range": [0.0, round(a, 3)]})
    box = {}
    def add(pj):
        P.add_version(pj, n, "video", dict(new))
        box["k"] = len(P.get_cut(pj, n)["video"]["versions"])
    P.update_fresh(project["slug"], add)
    P.log_activity(project["slug"], "頭の素材を切り落とした", f"{P.beat_label(project, n)} v{k} の頭 {a:.2f} 秒 → v{box['k']}", user=_AUTH.current())
    return box["k"]


TRIM_KEEP_MIN = 1.0                     # 人の審査で切って残す長さの最短（秒）


def trim_range(project, n, k, a, b):
    """版 vK の a〜b 秒だけを残した新しい版を作り、番号を返す（人の審査の「切って避ける」）。セリフの途中で切るかは人が見て決める"""
    cut = P.get_cut(project, n)
    src_ver = _ver_of(cut, k)
    src = P.PROJECTS_DIR / project["slug"] / src_ver["path"]
    dur = FF.duration(src)
    a, b = max(0.0, float(a)), min(dur, float(b))
    if b - a < TRIM_KEEP_MIN:
        raise ValueError(f"残す長さが {max(0.0, b - a):.1f} 秒です（{TRIM_KEEP_MIN:g} 秒以上残してください。版の長さは {dur:.1f} 秒）")
    if a <= 0.0 and b >= dur:
        raise ValueError("切る所がありません（入りを 0 秒より後か、出を終わりより前にしてください）")
    out = P.paths(project)["clips"] / f"{P.cut_file_stem(cut)}_v{k}_cut_{uuid.uuid4().hex[:8]}.mp4"
    FF.trim(src, a, b, out)
    from . import auth as _AUTH
    new = {k2: src_ver.get(k2) for k2 in ("model", "prompt_sent", "resolution", "src_sig", "prompt_expanded")}
    new.update(path=str(out.relative_to(P.PROJECTS_DIR / project["slug"])), url=None, duration=round(FF.duration(out), 2), usd=0.0, request_id=None, entry_id=None,
               by=_AUTH.current_id(), fix={"kind": "human_trim", "from_ver": int(k), "range": [round(a, 3), round(b, 3)]})
    box = {}
    def add(pj):
        P.add_version(pj, n, "video", dict(new))
        box["k"] = len(P.get_cut(pj, n)["video"]["versions"])
    P.update_fresh(project["slug"], add)
    P.log_activity(project["slug"], "版を切った", f"{P.beat_label(project, n)} v{k} の {a:.2f}〜{b:.2f} 秒を残して v{box['k']}", user=_AUTH.current())
    return box["k"]


def gen_offset(gen, need):
    """作り直した映像のどこから使うか。動画モデルは「引きの画にしない」と書いても冒頭に計画に無い引きの画を足すことがある（1 秒弱）。
    映像の中に切れ目があれば、差し込む長さ need 以上ある区間のうちいちばん長い区間の頭から使う。無ければ 0 秒から"""
    edges = [0.0] + FF.scene_cuts(gen) + [FF.duration(gen)]
    segs = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1) if edges[i + 1] - edges[i] >= need]
    return round(max(segs, key=lambda s: s[1] - s[0])[0], 2) if segs else 0.0


def fix_shot_cut(project, cut, fix):
    """作り直しの要素（fix）から、送る文を作るためのビートの写しを作る（そのカットだけ。アンカーと添付画像を参照に足す）"""
    guides = []
    if fix.get("anchor"):
        guides.append(("guide", PR.ANCHOR_GUIDE, {"path": fix["anchor"], "upload_url": None, "upload_url_at": None}))
    if fix.get("image"):
        guides.append(("guide", PR.ATTACH_GUIDE, {"path": fix["image"], "upload_url": None, "upload_url_at": None}))
    base = PR.one_shot_cut(project, cut, fix["plan_shot"], fix["gen_secs"], durs=fix.get("durs"))
    on = [str(r).lstrip("@") for r in base.get("characters") or []]
    extra = PR.fix_extra_en(project, on, fix.get("presets") or [], fix.get("text_ja") or "")
    return PR.one_shot_cut(project, cut, fix["plan_shot"], fix["gen_secs"], extra, guides, durs=fix.get("durs"))


def enqueue_fix(project, n, k, i, text_ja="", presets=(), image=None, j=None, report=_noop):
    """版 vK のカット i〜j（0 始まり。続いた範囲）だけを作り直す要素を順番待ちに入れる（優先の段）。できたら元の版に差し込んだ新しい版になる。
    image＝添付画像のパス（作品フォルダの中に写したもの、作品からの相対）。返り値はキュー id"""
    info = shots_of(project, n, k)
    r = range_check(info, i, j)
    if not r["can_recut"]:
        raise ValueError(r["why_recut"])
    bad = [x for x in presets if x not in PR.FIX_PRESETS]
    if bad:
        raise ValueError("知らない直しの選択肢です: " + ", ".join(bad))
    if not (presets or (text_ja or "").strip() or image):
        raise ValueError("直す内容（選択肢・文・画像のどれか）を入れてください")
    cut = P.get_cut(project, n)
    src_ver = _ver_of(cut, k)
    model = M.video_model(project)
    allowed = M.allowed_seconds(model, storyboard=False)
    need = r["end"] - r["start"]
    secs = next((x for x in allowed if x >= max(4, need)), None)          # 4 秒以上で頼み、先頭から範囲の長さだけ使う
    if secs is None:
        raise ValueError(f"このモデルでは {need:.1f} 秒の範囲を作り直せません")
    shots = info["shots"]
    keep = next((s for s in shots[r["j"] + 1:] + shots[:r["i"]][::-1] if s["plan"] is not None), None) or \
        next((s for s in shots[r["j"] + 1:] + shots[:r["i"]][::-1]), None)   # アンカー：残す側のカット（後ろ優先）の中ほどの 1 コマ。全部を作り直すときは無し
    anchor = None
    if keep is not None:
        src = P.PROJECTS_DIR / project["slug"] / src_ver["path"]
        dest = P.paths(project)["clips"] / "frames" / f"{P.cut_file_stem(cut)}_v{k}_s{r['i']}_anchor_{uuid.uuid4().hex[:6]}.png"
        FF.frame_at(src, (keep["start"] + keep["end"]) / 2, dest)
        anchor = str(dest.relative_to(P.PROJECTS_DIR / project["slug"]))
    plans = [x["plan"] for x in r["shots"]]
    fix = {"kind": "recut", "from_ver": int(k), "from_path": src_ver["path"], "shot": r["i"], "shot_to": r["j"],
           "plan_shot": plans[0] if len(plans) == 1 else plans, "durs": [round(x["end"] - x["start"], 2) for x in r["shots"]],
           "range": [r["start"], r["end"]], "gen_secs": secs, "text_ja": (text_ja or "").strip(), "presets": list(presets),
           "image": image, "anchor": anchor, "voice": r["voice"]}
    fix_shot_cut(project, cut, fix)                                       # 組み立てられるか先に確かめる（送る直前の例外を防ぐ）
    box = {}
    def add(pj):
        box["ids"] = enqueue_local(pj, [n], model, save=False, fix=fix)
    P.update_fresh(project["slug"], add)
    from . import auth as _AUTH
    lab = _range_label(r["i"], r["j"])
    P.log_activity(project["slug"], "カットの作り直しを順番待ちに入れた", f"{P.beat_label(project, n)} v{k} の{lab}（{secs} 秒で生成し {need:.2f} 秒を差し込む）", user=_AUTH.current())
    report(f"カット {n}: v{k} の{lab}の作り直しを順番待ちに入れました（キュー {box['ids'][0]}）")
    return box["ids"][0]
