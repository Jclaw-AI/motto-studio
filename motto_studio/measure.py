"""客観の物差し（項目ごとの客観的な測定を外のサービスに任せる口）。
口の動きとセリフの合い方（lipsync）・同じ人物の声が前後のビートで同じか（voice）・セリフが時間に収まっているか（speech）・表情（face。次の段）を、
別のサービス（測るサービス。GPU と PyTorch が要るので Motto Studio の外に置く。Motto Studio は標準ライブラリだけで HTTP で呼ぶ）に測らせ、
結果をビートの版（video.versions[i]["measure"]）に残す。工場の点（scoring.video_part）がここを読む。

測るサービスの約束（詳しくは docs/measure_api.md）：
  GET  {base}/health                 → {"ok": true, "metrics": ["lipsync", "voice", "speech", "face"], "version": "…"}
  POST {base}/v1/measure  （JSON。Authorization: Bearer <key>）
       {"metrics": [...], "lang": "ja", "video": {"name", "data_b64"}, "lines": [{"text", "speaker", "start", "end"}]}
     → {"version": "…", "lipsync": {"score": 0〜1, "raw": {…}}, "voice": {"speakers": [{"speaker", "embedding": [...], "sec"}]},
        "speech": {"spoken_sec", "start", "end"}, "face": {...}}
  score はどれも 0〜1（大きいほど良い）。生の値（SyncNet の conf・dist など）は raw にそのまま。
声の「前後で同じか」は Motto Studio が埋め込み（embedding）の近さで数える（サービスは 1 本ずつ測るだけで、覚えない）。
設定されていなければ何もしない（今までの点のまま）。"""
import base64
import json
import math
import time
import urllib.error
import urllib.request

from . import project as P

METRICS = ("lipsync", "voice", "speech")             # いま工場が使う物差し（face は次の段。サービスが返せば記録だけする）
TIMEOUT = 180                                         # 1 本を測る上限（秒）
PER_STEP_MAX = 12                                     # 工場の 1 歩で測る本数の上限（ほかの人を長く待たせない）
LIP_MIN = 0.5                                         # これ未満は「口とセリフが合っていない」（比べた例：正しい動画は 0.57 以上、音をずらした・入れ替えた動画は 0.44 以下）
VOICE_MIN = 0.55                                      # その人物のほかのビートの声の中心との近さ（cos）がこれ未満なら「声が違う」（同じ人物どうしの平均 0.64・別の人物 0.45）
VOICE_MARGIN = 0.02                                   # ほかの人物の声の中心のほうがこれ以上近ければ「別の人の声に聞こえる」
SPEECH_OVER = 1.25                                    # 話した長さが、セリフに割り当てた秒のこれ倍を超えたら「収まっていない」〔案〕
SPEECH_UNDER = 0.5                                    # これ倍未満（ほとんど話していない・切れている）も「収まっていない」〔案〕
SPEECH_SLACK = 1.0                                    # 短い分の差がこの秒以下なら言わない（「知ってたよ。」0.9 秒／割り当て 1.9 秒は間を取っただけ）


class MeasureError(Exception):
    pass


def _cfg():
    from . import infra as INF
    return INF.get("MEASURE_URL"), INF.get("MEASURE_KEY")


def configured():
    from . import infra as INF
    url, key = _cfg()
    if not (url and key and "measure" in INF.providers_added()):
        return False
    from . import resources as RS                                   # ②モデルの割り当てで「測らない」にしたら測らない
    return (RS._stored("measure.objective") or {}).get("provider") != "off"


def base_url():
    return (_cfg()[0] or "").rstrip("/")


def _request(method, path, body=None, timeout=30):
    url, key = _cfg()
    if not (url and key):
        raise MeasureError("測るサービスが設定されていません")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url.rstrip("/") + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "motto-measure/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise MeasureError(f"測るサービスがエラーを返しました（HTTP {e.code}）") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MeasureError(f"測るサービスに届きません：{getattr(e, 'reason', e)}") from None
    except ValueError:
        raise MeasureError("測るサービスの返事が JSON ではありません") from None


_ver = {"at": 0.0, "v": ""}


def _service_version():
    """測るサービスの版（5 分覚える）。読めなければ空（＝今ある記録をそのまま使う）"""
    if time.time() - _ver["at"] > 300:
        try:
            _ver.update(at=time.time(), v=str(_request("GET", "/health", timeout=8).get("version") or ""))
        except MeasureError:
            _ver.update(at=time.time())
    return _ver["v"]


def _fetch_status():
    """管理画面の「確かめる」・監視：/health に届くか"""
    try:
        h = _request("GET", "/health", timeout=8)
        return {"configured": True, "reachable": bool(h.get("ok")), "metrics": h.get("metrics") or [], "version": h.get("version") or "", "url": base_url()}
    except MeasureError as e:
        return {"configured": True, "reachable": False, "error": str(e)[:160], "url": base_url()}


def status():
    return _fetch_status() if configured() else {"configured": False}


# ---------------------------------------------------------------- 1 本を測る

def _lines_of(pj, cut):
    """そのビートのセリフと、割り当てた時刻（ビートの頭からの秒）。話す人は素材の id（声の比べ合わせに使う）"""
    out, t = [], 0.0
    for l in P.cut_lines(pj, cut) or []:                               # 脚本の行（ト書きも秒を持つので、時刻はト書きも足して数える）
        sec = float(l.get("sec") or 0)
        if l.get("kind") == "line" and (l.get("text") or "").strip():
            out.append({"text": l.get("speech") or l["text"], "speaker": l.get("char") or "", "start": round(t, 2), "end": round(t + sec, 2),
                        "mouth": not l.get("via")})                      # 心の声・電話・録音（via）は口を動かさない行：口の合い方は見ない（見ると、心の声に「口が合っていない」と直させ、確認が「口を閉じて」と戻して堂々巡りになる）
        t += sec
    return out


def measure_file(path, lines, metrics=METRICS, lang="ja"):
    data = base64.b64encode(path.read_bytes()).decode()
    return _request("POST", "/v1/measure", {"metrics": list(metrics), "lang": lang, "video": {"name": path.name, "data_b64": data}, "lines": lines}, timeout=TIMEOUT)


def _selected(cut):
    v = cut.get("video") or {}
    if not v.get("versions"):
        return None, None
    sel = P.selected_version(cut, "video")
    if not sel or not sel.get("path"):
        return None, None
    return v["versions"].index(sel), sel


def ensure(slug, ep_id=None, limit=PER_STEP_MAX, report=lambda m: None):
    """採用中の版で、まだ測っていないもの（測ったあとで版を作り直したものを含む）を測って版に残す。画面・コマンド・工場が同じ関数を呼ぶ。
    返り値 {"measured": n, "left": まだのビート数, "errors": [...]}。サービスが無ければ {"skipped": True}"""
    if not configured():
        return {"skipped": True, "measured": 0, "left": 0, "errors": []}
    pj = P.load(slug)
    todo = []
    for c in pj.get("cuts") or []:
        if ep_id and c.get("episode") != ep_id:
            continue
        i, sel = _selected(c)
        if sel is None or ((sel.get("measure") or {}).get("path") == sel["path"] and _service_version() in ("", sel["measure"].get("version") or "")):
            continue                                                    # 同じ版・同じ物差しなら測り直さない（物差しを直したら測り直す）
        todo.append((c["id"], c["n"], i, sel["path"], _lines_of(pj, c)))
    done, errors = 0, []
    for cid, n, i, rel, lines in todo[:limit]:
        f = P.PROJECTS_DIR / slug / rel
        if not f.exists():
            continue
        try:
            r = measure_file(f, lines, lang=(pj.get("settings") or {}).get("lang") or "ja")
        except MeasureError as e:
            errors.append(f"ビート {n}：{e}")
            if "届きません" in str(e):
                break                                                   # サービスが止まっている：残りは次の歩で
            continue
        rec = {"path": rel, "at": P.now_iso(), "version": r.get("version") or ""}
        for k in ("lipsync", "voice", "speech", "face"):
            if isinstance(r.get(k), dict):
                rec[k] = r[k]

        def put(p2, cid=cid, i=i, rec=rec):
            c2 = next((x for x in p2.get("cuts") or [] if x.get("id") == cid), None)
            vs = ((c2 or {}).get("video") or {}).get("versions") or []
            if i < len(vs) and vs[i].get("path") == rec["path"]:
                vs[i]["measure"] = rec
        P.update_fresh(slug, put)
        done += 1
        report(f"ビート {n} を測りました")
    return {"measured": done, "left": max(0, len(todo) - done), "errors": errors}


# ---------------------------------------------------------------- 版ができたときの「聞く」確認
# ビートの確認（アシスト）は画だけを見ていて、何を話したかを聞けなかった（コンテナに文字起こしが無い）。
# 版ができたら測るサービスで文字起こしまで測り（工場の点でもそのまま使う）、脚本のセリフと比べて、違う・繰り返し・抜けた版は確認を待たずに作り直す。

SPEECH_SIM_MIN = 0.5                                  # 脚本のセリフと聞こえた文の近さ（文字の並び）がこれ未満なら「違うことを言っている」（試したときは 899 本中 34 本）
SPEECH_OVER_RATIO = 1.6                               # 聞こえた文がセリフのこれ倍より長ければ「繰り返し・余計なことを言っている」
SPEECH_UNDER_RATIO = 0.45                             # これ倍より短ければ「セリフが抜けた」
SPEECH_SILENT_MAX = 6                                 # セリフの無いビートで、これより多い文字を話していたら「話さないはずが話している」


def _norm_ja(t):
    import re
    t = "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in (t or ""))   # カタカナはひらがなに（文字起こしは名前をカタカナで書くことがある）
    return re.sub(r"[\s、。，．！？!?…「」『』（）()・ー〜,.\-]", "", t)


def measure_version(slug, cut_id, ver_idx):
    """その版を測って版に残す（版ができたときに裏で呼ぶ。ensure と同じ形で残すので、工場の点で測り直さない）。測った記録か None"""
    if not configured():
        return None
    pj = P.load(slug)
    c = next((x for x in pj.get("cuts") or [] if x.get("id") == cut_id), None)
    vs = ((c or {}).get("video") or {}).get("versions") or []
    if not c or ver_idx >= len(vs) or not vs[ver_idx].get("path"):
        return None
    rel = vs[ver_idx]["path"]
    f = P.PROJECTS_DIR / slug / rel
    if not f.exists():
        return None
    r = measure_file(f, _lines_of(pj, c), lang=(pj.get("settings") or {}).get("lang") or "ja")
    rec = {"path": rel, "at": P.now_iso(), "version": r.get("version") or ""}
    for k in ("lipsync", "voice", "speech", "face"):
        if isinstance(r.get(k), dict):
            rec[k] = r[k]

    def put(p2):
        c2 = next((x for x in p2.get("cuts") or [] if x.get("id") == cut_id), None)
        vs2 = ((c2 or {}).get("video") or {}).get("versions") or []
        if ver_idx < len(vs2) and vs2[ver_idx].get("path") == rel:
            vs2[ver_idx]["measure"] = rec
    P.update_fresh(slug, put)
    return rec


def speech_check(pj, cut, ver):
    """版の文字起こし（measure.speech.text）を脚本のセリフと比べる。{"ok", "reason", "heard"}。測っていない・文字起こしが無いときは ok（止めない）"""
    import difflib
    sp = ((ver or {}).get("measure") or {}).get("speech") or {}
    heard = sp.get("text")
    if heard is None:
        return {"ok": True, "reason": "", "heard": None}
    lines = [l for l in (P.cut_lines(pj, cut) or []) if l.get("kind") == "line" and (l.get("text") or "").strip()] if pj else []
    if not lines and not pj:                                           # 試験用（作品なし）
        lines = [{"text": l["text"]} for l in _lines_of(pj, cut)]
    script = "".join(l["text"] for l in lines)                         # 書いたとおりの文（漢字まじり）：文字起こしも漢字まじりなので、長さと近さはこちらで比べる
    kana = "".join(l.get("speech") or l["text"] for l in lines)       # 読み（かな）：漢字の書き方が違うだけのときはこちらで近ければよい
    a, b = _norm_ja(script), _norm_ja(heard)
    if not a:
        if len(b) > SPEECH_SILENT_MAX:
            return {"ok": False, "reason": f"セリフの無いビートで話している（聞こえた：「{heard[:40]}」）", "heard": heard}
        return {"ok": True, "reason": "", "heard": heard}
    if len(a) < 4:                                                     # 「喝」「はっ」など短すぎるセリフは文字起こしが揺れるので見ない
        return {"ok": True, "reason": "", "heard": heard}
    k = _norm_ja(kana)
    ratio = len(b) / len(a)                                            # 抜け：書いたとおりの文（短いほう）と比べる
    over = len(b) / max(len(a), len(k))                                # 繰り返し・余計：読み（長いほう）と比べる（読みをかなで書かれても誤らない）
    if over > SPEECH_OVER_RATIO or (len(a) >= 6 and b.count(a[:6]) >= 2) or (len(k) >= 6 and b.count(k[:6]) >= 2):
        return {"ok": False, "reason": f"セリフを繰り返している・余計なことを言っている（脚本：「{script[:30]}」／聞こえた：「{heard[:50]}」）", "heard": heard}
    if ratio < SPEECH_UNDER_RATIO:
        return {"ok": False, "reason": f"セリフが途中で抜けている（脚本：「{script[:30]}」／聞こえた：「{heard[:40]}」）", "heard": heard}
    sim = max(difflib.SequenceMatcher(None, a, b).ratio(), difflib.SequenceMatcher(None, k, b).ratio())
    if sim < SPEECH_SIM_MIN:
        return {"ok": False, "reason": f"脚本と違うことを言っている（脚本：「{script[:30]}」／聞こえた：「{heard[:40]}」）", "heard": heard}
    return {"ok": True, "reason": "", "heard": heard}


# ---------------------------------------------------------------- 点への読み替え

def _cos(a, b):
    if not a or not b or len(a) != len(b):
        return None
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else None


def voice_consistency(beats):
    """話の中で、人物ごとの声の中心（そのビートを除いたほかのビートの平均）と比べる。返り値 {ビート番号: [(人物, 近さ, いちばん近いほかの人物 or None)]}
    比べた例（4 人・31 本）：ECAPA で同じ人物どうし 0.64・別の人物 0.45。自分の中心よりほかの人物の中心に近いビートは、声が入れ替わったか崩れたもの"""
    rows = []
    for c in beats:
        m = (_sel_measure(c) or {}).get("voice") or {}
        for s in m.get("speakers") or []:
            if s.get("speaker") and s.get("embedding"):
                rows.append((c["n"], s["speaker"], s["embedding"]))
    out = {}
    for i, (n, spk, e) in enumerate(rows):
        cents = {}
        for j, (_n2, spk2, e2) in enumerate(rows):
            if j != i and len(e2) == len(e):
                cents.setdefault(spk2, []).append(e2)
        if spk not in cents:                                   # その人物の声がほかのビートに無い：比べられない
            continue
        sims = {k: _cos(e, [sum(x[d] for x in v) / len(v) for d in range(len(e))]) for k, v in cents.items()}
        own = sims[spk]
        if own is None:
            continue
        other = max(((k, v) for k, v in sims.items() if k != spk and v is not None), key=lambda kv: kv[1], default=(None, None))
        closer = other[0] if other[1] is not None and other[1] > own + VOICE_MARGIN else None
        out.setdefault(n, []).append((spk, round(own, 3), closer))
    return out


def _sel_measure(cut):
    _i, sel = _selected(cut)
    m = (sel or {}).get("measure") or {}
    return m if m.get("path") == (sel or {}).get("path") else None


def beat_findings(pj, cut, voice=None):
    """1 ビートの物差しの結果を、点の減らし方と直す理由に読み替える。返り値 [{"metric", "score", "reason", "fix"}]
    fix＝作り直しで直る見込みがあるか（声の違いは作り直しより後で声をそろえるほうが確実なので False）"""
    m = _sel_measure(cut)
    if not m:
        return []
    out = []
    lip = (m.get("lipsync") or {}).get("score")
    has_line = any(x["mouth"] for x in _lines_of(pj, cut))             # 口を動かして話す行が無いビート（セリフ無し・心の声だけ）は口の合い方を見ない（測るサービスが点を返しても使わない）
    if has_line and isinstance(lip, (int, float)) and lip < LIP_MIN:
        out.append({"metric": "lipsync", "score": float(lip), "reason": f"口の動きとセリフが合っていません（合い方 {lip:.2f}）", "fix": True})
    sp = m.get("speech") or {}
    want = sum(max(0.0, float(x.get("end", 0)) - float(x.get("start", 0))) for x in _lines_of(pj, cut))
    got = sp.get("spoken_sec")
    if want > 0 and isinstance(got, (int, float)):
        ratio = got / want
        if ratio > SPEECH_OVER or (ratio < SPEECH_UNDER and want - got > SPEECH_SLACK):
            out.append({"metric": "speech", "score": round(min(ratio, 1 / ratio) if ratio else 0.0, 2),
                        "reason": f"セリフが時間に収まっていません（話した長さ {got:.1f} 秒／割り当て {want:.1f} 秒）", "fix": True})
    for spk, sim, closer in (voice or {}).get(cut["n"], []):
        if closer:
            out.append({"metric": "voice", "score": sim, "reason": f"{spk} の声が、{closer} の声に近く聞こえます（近さ {sim:.2f}）", "fix": False})
        elif sim < VOICE_MIN:
            out.append({"metric": "voice", "score": sim, "reason": f"{spk} の声が、ほかのビートと違います（近さ {sim:.2f}）", "fix": False})
    return out


def summary(pj, beats):
    """話の物差しのまとめ（工場の記録・画面用）：{"measured": 測ったビート数, "beats": 全ビート数, "lipsync": 平均, "voice_off": [...], "findings": {n: [...]}}"""
    voice = voice_consistency(beats)
    lips, found = [], {}
    measured = 0
    for c in beats:
        m = _sel_measure(c)
        if not m:
            continue
        measured += 1
        s = (m.get("lipsync") or {}).get("score")
        if isinstance(s, (int, float)) and any(x["mouth"] for x in _lines_of(pj, c)):   # 平均も口を動かして話すビートだけ
            lips.append(float(s))
        f = beat_findings(pj, c, voice)
        if f:
            found[c["n"]] = f
    return {"measured": measured, "beats": len(beats), "lipsync": round(sum(lips) / len(lips), 3) if lips else None,
            "voice_off": sorted({n for n, fs in found.items() if any(x["metric"] == "voice" for x in fs)}), "findings": found, "at": time.time()}
