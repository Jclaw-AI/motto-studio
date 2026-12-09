"""映っていない人の声を重ねる（同じ場面で、口を閉じた映像用と音声用の 2 本を生成して合わせる。こうすると声がぶれない）。
映っていない人のセリフ・電話などの声・心の声・ナレーションがあるビートでは、音声付きで生成する動画モデルは、映っている人がその声に合わせて口を動かす（送る文で口を閉じると書いても直らない）。
そこで同じビートを 2 回作る：①声用＝今までどおりの文（声だけ使う）②映像用＝その行を外した文（そのカットは誰も話さない）。
②の音をもとに、①でその行が鳴っている区間だけ①の音に差し替えて 1 本にする。声はモデルが作ったそのままなので、ほかのビートの声とぶれない。
流れは video.py（同じ順番待ちの要素を 2 段で使う）"""
import copy
import difflib
import re
from pathlib import Path

from . import ffmpeg_utils as FF
from . import project as P
from . import prompts as PR

PAD = 0.15                      # 声の区間の前後のゆとり（秒）。文字起こしの区間の端は 0.1〜0.2 秒ずれることがある
FADE = 0.08                     # つなぎ目をなめらかにする長さ（秒）
MATCH_MIN = 0.5                 # 文字起こしと脚本の行がこれ以上似ていれば、その区間を声の区間にする（下回れば行のカットの秒を使う）
OVERLAP_WARN = 0.3              # 差し替える区間に映像用の声（映っている人のセリフ）がこれ以上重なれば知らせる（秒）
DIALOGUE_HEAD = re.compile(r"^\s*(?:Dialogue|セリフ)\s*[:：]")
QUOTE = re.compile(r"[「『\"]([^」』\"]+)[」』\"]")


ONE_PASS_STYLES = ("seedance",)   # 声を重ねず 1 本で仕上げる書き方の型（Seedance は映っていない人の声でも口を動かしにくい。2 本作ると費用が 2 倍になる）


def enabled(project):
    """作品ごとに切れる（settings.dub_voice。既定は使う）。作品の動画生成モデルの型が ONE_PASS_STYLES のときは使わない"""
    from . import models as M
    if getattr(M.video_model(project), "style", None) in ONE_PASS_STYLES:
        return False
    return bool((project.get("settings") or {}).get("dub_voice", True))


def gens(project, cut):
    """このビートを作る本数（声を重ねるビートは声用と映像用の 2 本。見積に使う）"""
    try:
        return 2 if dub_lines(project, cut) else 1
    except Exception:
        return 1


def _ids(refs):
    return {str(r).lstrip("@").split(":")[0] for r in refs or [] if r}


def _data_line(cut, text):
    key = PR._norm_line(text)
    return next((d for d in cut.get("dialogue") or [] if PR._norm_line(d.get("ja")) == key), None)


def _needs(project, cut, who, text, people):
    """この行は映っている人の口から出ない声か（映っている人がいるカットだけ。誰も映らなければ口は動かない）"""
    if not people:
        return False
    if PR._is_narrator(who):
        return True
    d = _data_line(cut, text)
    if d and d.get("via"):                                               # 電話・録音・心の声など（lines[].via）
        return True
    sid = (who or "").strip().lstrip("@").split(":")[0]
    a = P.find_asset(project, sid) if sid else None
    if not (a and a[0] == "characters"):                                 # 話す人が人物として分からない行は触らない
        return False
    return sid not in people


def dub_lines(project, cut):
    """重ねる行の一覧 [{shot, start, end, who, text}]。送る文の関数（render_video）と同じく、本文に無い脚本のセリフは最後のカットに付く"""
    if not enabled(project):
        return []
    shots = PR.parse_shots((cut.get("prompt_en") or "").strip(), cut.get("seconds"))
    out, present = [], set()
    def people_of(sh):
        return _ids(PR._people_of(project, sh.get("on_screen") or cut.get("characters") or []))
    for k, sh in enumerate(shots):
        people = people_of(sh)
        for who, text in sh["dialogue"]:
            present.add(PR._norm_line(text))
            spk = PR._line_speaker(cut, who, text)
            if _needs(project, cut, spk, text, people):
                out.append({"shot": k, "start": sh["start"], "end": sh["end"], "who": spk, "text": text})
    last = shots[-1]
    people = people_of(last)
    for d in cut.get("dialogue") or []:                                  # 本文の Dialogue の行に無い（話す人の無い「Dialogue: 「…」」も含む）脚本のセリフ
        ja = (d.get("ja") or "").strip()
        if ja and PR._norm_line(ja) not in present and _needs(project, cut, d.get("char", ""), ja, people):
            out.append({"shot": len(shots) - 1, "start": last["start"], "end": last["end"], "who": d.get("char", ""), "text": ja})
    return out


def voice_cut(project, cut, lines=None):
    """声用：語り手が人物で、語りのあるカットに本人が映っていないとき、そのカットに語り手を映したビートの写し（それ以外は元のビートのまま）。
    声用の動画は声だけを使い、画は捨てる。語り手が映っていないと、声の説明を文で書いても、モデルは映っている人の声で語りを読む
    （例：男性だけが映るカットで、女性の語り手の心の声が男性の声で読まれた。語り手が映るカットでは正しく女性の声になった）。
    見せる画（映像用）は silent_cut が元のビートから作るので、撮り方は変わらない"""
    na = P.narrator_asset(project)
    lines = dub_lines(project, cut) if lines is None else lines
    shots_with = {x["shot"] for x in lines if PR._is_narrator(x["who"])}
    if not na or not shots_with:
        return cut
    tag = "@" + na["id"]
    rc = copy.deepcopy(cut)
    out, k, changed = [], -1, False
    src = (rc.get("prompt_en") or "").split("\n")
    heads = any(PR.SHOT_HEAD_RE.match(ln.rstrip()) for ln in src)
    if not heads:
        k = 0                                                            # 見出しの無い本文は 1 カット
    for ln in src:
        if PR.SHOT_HEAD_RE.match(ln.rstrip()):
            k += 1
        om = PR.ON_SCREEN_RE.match(ln.rstrip())
        if om and k in shots_with and na["id"] not in _ids(P.mentions(om.group(1))):
            head = ln.rstrip()[:om.start(1)] if om.group(1) else ln.rstrip() + " "
            out.append(f"{head}{tag}{', ' + om.group(1) if om.group(1) else ''}")
            out.append(f"{tag} stands in the foreground of the frame, facing the camera, with the lips closed.")
            changed = True
            continue
        out.append(ln)
    if not changed:
        return cut
    rc["prompt_en"] = "\n".join(out)
    if na["id"] not in _ids(rc.get("characters")):
        rc["characters"] = [tag] + list(rc.get("characters") or [])
    return rc


def silent_cut(project, cut, lines=None):
    """映像用：重ねる行を外したビートの写し。本文の Dialogue の行と、脚本のセリフ（dialogue）の両方から外す
    （送る文の関数は、本文に無い脚本のセリフを最後のカットに補うため、片方だけ外すと戻ってしまう）"""
    lines = dub_lines(project, cut) if lines is None else lines
    keys = {PR._norm_line(x["text"]) for x in lines}
    rc = copy.deepcopy(cut)
    kept = []
    for ln in (rc.get("prompt_en") or "").split("\n"):
        q = QUOTE.search(ln) if DIALOGUE_HEAD.match(ln) else None
        if q and PR._norm_line(q.group(1)) in keys:
            continue
        kept.append(ln)
    rc["prompt_en"] = "\n".join(kept)
    rc["dialogue"] = [d for d in rc.get("dialogue") or [] if PR._norm_line(d.get("ja")) not in keys]
    return rc


def _match(words, text, lo, hi):
    """文字起こしの語（時刻つき）から、行 text に一番似た続きの部分を探す（lo〜hi 秒にかかる語だけ）。返り値 (始, 終, 似ている度合い)"""
    chars = [(ch, a, b) for a, b, w in words if b >= lo and a <= hi for ch in PR._norm_line(w)]
    key = PR._norm_line(text)
    if not chars or not key:
        return None
    seq = "".join(c for c, _, _ in chars)
    L = len(key)
    best = (0.0, 0, 0)
    for i in range(len(seq)):
        for n in range(max(1, int(L * 0.6)), min(len(seq) - i, int(L * 1.5) + 1) + 1):
            r = difflib.SequenceMatcher(None, key, seq[i:i + n]).ratio()
            if r > best[0]:
                best = (r, i, i + n)
    r, i, j = best
    if j <= i:
        return None
    return chars[i][1], chars[j - 1][2], r


def voice_spans(voice_path, lines, duration):
    """声用の動画で、重ねる行が鳴っている区間 [(始, 終)]（前後のゆとりを含む・重なりはまとめる）と測り方（whisper／shot）"""
    from . import review as RV
    tr = RV.transcribe(Path(voice_path), words=True)
    words = (tr.get("words") or []) if tr and not tr.get("error") else []
    spans, how = [], "whisper" if words else "shot"
    for x in lines:
        m = _match(words, x["text"], x["start"] - 1.0, x["end"] + 1.0) if words else None
        if m and m[2] >= MATCH_MIN:
            a, b = m[0], m[1]
        else:                                                            # 聞き取れない・似ていない：その行のカットの秒を使う
            a, b = x["start"], x["end"]
            if words:
                how = "mixed"
        spans.append([max(0.0, a - PAD), min(duration, b + PAD)])
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in merged if b > a], how


def picture_overlap(picture_path, spans):
    """映像用の動画で、差し替える区間に重なる声（映っている人のセリフ）の秒数"""
    from . import video as V
    got, _ = V.speech_spans(Path(picture_path))
    return round(sum(max(0.0, min(b, e) - max(a, s)) for a, b in spans for s, e in got), 2)


def merge(picture_path, voice_path, spans, out):
    """映像用の映像と音をもとに、spans の区間だけ声用の音に差し替えて out に書く（区間の端は FADE 秒でなめらかに）"""
    if not FF.has_audio(voice_path):
        raise RuntimeError("声用の動画に音声がありません")
    gates = [f"clip((t-{a - FADE:.3f})/{FADE},0,1)*clip(({b + FADE:.3f}-t)/{FADE},0,1)" for a, b in spans] or ["0"]
    g = f"min(1,{'+'.join(gates)})"
    base = "[0:a]aresample=48000,aformat=channel_layouts=stereo," if FF.has_audio(picture_path) else "anullsrc=r=48000:cl=stereo,"
    fc = (f"{base}volume='1-{g}':eval=frame[base];"
          f"[1:a]aresample=48000,aformat=channel_layouts=stereo,apad,volume='{g}':eval=frame[vo];"
          f"[base][vo]amix=inputs=2:duration=first:normalize=0[a]")
    dur = FF.duration(picture_path)
    FF.run(["ffmpeg", "-hide_banner", "-y", "-i", str(picture_path), "-i", str(voice_path), "-filter_complex", fc,
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{dur:.3f}", str(out)])
    return out
