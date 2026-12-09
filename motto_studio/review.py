"""生成結果の確認：動画から「0.5 秒ごとのコマ並べ（時刻入り）」「顔の拡大」「動きの量」「口の動きと声の対応」「音量・無音区間」
「文字起こしと脚本の一致率」を作り、アシスト（AI）が見て、狙いとの違いを判断してプロンプト・脚本を直せるようにする。
自動の確認の精度を人が確認するのと同じ水準に近づけるのが狙い。課金なし。
顔と口の解析は OpenCV（cv2）、文字起こしは faster_whisper があるときだけ（無ければその節を省く）"""
import difflib
import json
import math
import os
import re
import threading
import subprocess
from pathlib import Path

from . import project as P
from . import prompts as PR
from . import ffmpeg_utils as FF

SHEET_STEP = 0.5                # コマ並べの間隔（秒）。人が再生して気づく崩れを拾えるよう 0.5 秒ごと
SHEET_TILE = (4, 2)             # 1 枚のシートに 4×2＝8 コマ（それ以上は 2 枚目、3 枚目…）
THROUGH_TILE = (6, 3)           # 通し確認の 1 枚に 6×3＝18 コマ（各カットのコマを並べてから 11 枚になり、通しの確認が半分しか見なかった）
THROUGH_W = 170                 # 通し確認の 1 コマの幅
SHEET_W = 220                   # 1 コマの幅（px）。300 → 220 で読む量が約半分（カメラ目線・奥の余計な人・分身が 220 でも見分けられることを 3 版で確認）
SILENCE_DB = -35                # これ以下が 0.5 秒続いたら「無音」
MOTION_FPS = 8                  # 動きの量を測る間隔（1 秒 8 回）
MOTION_SIZE = (72, 128)         # 動きの量を測る縮小サイズ（幅×高さ）
FACE_FPS = 5                    # 顔と口を見る間隔（1 秒 5 回）
FACE_W = 540                    # 顔を探すときの幅（px）
WHISPER_GPU = ("large-v3-turbo", "cuda", "float16")   # GPU があれば高精度（8 秒の動画で約 2.7 秒）
WHISPER_CPU = ("small", "cpu", "int8")                 # 無ければ従来どおり


def _run(cmd, text=True):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=text)


# ---------------------------------------------------------------- コマ並べ

def contact_sheets(src, base, duration):
    """0.5 秒ごとのコマを時刻入りで 4×2 に並べる。8 コマごとに 1 枚（base_1.png, base_2.png …）。返り値はパスのリスト"""
    mine = lambda: [p for p in base.parent.glob(base.name + "_*.png") if re.fullmatch(re.escape(base.name) + r"_\d+\.png", p.name)]
    for old in mine():
        old.unlink()                                                      # 前回の確認の残り（枚数が変わることがある）
    cols, rows = SHEET_TILE
    vf = (f"fps={1 / SHEET_STEP:g}:round=up,scale={SHEET_W}:-2,"   # round=up：0.000 秒のコマを本当の最初のコマにする（既定では少し後のコマになり、頭 0.2 秒の参考画像の混入が見えなかった）
          f"drawtext=fontfile={FF.FONT}:text='%{{pts\\:hms}}':x=8:y=8:fontsize=18:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=6,"
          f"tile={cols}x{rows}:padding=4:margin=4:color=0x101319")
    FF.run(["ffmpeg", "-hide_banner", "-y", "-i", str(src), "-vf", vf, "-vsync", "vfr", str(base) + "_%d.png"])
    return sorted(mine(), key=lambda p: int(p.stem.rsplit("_", 1)[1]))


HEAD_W = 540                    # 最初のコマの拡大の幅（px）


def head_frame(src, path):
    """最初のコマ（0.000 秒）を大きく 1 枚にする（舞台の参考画像が上の端に帯で貼り付いた版を、
    220px のコマ並べの中では AI が窓の外の景色と読んで見逃すため）。返り値はパスか None"""
    FF.run(["ffmpeg", "-hide_banner", "-y", "-i", str(src), "-frames:v", "1", "-vf", f"scale={HEAD_W}:-2", str(path)])
    return path if Path(path).exists() else None


HEAD_LINE = ("  ← Read で見る：画面全体が 1 枚の続いた写真なら○（この画像で見るのはこの 1 コマだけ。あとのカットの切り替えはここでは見ない）。"
             "上下か左右で別の写真がつながっていれば（上か下の端の横長の帯だけでも。縁が画面の端から端まで一直線で切れている）--retry \"冒頭に別の画\"")


def through_sheets(project, ep_id):
    """1 話の採用版を通しで見るためのコマ並べ（一括生成の最後に前後のビートの食い違いを見る）。
    ビートごとに最初（0.3 秒）と最後（終わり 0.3 秒前）のコマを取り、「B3 始め／B3 終わり」の帯を付けて 4 ビート＝8 コマを 1 枚に並べる。
    返り値 {sheets:[パス], report:パス, beats:[{n, label, ver, seconds, scene, people}], text}"""
    from PIL import Image, ImageDraw, ImageFont
    slug = project["slug"]
    root = P.PROJECTS_DIR / slug
    out = root / "review"
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"ep_{ep_id}_through"
    for old in out.glob(base.name + "_*.png"):
        old.unlink()
    cuts = [c for c in project.get("cuts", []) if c.get("episode") == ep_id and not c.get("orphan")]
    beats, tiles = [], []
    tmp = out / ".through_tmp"
    tmp.mkdir(exist_ok=True)
    for i, c in enumerate(cuts, 1):
        ver = P.selected_version(c, "video")
        if not ver:
            beats.append({"n": c["n"], "label": f"B{i}", "ver": None, "seconds": c.get("seconds"), "scene": c.get("scene_title") or "", "people": c.get("characters") or []})
            continue
        src = root / ver["path"]
        dur = FF.duration(src) or float(c.get("seconds") or 4)
        k = (c["video"].get("versions") or []).index(ver) + 1
        vd = ver.get("verdict") or {}
        beats.append({"n": c["n"], "label": f"B{i}", "ver": k, "seconds": round(dur, 1), "scene": c.get("scene_title") or "", "people": c.get("characters") or [],
                      "grade": vd.get("grade"), "reason": vd.get("reason") or "",
                      "lines": " ／ ".join(f"{(d.get('char') or '').lstrip('@')}「{d.get('ja') or ''}」" for d in c.get("dialogue") or [])})
        shots = [sh for sh in PR.parse_shots(c.get("prompt_en") or "", dur) if sh["end"] > sh["start"]]
        marks = [("始め", 0.3)] + [(f"カット{k + 1}", (sh["start"] + min(sh["end"], dur)) / 2) for k, sh in enumerate(shots) if len(shots) > 1] + [("終わり", max(0.0, dur - 0.3))]   # 途中のカット（出来事の引きの画など）も並べる（最初と最後だけで、話のつながりの抜けが見えなかった）
        for tag, t in marks:
            png = tmp / f"b{i}_{tag}.png"
            FF.run(["ffmpeg", "-hide_banner", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1", "-vf", f"scale={THROUGH_W}:-2", str(png)])
            tiles.append((f"B{i} {tag}  v{k}  {c.get('scene_title') or ''}"[:40], png))
    sheets = []
    if tiles:
        try:
            font = ImageFont.truetype(FF.FONT, 15)
        except Exception:
            font = ImageFont.load_default()
        per = THROUGH_TILE[0] * THROUGH_TILE[1]
        for si in range(0, len(tiles), per):
            chunk = tiles[si:si + per]
            ims = [Image.open(pth).convert("RGB") for _, pth in chunk]
            w = max(im.width for im in ims); h = max(im.height for im in ims)
            cols = THROUGH_TILE[0]; rows = math.ceil(len(chunk) / cols)
            sheet = Image.new("RGB", (cols * (w + 4) + 4, rows * (h + 4) + 4), (16, 19, 25))
            dr = ImageDraw.Draw(sheet)
            for j, ((label, _), im) in enumerate(zip(chunk, ims)):
                x = 4 + (j % cols) * (w + 4); y = 4 + (j // cols) * (h + 4)
                sheet.paste(im, (x, y))
                dr.rectangle([x, y, x + w, y + 22], fill=(0, 0, 0))
                dr.text((x + 4, y + 3), label, fill=(255, 255, 255), font=font)
            pth = Path(f"{base}_{si // per + 1}.png")
            sheet.save(pth)
            sheets.append(pth)
    for f in tmp.glob("*.png"):
        f.unlink()
    try:
        tmp.rmdir()
    except OSError:
        pass
    lines = [f"# 通し確認：{P.ep_name(project, P.episode_no(project, ep_id))}（採用版）", "",
             "見る所：①隣り合うビートで 服・髪・時間帯（昼夜）・座る/立つ・持ち物（誰がどの物を持っているか）・左右の位置 が変わっていないか。同じシーンの中は特に。"
             "②前から順に見て、話がつながるか：セリフが指す出来事・物が、それより前の画に映っているか。大きな出来事のあとに、それを受けた人の反応があるか。誰がどこにいるかが分かるか。", "",
             "| ビート | 版 | 秒 | シーン | 映る人 | セリフ | 判定 |", "|---|---|---|---|---|---|---|"]
    for b in beats:
        lines.append(f"| {b['label']}（番号 {b['n']}） | {('v' + str(b['ver'])) if b['ver'] else '動画なし'} | {b['seconds'] or ''} | {b['scene']} | {', '.join(b['people'])} | {b.get('lines') or ''} | {b.get('grade') or ''} {b.get('reason') or ''} |")
    lines += ["", f"コマ並べ（{len(sheets)} 枚。全部 Read で見る。飛ばした範囲は確かめたことにならない）：" + "、".join(p.name for p in sheets)]
    report = out / f"{base.name}.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    return {"sheets": [str(p.relative_to(root)) for p in sheets], "report": str(report.relative_to(root)), "beats": beats, "text": "\n".join(lines)}


# ---------------------------------------------------------------- 音声

def audio_stats(src):
    """平均・最大音量（dB）と無音区間（秒）。音声トラックが無ければ None"""
    _, a = FF.streams(src)
    if a is None:
        return None
    vol = _run(["ffmpeg", "-hide_banner", "-i", str(src), "-vn", "-af", "volumedetect", "-f", "null", "-"]).stderr
    sil = _run(["ffmpeg", "-hide_banner", "-i", str(src), "-vn", "-af", f"silencedetect=noise={SILENCE_DB}dB:d=0.5", "-f", "null", "-"]).stderr
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)", vol)
    mx = re.search(r"max_volume:\s*(-?[\d.]+)", vol)
    starts = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", sil)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", sil)]
    sil_list = [(s, ends[i] if i < len(ends) else None) for i, s in enumerate(starts)]
    return {"mean_db": float(mean.group(1)) if mean else None, "max_db": float(mx.group(1)) if mx else None, "silences": sil_list}


_WHISPER = {}                                                             # 同じプロセスで何度も読み込まない


def _whisper_model():
    from faster_whisper import WhisperModel
    for name, dev, ct in (WHISPER_GPU, WHISPER_CPU):
        key = (name, dev)
        if key in _WHISPER:
            return _WHISPER[key], name
        try:
            m = WhisperModel(name, device=dev, compute_type=ct)
            _WHISPER[key] = m
            return m, name
        except Exception:                                                 # GPU が無い・モデル未取得
            continue
    raise RuntimeError("文字起こしのモデルを読み込めませんでした")


_TR_LOCKS = {}                                                            # 同じ動画を同時に聞き取らない（BGM と字幕が同じビートを同時に測る）
_TR_GUARD = threading.Lock()


def _tr_cache_file(src: Path):
    return src.parent / ".whisper" / f"{src.name}.json"                  # 聞き取りの結果（動画の隣の隠しフォルダ。動画が変われば作り直す）


def _tr_cached(src: Path, language, words):
    try:
        st = src.stat()
        d = json.loads(_tr_cache_file(src).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("mtime_ns") != st.st_mtime_ns or d.get("size") != st.st_size or d.get("language") != language or (words and "words" not in d["out"]):
        return None
    out = d["out"]
    out["segments"] = [tuple(x) for x in out["segments"]]
    if "words" in out:
        out["words"] = [tuple(x) for x in out["words"]]
    return out


def transcribe(src, language="ja", words=False):
    """faster_whisper で文字起こし（無ければ None）。返り値 {"model", "segments": [(start, end, text)]}。
    words=True なら単語ごとの時刻 "words": [(start, end, word)] も返す（字幕を話している時刻に合わせる）。
    結果は動画ごとに残して使い回す：BGM・字幕・確認が同じビートを 2〜3 回聞き取り、26 ビートの話で字幕と BGM に 4 分以上かかった。
    GPU のモデルの結果だけ残す（CPU の小さいモデルの結果を残すと、後で GPU が使えても精度の低いままになる）"""
    import importlib.util
    if importlib.util.find_spec("faster_whisper") is None:          # 文字起こしのライブラリが無ければ聞き取らない
        return None
    src = Path(src)
    with _TR_GUARD:
        lock = _TR_LOCKS.setdefault(str(src.resolve()), threading.Lock())
    with lock:
        hit = _tr_cached(src, language, words)
        if hit is not None:
            return hit
        out = _transcribe_now(src, language, words)
        if not out.get("error") and out.get("model") == WHISPER_GPU[0]:
            try:
                st = src.stat()
                f = _tr_cache_file(src)
                f.parent.mkdir(exist_ok=True)
                tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")   # 書きかけを読ませない
                tmp.write_text(json.dumps({"mtime_ns": st.st_mtime_ns, "size": st.st_size, "language": language, "out": out}, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, f)
            except OSError:
                pass
        return out


def _transcribe_now(src: Path, language, words):
    wav = src.with_suffix(".review16k.wav")
    FF.run(["ffmpeg", "-hide_banner", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    try:
        model, name = _whisper_model()
        segs, _ = model.transcribe(str(wav), language=language, vad_filter=True, beam_size=5, condition_on_previous_text=False, word_timestamps=words)
        segs = list(segs)
        out = {"model": name, "segments": [(round(float(s.start), 1), round(float(s.end), 1), (s.text or "").strip()) for s in segs if (s.text or "").strip()]}
        if words:
            out["words"] = [(float(w.start), float(w.end), w.word) for s in segs for w in (s.words or []) if (w.word or "").strip()]
        return out
    except Exception as e:                                                # モデル未取得・オフライン等
        return {"model": None, "segments": [], "error": str(e)}
    finally:
        wav.unlink(missing_ok=True)


def _norm(text):
    """比べるための正規化：空白・記号・括弧・句読点を除く"""
    return re.sub(r"[\s　、。，．,.!！?？…‥・「」『』（）()\[\]【】〜~ー—\-]+", "", text or "")


def script_match(dialogue, segments):
    """脚本の各セリフが文字起こしのどこにどれだけ似ているか。返り値 [(話者, 文, 一致率 0〜1, 近い部分)]、全体の一致率、余分な発話の割合"""
    heard = "".join(_norm(t) for _, _, t in segments)
    rows = []
    used = [False] * len(heard)
    for d in dialogue:
        line = _norm(d.get("ja") or d.get("speech") or "")
        if not line:
            continue
        best, best_i, best_j = 0.0, 0, 0
        L = len(line)
        for w in {max(1, round(L * f)) for f in (0.7, 0.85, 1.0, 1.15, 1.3)}:
            for i in range(0, max(1, len(heard) - w + 1)):
                r = difflib.SequenceMatcher(None, line, heard[i:i + w]).ratio()
                if r > best:
                    best, best_i, best_j = r, i, min(len(heard), i + w)
        for k in range(best_i, best_j):
            used[k] = best >= 0.5 or used[k]
        rows.append((d.get("char"), d.get("ja") or "", best, heard[best_i:best_j]))
    total = difflib.SequenceMatcher(None, "".join(_norm(d.get("ja") or "") for d in dialogue), heard).ratio() if heard or dialogue else 1.0
    extra = (used.count(False) / len(heard)) if heard else 0.0
    return rows, total, extra


# ---------------------------------------------------------------- 動き

def _gray_frames(src, fps, size):
    """ffmpeg で縮小した灰色のコマを取り出す（bytes のリスト）"""
    w, h = size
    r = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vf", f"fps={fps},scale={w}:{h},format=gray",
              "-f", "rawvideo", "-"], text=False)
    n = w * h
    data = r.stdout or b""
    return [data[i:i + n] for i in range(0, len(data) - n + 1, n)]


def motion_profile(src):
    """コマ間の差（0〜255 の平均）の推移。止まっている区間と、急な変化（カットの切り替えか崩れ）を返す"""
    frames = _gray_frames(src, MOTION_FPS, MOTION_SIZE)
    if len(frames) < 3:
        return None
    try:
        import numpy as np
        arr = [np.frombuffer(f, dtype=np.uint8).astype(np.int16) for f in frames]
        diffs = [float(np.abs(arr[i] - arr[i - 1]).mean()) for i in range(1, len(arr))]
    except ImportError:
        diffs = [sum(abs(a - b) for a, b in zip(frames[i], frames[i - 1])) / len(frames[i]) for i in range(1, len(frames))]
    t = [i / MOTION_FPS for i in range(1, len(frames))]
    med = sorted(diffs)[len(diffs) // 2]
    still_thr = 0.6                                                       # これ未満が続く＝ほぼ静止（実測で調整する値）
    still, run_s = [], None
    for ti, d in zip(t, diffs):
        if d < still_thr:
            run_s = ti if run_s is None else run_s
        else:
            if run_s is not None and ti - run_s >= 1.5:
                still.append((run_s, ti))
            run_s = None
    if run_s is not None and t[-1] - run_s >= 1.5:
        still.append((run_s, t[-1]))
    jumps = [(ti, d) for ti, d in zip(t, diffs) if d > max(12.0, med * 5)]   # 急な変化（カットの切り替えか、形の崩れ・入れ替わり）
    buckets = []                                                          # 0.5 秒ごとの平均（推移の表示用）
    for b in range(0, math.ceil(t[-1] / 0.5)):
        vals = [d for ti, d in zip(t, diffs) if b * 0.5 < ti <= (b + 1) * 0.5]
        if vals:
            buckets.append(round(sum(vals) / len(vals), 1))
    return {"median": round(med, 2), "mean": round(sum(diffs) / len(diffs), 2), "still": still, "jumps": [(round(a, 2), round(b, 1)) for a, b in jumps], "buckets": buckets}


# ---------------------------------------------------------------- 顔と口

YUNET = Path(__file__).parent / "data" / "face_detection_yunet_2023mar.onnx"   # OpenCV 公式の顔検出（opencv_zoo、MIT。横顔・暗い画にも強い）
WIDE_FACE = 0.08                      # 0.3 秒のコマの顔の高さ÷画面の高さがこれ未満なら「頭が引き」（全身が小さく映るほどの引きだけ。8% なら AI が許す軽い引き（膝・腰から上）はほとんど落とさず、作り直しにすべき引きの約半分を拾う。14% だと軽い引きも落とした）
CLOSE_HEAD_RE = re.compile(r"close-?up|chest up|shoulders up|from the chest|head and shoulders|\b(?:E?CU|MCU)\b", re.I)   # 略号（MCU・CU・ECU）も寄り（今の見出しは MCU と書く）
WIDE_HEAD_RE = re.compile(r"\bwide\b|full[- ]body|full shot|establishing|long shot|waist up|knees up", re.I)   # 引き・腰から上を指示した見出し（寄りの語と並んでいても判定しない）
FIRST_HEAD_RE = re.compile(r"^\[(?:Shot\s*\d+\s*·\s*)?\d+(?:\.\d+)?-\d+(?:\.\d+)?s · ([^\]]*)\]")   # [0-3s · …] と今の形 [Shot 1 · 0-3s · …]（今の形を読めず、判定が働いていなかった）
WIDE_TIMES = (0.04, 0.15, 0.3)                                      # 頭の引きを見るコマ（秒）。0.1〜0.3 秒だけの引きは 0.3 秒の 1 コマでは見逃す


def wide_start(cut, src):
    """寄り（胸から上・アップ）を指定したビートの動画が、頭から引きの画か。返り値：顔の高さの割合（引きのとき）か None（引きでない・顔が無い・判定できない）。
    顔が見つからない画（後ろ姿・暗い）は判定せず None（いつもの確認に回す）"""
    m = FIRST_HEAD_RE.match((cut.get("prompt_en") or "").lstrip())    # 最初のショットの見出しだけを見る（元々引きを指示したビートはかけない）
    head = m.group(1) if m else ""
    if not CLOSE_HEAD_RE.search(head) or WIDE_HEAD_RE.search(head) or not YUNET.exists():
        return None
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    m1 = re.search(r"^On screen:\s*(.*)$", (cut.get("prompt_en") or "").split("\n[", 1)[0], re.M)   # 最初のショットに映る人の数（@ の数。物も含むので多めに出る）
    solo = m1 is not None and m1.group(1).count("@") <= 1
    wide = []
    for sec in WIDE_TIMES:                                            # どのコマかが引きなら引き（頭の一瞬だけの引きも拾う）
        try:
            r = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(sec), "-i", str(src), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True, timeout=30, check=True)
            im = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
            h, w = im.shape[:2]
            det = cv2.FaceDetectorYN.create(str(YUNET), "", (w, h), 0.6, 0.3, 5000)
            _n, faces = det.detect(im)
        except Exception:
            continue
        if faces is None or not len(faces):
            continue
        ratio = max(float(f[3]) / h for f in faces)
        if ratio < WIDE_FACE or (solo and len(faces) >= 3 and ratio < WIDE_FACE * 2):   # 1 人の寄りの指定なのに顔が 3 つ以上で小さい＝その場の全員が映る引き（いちばん近い顔が 8.5% のような引きを見逃さないため）
            wide.append(ratio)
    return min(wide) if wide else None


SPLIT_RATIO = 0.45                                                  # これより小さいと「画面が割れた（同じ画が上下か左右に並ぶ）」。実際の動画では割れたものが 0.34、ほかは 0.51 以上だった


def split_screen(src):
    """画面が上下（か左右）に割れて同じような画が並んだ動画か。返り値：似ている度合い（小さいほど割れている。割れたとき）か None。
    コマを画面の半分だけずらして重ねたときの差を、ほかのずらし方の差と比べる（舞台の 2×2 の参照シートを真似て上下に割れた版は、
    コマを並べた画像では格子に紛れて AI の確認が見逃す）"""
    try:
        import numpy as np
        from PIL import Image
        import io
    except ImportError:
        return None
    dur = float(FF.duration(src) or 0)
    if not dur:
        return None

    def ratio(a):
        h = a.shape[0]
        d = lambda k: float(np.abs(a[:-k] - a[k:]).mean())
        near = min(d(k) for k in range(int(h * 0.42), int(h * 0.58) + 1))
        far = float(np.median([d(k) for k in range(int(h * 0.15), int(h * 0.35))]))
        return near / (far + 1e-6)
    vs, hs = [], []
    for k in range(4):
        try:
            r = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{dur * (k + 1) / 5:.2f}", "-i", str(src), "-frames:v", "1",
                                "-vf", "scale=96:-2,format=gray", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=30, check=True)
            a = np.asarray(Image.open(io.BytesIO(r.stdout)), dtype=float)
        except Exception:
            continue
        vs.append(ratio(a))
        hs.append(ratio(a.T))
    if not vs:
        return None
    m = min(float(np.median(vs)), float(np.median(hs)))
    return m if m < SPLIT_RATIO else None


def face_analysis(src, dest, segments, duration):
    """顔を探し（OpenCV の正面顔検出。横顔は取りこぼす）、画面の左・中・右ごとに口のまわりの動きを測って、声のある区間と比べる。
    顔の拡大シート（dest）も作る。cv2 が無ければ None"""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(src))
    fps_src = cap.get(cv2.CAP_PROP_FPS) or 24
    step = max(1, round(fps_src / FACE_FPS))
    idx, samples = 0, []                                                  # (t, [(pos, box, mouth_small, crop)])
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            h, w = frame.shape[:2]
            s = FACE_W / w
            small = cv2.resize(frame, (FACE_W, int(h * s)))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(36, 36))
            faces = []
            for (x, y, fw, fh) in found:
                cx = (x + fw / 2) / FACE_W
                pos = "左" if cx < 0.38 else ("右" if cx > 0.62 else "中")
                my0, my1 = y + int(fh * 0.62), y + fh                   # 口のまわり（顔の下 4 割弱）
                mx0, mx1 = x + int(fw * 0.2), x + int(fw * 0.8)
                mouth = cv2.resize(gray[my0:my1, mx0:mx1], (32, 16)).astype(np.int16)
                X0, Y0 = int(max(0, x - fw * 0.25) / s), int(max(0, y - fh * 0.25) / s)
                X1, Y1 = int(min(FACE_W, x + fw * 1.25) / s), int(min(small.shape[0], y + fh * 1.25) / s)
                faces.append((pos, (x, y, fw, fh), mouth, frame[Y0:Y1, X0:X1].copy()))
            samples.append((idx / fps_src, faces))
        idx += 1
    cap.release()
    if not samples:
        return None
    counts = [len(f) for _, f in samples]
    # 口の動き：同じ位置の顔が続けて見つかったコマ同士の差
    act = {}                                                              # pos -> [(t, 値)]
    prev = {}
    for t, faces in samples:
        cur = {}
        for pos, box, mouth, _ in faces:
            if pos in cur:                                                # 同じ位置に 2 つ＝大きい方だけ
                continue
            cur[pos] = mouth
            if pos in prev:
                act.setdefault(pos, []).append((t, float(np.abs(mouth - prev[pos]).mean())))
        prev = cur
    speech = [(s, e) for s, e, _ in (segments or [])]
    def _in_speech(t):
        return any(s - 0.1 <= t <= e + 0.1 for s, e in speech)
    mouth = {}
    for pos, vals in act.items():
        on = [v for t, v in vals if _in_speech(t)]
        off = [v for t, v in vals if not _in_speech(t)]
        mouth[pos] = {"speech": round(sum(on) / len(on), 1) if on else None, "silent": round(sum(off) / len(off), 1) if off else None,
                      "n": len(vals)}
    per_seg = []                                                          # 声のある区間ごとに、口がいちばん動いている位置
    for s, e, text in (segments or []):
        best = []
        for pos, vals in act.items():
            v = [x for t, x in vals if s - 0.1 <= t <= e + 0.1]
            if len(v) >= 2:
                best.append((sum(v) / len(v), pos))
        best.sort(reverse=True)
        per_seg.append((s, e, text, [(p, round(v, 1)) for v, p in best]))
    # 顔の拡大シート：全体から 8 コマ（声のある区間を優先）を選び、見つかった顔を並べる
    pick = [x for x in samples if x[1] and _in_speech(x[0])] or [x for x in samples if x[1]]
    if len(pick) > 8:
        pick = [pick[round(i * (len(pick) - 1) / 7)] for i in range(8)]
    tiles = []
    for t, faces in pick:
        for pos, _, _, crop in sorted(faces, key=lambda f: f[1][0])[:2]:
            if crop.size == 0:
                continue
            tile = cv2.resize(crop, (240, 240))
            cv2.rectangle(tile, (0, 0), (240, 30), (0, 0, 0), -1)
            cv2.putText(tile, f"{t:4.1f}s {'L' if pos == '左' else ('R' if pos == '右' else 'C')}", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            tiles.append(tile)
    sheet = None
    if tiles:
        tiles = tiles[:12]
        cols = 4
        rows = math.ceil(len(tiles) / cols)
        canvas = np.full((rows * 244 + 4, cols * 244 + 4, 3), 19, dtype=np.uint8)
        for i, tile in enumerate(tiles):
            r, c = divmod(i, cols)
            canvas[4 + r * 244:4 + r * 244 + 240, 4 + c * 244:4 + c * 244 + 240] = tile
        cv2.imwrite(str(dest), canvas)
        sheet = dest
    return {"max_faces": max(counts), "median_faces": sorted(counts)[len(counts) // 2], "frames": len(samples),
            "no_face_ratio": round(counts.count(0) / len(counts), 2), "mouth": mouth, "per_seg": per_seg, "sheet": sheet}


# ---------------------------------------------------------------- まとめ

def _gemini_context(project, cut, dur):
    """Gemini に渡す脚本の情報（狙い・映るはずの人と見た目・セリフと声の指示）"""
    def nm(ref):
        if not ref:
            return ""
        if ref == P.NARRATOR:
            return "ナレーション（画面外の声）"
        f = P.find_asset(project, ref.lstrip("@"))
        return f[1].get("name_ja", ref) if f else ref
    people = []
    for pid in sorted(PR.visible_people(cut)):
        f = P.find_asset(project, pid)
        a = f[1] if f else {}
        look = (a.get("appearance_ja") or "").replace("\n", " ")[:80]
        people.append(a.get("name_ja", pid) + (f"（{look}）" if look else ""))
    lines = []
    for d in cut.get("dialogue") or []:
        extra = "、".join(x for x in (("相手: " + nm(d.get("to"))) if d.get("to") else "", ("声: " + d["voice_en"]) if d.get("voice_en") else "",
                                      ("表情: " + d["face_en"]) if d.get("face_en") else "") if x)
        lines.append(f"{nm(d.get('char'))}:「{d.get('ja') or ''}」" + (f"（{extra}）" if extra else ""))
    # 誰が何をしたか・左右・禁止事項も聞く（聞かないと「A が B の肩をたたく」が入れ替わった版を見逃す）
    root = P.PROJECTS_DIR / project["slug"]
    shots = []
    for sh in PR.parse_shots((cut.get("prompt_ja") or cut.get("prompt_en") or "").strip(), dur):
        who = "、".join(nm(r) for r in sh.get("on_screen") or []) or "（宣言なし）"
        prose = PR.names_in_text(project, " ".join(sh["prose"]), "ja")
        speak = "、".join(nm(w) for w, _ in sh["dialogue"]) or "なし"
        shots.append(f"{sh['start']:g}〜{sh['end']:g} 秒｜{sh.get('label') or ''}｜映る: {who}｜話す: {speak}｜動き: {prose[:220]}")
    rules = []
    for sh in PR.parse_shots((cut.get("prompt_ja") or cut.get("prompt_en") or "").strip(), dur):   # 本文（見出し・映る・セリフの行は除く）から「〜しない」の指示を拾う
        for t in re.split(r"(?<=[。．.!！])\s*", PR.names_in_text(project, " ".join(sh["prose"]), "ja")):
            if re.search(r"触れ(ない|ず)|閉じたまま|見ない|動かさない|しない|never|do(es)? not|don't|stays? closed|no one else", t, re.I) and 4 < len(t) < 160:
                rules.append(f"{sh['start']:g}〜{sh['end']:g} 秒: {t.strip()}")
    faces = []
    for pid in sorted(PR.visible_people(cut)):
        f = P.find_asset(project, pid)
        img = P.primary_image(f[1]) if f else None
        if img and (root / img["path"]).exists():
            faces.append((f[1].get("name_ja", pid), root / img["path"]))
    return {"intent": (cut.get("prompt_ja") or cut.get("prompt_en") or "").strip(), "people": people, "lines": lines, "seconds": dur,
            "shots": shots, "rules": rules[:8], "sides": PR._strip_invisible(project, cut, (cut.get("blocking_en") or "").strip()), "faces": faces}


def neighbor_sheet(project, cut, src, dest):
    """前後のビートとのつながりを 1 枚に：前のビートの採用版の最後のコマ｜この版の最初｜この版の最後｜次のビートの採用版の最初（人の直しでいちばん多いのが「ビートをまたいだ位置・向き・場所のずれ」約 22 件、確認は 1 ビートずつで前後を見ていなかった）。
    同じ話の前後だけ。前後に採用版が無ければその枠は「なし」。返り値 {"path", "prev", "next"}（前後の呼び名と、舞台が違うか）"""
    from PIL import Image, ImageDraw, ImageFont
    cuts = [c for c in project.get("cuts", []) if c.get("episode") == cut.get("episode")]
    i = next((k for k, c in enumerate(cuts) if c["n"] == cut["n"]), None)
    if i is None:
        return None
    root = P.PROJECTS_DIR / project["slug"]
    tmp = Path(dest).with_suffix("")
    info = {}
    def grab(c, last):
        try:
            v = P.selected_version(c, "video") if c else None
        except Exception:                                             # 動画の項目が欠けているビートは「なし」として扱う
            v = None
        if not v or not (root / v["path"]).exists():
            return None
        p = Path(f"{tmp}_{c['n']}_{'last' if last else 'first'}.png")
        return FF.last_frame(root / v["path"], p) if last else FF.frame_at(root / v["path"], 0.15, p)
    prev = cuts[i - 1] if i > 0 else None
    nxt = cuts[i + 1] if i + 1 < len(cuts) else None
    items = [(f"前 {P.beat_label(project, prev['n'])} の終わり" if prev else "前：なし", grab(prev, True) if prev else None),
             ("この版の始まり", FF.frame_at(src, 0.15, Path(f"{tmp}_this_first.png"))),
             ("この版の終わり", FF.last_frame(src, Path(f"{tmp}_this_last.png"))),
             (f"次 {P.beat_label(project, nxt['n'])} の始まり" if nxt else "次：なし", grab(nxt, False) if nxt else None)]
    info["prev"] = P.beat_label(project, prev["n"]) if prev else None
    info["next"] = P.beat_label(project, nxt["n"]) if nxt else None
    info["prev_other_place"] = bool(prev and prev.get("location") != cut.get("location"))
    info["next_other_place"] = bool(nxt and nxt.get("location") != cut.get("location"))
    H = 360
    try:
        font = ImageFont.truetype(FF.FONT, 13)
    except Exception:
        font = ImageFont.load_default()
    tiles = []
    for label, path in items:
        if path and Path(path).exists():
            im = Image.open(path).convert("RGB"); im = im.resize((max(1, int(im.width * H / im.height)), H))
        else:
            im = Image.new("RGB", (int(H * 9 / 16), H), (40, 40, 40))
        canvas = Image.new("RGB", (im.width, H + 24), (255, 255, 255)); canvas.paste(im, (0, 24))
        ImageDraw.Draw(canvas).text((4, 3), label, fill=(0, 0, 0), font=font)
        tiles.append(canvas)
    W = sum(t.width for t in tiles) + 8 * (len(tiles) - 1)
    sheet = Image.new("RGB", (W, H + 24), (255, 255, 255)); x = 0
    for t in tiles:
        sheet.paste(t, (x, 0)); x += t.width + 8
    sheet.save(dest)
    info["path"] = str(dest)
    return info


def review_cut(project, n, ver_idx=None, do_transcribe=True, do_gemini=False, scope="full"):   # do_gemini は互換用（使わない）
    """ビート n の版（省略で採用中）を確認用にまとめる。返り値 {sheet, sheets, face_sheet, report, version, ...}。
    scope="lite"：③映る人・⑩崩れ・⑪セリフだけを見るための軽い報告（コマ並べ・顔の拡大・映るはずの人と参照画像・顔の数・急な変化だけ。
    文字起こし・音声・口の動き・セリフ・送った全文は作らない／載せない＝アシストが読む量を減らす）"""
    if scope == "lite":
        return _review_cut_lite(project, n, ver_idx)
    cut = P.get_cut(project, n)
    vers = cut["video"].get("versions", [])
    if not vers:
        raise ValueError(f"ビート {n} にはまだ動画がありません")
    k = cut["video"].get("selected") or 0 if ver_idx is None else int(ver_idx)
    if not 0 <= k < len(vers):
        raise IndexError("版の番号が範囲外です")
    ver = vers[k]
    slug = project["slug"]
    root = P.PROJECTS_DIR / slug
    src = root / ver["path"]
    out = root / "review"
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"cut_{n:02d}_v{k + 1}"
    dur = FF.duration(src)
    sheets = contact_sheets(src, base, dur)
    head = head_frame(src, base.with_name(base.name + "_head.png"))
    audio = audio_stats(src)
    tr = transcribe(src, language=project.get("settings", {}).get("language") or "ja", words=True) if do_transcribe else None   # 単語の時刻でカットごとの声を出す
    segs = (tr or {}).get("segments") or []
    motion = motion_profile(src)
    faces = face_analysis(src, base.with_name(base.name + "_faces.png"), segs, dur)
    try:
        nb = neighbor_sheet(project, cut, src, base.with_name(base.name + "_neighbors.png"))
    except Exception:
        nb = None                                                     # つながりの画が作れなくても確認は続ける
    gctx = _gemini_context(project, cut, dur)
    gem = None
    dl = cut.get("dialogue") or []
    people = sorted(PR.visible_people(cut))
    names = [(P.find_asset(project, pid) or (None, {}))[1].get("name_ja", pid) for pid in people]
    shots = PR.parse_shots(cut.get("prompt_en") or "", dur)
    rel = lambda p: str(Path(p).relative_to(root))

    L = [f"# 生成結果の確認：{P.beat_label(project, n)}（番号 {n}）・版 v{k + 1}", "",
         f"- 作品: {project.get('title_ja') or slug}（{slug}）",
         f"- 動画: `{ver['path']}`　長さ {dur:.1f} 秒　モデル {ver.get('model')}　解像度 {ver.get('resolution')}　星 {'★' * int(ver.get('stars') or 0) or '無し'}",
         f"- コマ並べ（{SHEET_STEP:g} 秒ごと・時刻入り・左上から右へ、{len(sheets)} 枚）: " + "、".join(f"`{rel(s)}`" for s in sheets) + "  ← 全部 Read で見る"]
    if head:
        L.append(f"- 最初のコマ（0.000 秒・拡大）: `{rel(head)}`" + HEAD_LINE)
    if faces and faces.get("sheet"):
        L.append(f"- 顔の拡大（声のある時刻を優先。左上に時刻と位置 L/C/R）: `{rel(faces['sheet'])}`  ← Read で見る（表情・同一人物か・口の形）")
    if nb and nb.get("path"):
        L.append(f"- 前後のビートとのつながり（前の終わり｜この版の始まり｜この版の終わり｜次の始まり）: `{rel(nb['path'])}`  ← Read で見る"
                 + ("（前のビートは別の舞台）" if nb.get("prev_other_place") else "") + ("（次のビートは別の舞台）" if nb.get("next_other_place") else ""))
    L += ["", "## 脚本の狙い（このビートで見せたいこと＝生成プロンプト" + ("の日本語版 prompt_ja）" if cut.get("prompt_ja") else "（英語版 prompt_en のみ。直すときは prompt-fix の --en だけ））"), "", "```", (cut.get("prompt_ja") or cut.get("prompt_en") or "").strip(), "```", ""]
    if cut.get("prompt_ja") and cut.get("prompt_en"):                 # 作り直すとき prompt-fix の OLD をここから引く（beat-get・Read をしない）
        L += ["## 生成プロンプトの英語版 prompt_en（直すときは `python -m motto_studio prompt-fix` の OLD に、上の日本語版とこの英語版からそのまま引く）", "", "```", cut["prompt_en"].strip(), "```", ""]
    L += [f"- 映るはずの人: {len(people)} 人（{'、'.join(names) or 'なし'}）　カットの数（プロンプトの時間区切り）: {len(shots) or 1}", ""]
    L += ["## カットの点検表（コマ並べで 1 行ずつ「誰が」その動きをしているか、顔と服で見分けて確かめる。入れ替わり・左右の逆・禁止事項の違反は作り直し）", ""]
    L += [f"- {re.sub(r'｜動き: .*$', '', x)}" for x in gctx.get("shots") or []] or ["- （時間区切りなし）"]   # 動きの文は上の「脚本の狙い」と同じなので載せない（読む量を減らす）
    if gctx.get("sides"):
        L.append(f"- 左右の指示: {gctx['sides']}")
    L += [f"- 禁止事項 {x}" for x in gctx.get("rules") or []]
    L += ["", "## 脚本のセリフ（この順で、この読みで話すはず）", ""]
    L += [f"- {d.get('char')}: 「{d.get('ja')}」（読み: {d.get('speech') or '無し'}）" for d in dl] or ["- （セリフ無しのビート。誰も話さないはず）"]

    L += ["", "## 音声の解析", ""]
    if audio is None:
        L.append("- 音声トラックがありません")
    else:
        L.append(f"- 平均音量 {audio['mean_db']} dB／最大 {audio['max_db']} dB（目安：声があると平均 −25 dB 前後、ほぼ無音は −50 dB 以下）")
        if audio["silences"]:
            L.append("- 0.5 秒以上の無音区間: " + "、".join(f"{s:.1f}〜{(e if e is not None else dur):.1f} 秒" for s, e in audio["silences"]))
        else:
            L.append("- 0.5 秒以上の無音区間: 無し")

    L += ["", "## 文字起こしと脚本の一致", ""]
    if tr is None:
        L.append("- （文字起こしは省略、または faster_whisper が無い）")
    elif tr.get("error"):
        L.append(f"- （文字起こしできませんでした: {tr['error']}）")
    else:
        L.append(f"- モデル: {tr['model']}（{'高精度・GPU' if tr['model'] == WHISPER_GPU[0] else '標準・CPU'}。同じ音の別の漢字に書くことがある＝一致率が少し下がっても読み間違いとは限らない。ただし読み（音）が違う語があれば、言えていない）")
        if not segs:
            L.append("- 発話を検出できませんでした（無音か、声が小さい）" + ("　← セリフがあるのに声が無い" if dl else ""))
        else:
            L += [f"- {s:.1f}〜{e:.1f} 秒: {t}" for s, e, t in segs]
            if len(shots) > 1 and tr.get("words"):                    # 文字起こしをカットごとに分ける（1 まとまりだと、セリフが次の聞き手のカットまで鳴って聞き手が話しているように見える版を見逃す）
                nm = lambda r: (P.find_asset(project, r) or (None, {}))[1].get("name_ja") or r
                L.append("- カットごとに聞こえた声（単語の時刻。話している人が映っていないカットで声が鳴ると、映る人が話しているように見える）:")
                for i, sh in enumerate(shots):
                    heard = "".join(w for a, b, w in tr["words"] if sh["start"] <= (a + b) / 2 < sh["end"]).strip()
                    speak = "、".join(nm(w) for w, _ in sh["dialogue"]) or "なし"
                    near = next((x for x in shots[:i][::-1] + shots[i + 1:] if x["dialogue"]), None)   # セリフの無いカットで聞こえた声は、いちばん近い前（無ければ後ろ）のカットのセリフの続き
                    seen = bool(near) and bool({m for w, _ in near["dialogue"] for m in P.mentions(w)} & set(sh.get("on_screen") or []))   # その話者が、このカットに映る人に入っているか
                    L.append(f"  - {sh['start']:g}〜{sh['end']:g} 秒（映る: {'、'.join(nm(r) for r in sh.get('on_screen') or []) or '宣言なし'}｜話す: {speak}）「{heard or '声なし'}」"
                             + ("　← 話している人が映っていないカットで声が鳴っている" if heard and not sh["dialogue"] and not seen else ""))   # 話している人が映っているカットへ声が少しまたぐのは、見ておかしくない（ビート 3-01 が、これで 2 回作り直しになった）
            spoken = sum(e - s for s, e, _ in segs)
            chars = sum(len(_norm(t)) for _, _, t in segs)
            if spoken > 0:
                L.append(f"- 話す速さ: 1 秒 {chars / spoken:.1f} 文字（目安 {P.SPEECH_CPS:g} 前後。遅すぎ・速すぎの確認用）")
            if dl:
                rows, total, extra = script_match(dl, segs)
                L.append(f"- 脚本との一致率（全体）: {total * 100:.0f}%　／　脚本に無い発話の割合: {extra * 100:.0f}%")
                checks = speech_check(dl, segs)[0]                            # 行ごとの聞こえた割合と、言い始め・言い終わりが聞こえたか（行の並びは script_match と同じ）
                for (who, text, r, near), (_w, _t, cov, ends) in zip(rows, checks):
                    flag = "×" if cov < SPEECH_LINE_MIN or not ends else ("○" if r >= 0.8 else "△")
                    L.append(f"  - {flag} {r * 100:.0f}% {who}「{text}」 ← 聞こえた近い部分「{near}」"
                             + ("" if ends else f"　← × 言い始めか言い終わり（頭と最後の {SPEECH_TAIL} 字）が聞こえない：切れた。作り直す")
                             + (f"　← × 聞こえない語がある（行の {cov * 100:.0f}% しか聞こえない）。作り直す" if ends and cov < SPEECH_LINE_MIN else ""))
            else:
                L.append("- セリフ無しのビートなのに声が入っている ← 要確認（環境音の誤認識のこともある）")

    L += ["", "## 動きの量（コマ間の差。0.125 秒ごと。参考値）", ""]
    if motion is None:
        L.append("- 測れませんでした")
    else:
        L.append(f"- 中央値 {motion['median']}／平均 {motion['mean']}（目安：1 未満はほぼ静止、2〜6 は普通の芝居、それ以上は大きな動きかカメラの動き）")
        L.append("- 0.5 秒ごとの推移: " + " ".join(f"{v:g}" for v in motion["buckets"]))
        L.append("- 1.5 秒以上ほぼ静止: " + ("、".join(f"{a:.1f}〜{b:.1f} 秒" for a, b in motion["still"]) or "無し"))
        exp_cuts = max(0, (len(shots) or 1) - 1)
        L.append("- 急な変化（カットの切り替えか、形の崩れ・人の入れ替わり）: " + ("、".join(f"{a:.2f} 秒（{b:g}）" for a, b in motion["jumps"]) or "無し")
                 + f"　／　プロンプト上のカットの切り替え {exp_cuts} 回" + ("　← 数が合わない：その時刻のコマを見て、崩れか確かめる" if len(motion["jumps"]) != exp_cuts else ""))

    L += ["", "## 顔と口（OpenCV の正面顔検出。横顔・小さい顔は取りこぼす。参考値）", ""]
    if faces is None:
        L.append("- 解析できませんでした（OpenCV が無い）")
    else:
        L.append(f"- 見つかった顔の数: 最大 {faces['max_faces']}・ふだん {faces['median_faces']}（映るはずの人 {len(people)} 人）"
                 + ("　← 多い：余計な人・分身の疑い。コマ並べで確かめる" if faces["median_faces"] > len(people) else ""))
        L.append(f"- 顔が 1 つも見つからないコマ: {faces['no_face_ratio'] * 100:.0f}%（後ろ姿・横顔・引きの画なら正常）")
        if faces["mouth"]:
            L.append("- 位置ごとの口の動き（声がある時／無い時の平均）: " + "、".join(
                f"{pos} {m['speech'] if m['speech'] is not None else '—'}／{m['silent'] if m['silent'] is not None else '—'}" for pos, m in sorted(faces["mouth"].items())))
            L.append("  - 話している人は「声がある時」の値が大きくなる。聞き手の口が同じくらい動いていれば口の割り当ての誤りを疑う。声の無い時に大きいなら無言のはずが口を動かしている")
        for s, e, text, ranked in faces["per_seg"]:
            L.append(f"  - {s:.1f}〜{e:.1f} 秒「{text}」: " + ("、".join(f"{p} {v:g}" for p, v in ranked) or "顔が見つからない"))
    sent = (ver.get("prompt_sent") or "").strip()
    i = sent.find("detailed_description:")                              # 人物の説明・保持の書き方は参照画像と同じ中身なので省き、自動で足された配置・向きの文から載せる
    L += ["", "## 送った全文（この版の生成に使った文。人物の説明の部分は省略）" if i > 0 else "## 送った全文（この版の生成に使った文）", "", "```", (sent[i:] if i > 0 else sent)[:3000], "```", ""]
    report = base.with_suffix(".md")
    report.write_text("\n".join(L), encoding="utf-8")
    return {"sheet": rel(sheets[0]) if sheets else None, "sheets": [rel(s) for s in sheets], "head": rel(head) if head else None,
            "face_sheet": rel(faces["sheet"]) if faces and faces.get("sheet") else None,
            "report": rel(report), "version": k + 1, "duration": round(dur, 2), "audio": audio,
            "transcript": segs, "motion": motion, "gemini": gem, "text": "\n".join(L)}


def check_video(project, n, ver_idx=None, scope=None, transcribe=True):
    """check-video の出力（報告の文と、コマ並べ・顔の拡大の画像）。コマンドの check-video と、確認の依頼に先に付ける材料（assist）の両方がこれを呼ぶ"""
    slug = project["slug"]
    scope = scope or ("lite" if project.get("settings", {}).get("review_scope") == "lite" else "full")
    r = review_cut(project, n, ver_idx=ver_idx, do_transcribe=transcribe, do_gemini=False, scope=scope)
    L = [r["text"]]
    try:                                                                  # 生成した側の確認メモがある版（うのみにせず、上の文字起こし・コマ並べで照合する）
        _c = P.get_cut(project, n)
        _vs = _c["video"].get("versions") or []
        _v = _vs[ver_idx if ver_idx is not None else (_c["video"].get("selected") or len(_vs) - 1)] if _vs else {}
        if _v.get("model_note"):
            L.append("\n## 作った側（" + str(_v.get("model") or "") + "）の確認メモ（うのみにせず、上の文字起こし・コマ並べで照合する）\n" + _v["model_note"])
    except (IndexError, KeyError, TypeError):
        pass
    body = "\n".join(L)                                                   # 報告の中身だけ（画像と一緒に依頼に付けるときは、ファイルの場所を書かない＝開き直させない）
    L.append(f"\n報告: projects/{slug}/{r['report']}")
    if r.get("head"):
        L.append(f"最初のコマの拡大: projects/{slug}/{r['head']}")
    L += [f"コマ並べ: projects/{slug}/{sp}" for sp in r["sheets"]]
    if r.get("face_sheet"):
        L.append(f"顔の拡大: projects/{slug}/{r['face_sheet']}")
    images = [P.PROJECTS_DIR / slug / p for p in ([r["head"]] if r.get("head") else []) + r["sheets"] + ([r["face_sheet"]] if r.get("face_sheet") else [])]   # 画像として見る物（最初のコマの拡大・コマ並べ全部・顔の拡大）
    return {"text": "\n".join(L), "body": body, "images": images, "scope": scope}


def _review_cut_lite(project, n, ver_idx=None, speech=True):
    """review_cut の軽い形（③映る人・⑩崩れ・⑪セリフ だけ）。⑪は既定で見る（検証：抜ける・切れる・台本に無い声 12/13 を発見、良い版の誤り 0/22、消費 +2%）。
    文字起こしは手元の whisper なので AI の消費は数行の文字だけ。speech=False は⑪なし（試験用）"""
    cut = P.get_cut(project, n)
    vers = cut["video"].get("versions", [])
    if not vers:
        raise ValueError(f"ビート {n} にはまだ動画がありません")
    k = cut["video"].get("selected") or 0 if ver_idx is None else int(ver_idx)
    if not 0 <= k < len(vers):
        raise IndexError("版の番号が範囲外です")
    ver = vers[k]
    slug = project["slug"]
    root = P.PROJECTS_DIR / slug
    src = root / ver["path"]
    out = root / "review"
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"cut_{n:02d}_v{k + 1}"
    dur = FF.duration(src)
    sheets = contact_sheets(src, base, dur)
    head = head_frame(src, base.with_name(base.name + "_head.png"))
    motion = motion_profile(src)
    faces = face_analysis(src, base.with_name(base.name + "_faces.png"), [], dur)
    gctx = _gemini_context(project, cut, dur)
    people = sorted(PR.visible_people(cut))
    rel = lambda p: str(Path(p).relative_to(root))
    L = [f"# 生成結果の確認（lite：③映る人・⑩崩れ{'・⑪セリフ' if speech else ''} だけ）：{P.beat_label(project, n)}（番号 {n}）・版 v{k + 1}", "",
         f"- 動画: `{ver['path']}`　長さ {dur:.1f} 秒",
         f"- コマ並べ（{SHEET_STEP:g} 秒ごと・時刻入り・左上から右へ、{len(sheets)} 枚）: " + "、".join(f"`{rel(s)}`" for s in sheets) + "  ← 全部 Read で見る"]
    if head:
        L.append(f"- 最初のコマ（0.000 秒・拡大）: `{rel(head)}`" + HEAD_LINE)
    if faces and faces.get("sheet"):
        L.append(f"- 顔の拡大: `{rel(faces['sheet'])}`  ← Read で見る（同じ人か・顔が崩れていないか）")
    L += ["", f"## 見ること（これ以外＝構図・位置・動き・表情・文字・{'口の形' if speech else '音声・セリフ・口'}・演出は見ない・判定に使わない）", "",
          "- ③映る人：下の「映るはずの人」以外の人がいない（奥の小さな人も数える）／同じ人が 2 人（分身）になっていない／別人に変わっていない／顔・髪・服が参照画像どおり",
          "- ⑩崩れ：顔・手・物の形が崩れる・溶ける／途中で人が入れ替わる／背景が飛ぶ・別の場所になる／0.000 秒のコマで、画面が上下・左右・格子に分かれて別の画が並ぶ（上か下の端に横長の帯だけ別の写真が貼り付くのも同じ。窓・鏡・壁の絵の中の景色と違い、帯の縁は画面の左端から右端まで一直線で切れている。作り直し）"]
    if speech:
        L.append("- ⑪セリフ：脚本のセリフが声になっている／別の言葉になっていない／セリフの無いビートでしゃべっていない（下の「⑪セリフ」の数値で判断。コマは見なくてよい）")
    L += ["", f"## 映るはずの人（{len(people)} 人）", ""]
    L += [f"- {x}" for x in gctx.get("people") or []] or ["- （人物なし）"]
    if gctx.get("faces"):
        L.append("- 参照画像（顔・服の見比べに。必要なときだけ Read）: " + "、".join(f"{nm} `{rel(pth)}`" for nm, pth in gctx["faces"]))
    loc = P.find_asset(project, str(cut.get("location") or "").lstrip("@")) if cut.get("location") else None
    ex = PR.location_extras(project, cut)
    if ex:                                                            # 舞台の「背景の人」は余計な人に数えない
        L.append("- 背景の人（舞台の設定。奥で小さくピントの外にいる分は余計な人に数えない。名前のある人物に近づく・話す・顔がはっきり映るなら×）: "
                 + (((loc or (None, {}))[1].get("extras_ja") or "").strip() or ex))
    else:
        L.append("- 背景の人：なし（この舞台は名前のある人物のほかに誰もいない設定。奥の小さな人影も余計な人）")
    L += ["", "## カットごとの映る人", ""]
    for sh in PR.parse_shots((cut.get("prompt_ja") or cut.get("prompt_en") or "").strip(), dur):
        who = "、".join((P.find_asset(project, r.lstrip("@")) or (None, {}))[1].get("name_ja", r) for r in sh.get("on_screen") or []) or "（宣言なし）"
        L.append(f"- {sh['start']:g}〜{sh['end']:g} 秒：{who}")
    L += ["", "## 目印（数値は見る場所を教えるだけ。最後は必ずコマで確かめる）", ""]
    if faces is not None:
        L.append(f"- 見つかった顔の数: 最大 {faces['max_faces']}・ふだん {faces['median_faces']}（映るはずの人 {len(people)} 人）"
                 + ("　← 多い：余計な人・分身の疑い" if faces["median_faces"] > len(people) else ""))
    if motion is not None:
        shots = PR.parse_shots(cut.get("prompt_en") or "", dur)
        exp_cuts = max(0, (len(shots) or 1) - 1)
        L.append("- 急な変化（カットの切り替えか、崩れ・入れ替わり）: " + ("、".join(f"{a:.2f} 秒" for a, _ in motion["jumps"]) or "無し")
                 + f"　／　プロンプト上の切り替え {exp_cuts} 回" + ("　← 数が合わない：その時刻のコマを見る" if len(motion["jumps"]) != exp_cuts else ""))
    if speech:
        L += _speech_section(project, cut, src)
    report = base.with_suffix(".md")
    report.write_text("\n".join(L), encoding="utf-8")
    return {"sheet": rel(sheets[0]) if sheets else None, "sheets": [rel(s) for s in sheets], "head": rel(head) if head else None,
            "face_sheet": rel(faces["sheet"]) if faces and faces.get("sheet") else None,
            "report": rel(report), "version": k + 1, "duration": round(dur, 2), "audio": None,
            "transcript": [], "motion": motion, "gemini": None, "text": "\n".join(L), "scope": "lite"}


SPEECH_LINE_MIN = 0.7                     # ⑪セリフ：1 行のうち聞こえた割合がこれ未満なら×（聞こえない・途中で切れる・抜ける）
SPEECH_TAIL = 3                           # ⑪セリフ：行の頭と終わりのこの字数（読みの字数も同じ）のうち 2 字以上が聞こえないと×＝言い始めか言い終わりが切れた（割合が 70% 以上でも語頭・語尾が欠けることがある）
SPEECH_EXTRA_MAX = 0.3                    # ⑪セリフ：聞こえた声のかたまりのうち、どの行にも当たらない部分がこれを超えたら（2 文字以上）×＝台本に無い声


def _kana(t):
    """カタカナ → ひらがな（名前は文字起こしでカタカナになりやすい。読みどうしで比べるため）"""
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in t or "")


def speech_check(dialogue, segments):
    """⑪セリフ：脚本の行と聞こえた声を、順番どおり 1 回ずつ対応づける（聞こえた声を複数の行に使い回さない）。
    漢字の脚本と、読み（ひらがな）の両方で比べ、行・かたまりごとに高いほうを採る。返り値 (rows=[(話者, 文, 聞こえた割合, 言い始めと言い終わりが聞こえたか)], extras=[(始, 終, 文, 当たった割合)])"""
    lines = [(d.get("char"), d.get("ja") or d.get("speech") or "", _norm(d.get("ja") or d.get("speech")), _norm(_kana(d.get("speech") or d.get("ja")))) for d in dialogue]
    segs = [(a, b, t, _norm(t), _norm(_kana(t))) for a, b, t in segments]
    line_cov = [0.0] * len(lines)
    tail_cov = [0.0] * len(lines)
    head_cov = [0.0] * len(lines)
    seg_cov = [0.0] * len(segs)
    for li, si in ((2, 3), (3, 4)):                                   # 漢字どうし・読みどうし
        script = "".join(x[li] for x in lines)
        heard = "".join(x[si] for x in segs)
        hit_s, hit_h = [False] * len(script), [False] * len(heard)
        for m in difflib.SequenceMatcher(None, script, heard, autojunk=False).get_matching_blocks():
            for i in range(m.size):
                hit_s[m.a + i] = hit_h[m.b + i] = True
        pos = 0
        for i, x in enumerate(lines):
            n = len(x[li])
            if n:
                line_cov[i] = max(line_cov[i], sum(hit_s[pos:pos + n]) / n)
                k = min(SPEECH_TAIL, n)
                tail_cov[i] = max(tail_cov[i], sum(hit_s[pos + n - k:pos + n]) / k)   # 語尾
                head_cov[i] = max(head_cov[i], sum(hit_s[pos:pos + k]) / k)   # 言い始め
            pos += n
        pos = 0
        for i, x in enumerate(segs):
            n = len(x[si])
            if n:
                seg_cov[i] = max(seg_cov[i], sum(hit_h[pos:pos + n]) / n)
            pos += n
    rows = [(x[0], x[1], line_cov[i], tail_cov[i] > 0.5 and head_cov[i] > 0.5) for i, x in enumerate(lines) if x[2]]
    extras = [(x[0], x[1], x[2], seg_cov[i]) for i, x in enumerate(segs) if len(x[3]) >= 2 and seg_cov[i] < 1 - SPEECH_EXTRA_MAX]
    return rows, extras


def _speech_section(project, cut, src, dialogue=None):
    """lite の「⑪セリフ」の節（文字起こし・行ごとに聞こえた割合・台本に無い声）。dialogue は試験用（省略でビートの脚本）"""
    dl = [d for d in (cut.get("dialogue") or [] if dialogue is None else dialogue) if (d.get("ja") or d.get("speech"))]
    tr = transcribe(src, language=project.get("settings", {}).get("language") or "ja")
    L = ["", "## ⑪セリフ（聞こえた声を脚本と 1 語ずつ読み比べて判断する。○の印は割合だけの目安。×か、読みの違う語があれば --retry、理由に「セリフ」と書く）", ""]
    if tr is None or tr.get("error"):
        L.append("- （文字起こしできなかったので⑪は判定しない）")
        return L
    segs = tr.get("segments") or []
    if not dl:
        heard = "".join(_norm(t) for _, _, t in segs)
        L.append(f"- 脚本：セリフ無しのビート（誰も話さないはず）　聞こえた声：{'「' + '／'.join(t for _, _, t in segs) + '」' if segs else '無し'}")
        L.append("- " + ("× セリフの無いビートでしゃべっている" if len(heard) >= 2 else "○"))
        return L
    if not segs:
        L.append("- × 声を検出できませんでした（セリフがあるのに声が無い）")
        return L
    rows, extras = speech_check(dl, segs)
    L.append("- 聞こえた声: " + "　".join(f"{s:.1f}〜{e:.1f} 秒「{t}」" for s, e, t in segs))
    for who, text, r, tail in rows:
        mark = "○" if r >= SPEECH_LINE_MIN and tail else ("× 言い始めか言い終わりが聞こえない（切れた）" if r >= SPEECH_LINE_MIN else "× 聞こえない・途中で切れる")
        L.append(f"- {mark} {r * 100:.0f}% {who}「{text}」")
    for s_, e_, t, r in extras:
        L.append(f"- × 台本に無い声 {s_:.1f}〜{e_:.1f} 秒「{t}」（どの行にも当たらない）")
    L.append(f"- 目安：行の聞こえた割合が {SPEECH_LINE_MIN * 100:.0f}% 未満、言い始めか言い終わり（頭と最後の {SPEECH_TAIL} 字）が聞こえない、または台本に無い声があれば×。文字起こしは同じ音の別の字や聞き違いをすることがあるので、"
             "脚本と同じ読みで字だけ違うなら○。読み（音）が違う語が 1 つでもあれば、言えていないので×（例：くみました→くきました、はなし→はし。"
             "割合が 86% でも言えていないことがある）")
    return L
    segs = tr.get("segments") or []
    heard = "".join(_norm(t) for _, _, t in segs)
    if not dl:
        L.append(f"- 脚本：セリフ無しのビート（誰も話さないはず）　聞こえた発話：{'「' + '／'.join(t for _, _, t in segs) + '」' if segs else '無し'}")
        L.append("- 目安：" + ("× 2 文字以上の発話がある（セリフの無いビートでしゃべっている）" if len(heard) >= 2 else "○"))
        return L
    if not segs:
        L.append("- 発話を検出できませんでした ← × セリフがあるのに声が無い")
        return L
    rows, total, extra = script_match(dl, segs)
    kana = lambda t: "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in t or "")   # カタカナ → ひらがな
    rows_r, _, extra_r = script_match([{"char": d.get("char"), "ja": kana(d.get("speech") or d.get("ja"))} for d in dl], [(a, b, kana(t)) for a, b, t in segs])
    rows = [x if x[2] >= y[2] else (x[0], x[1], y[2], y[3]) for x, y in zip(rows, rows_r)]   # 名前は文字起こしでカタカナになりやすいので、読み（ひらがな）どうしでも比べて高いほうを採る
    extra = min(extra, extra_r)
    L.append("- 聞こえた発話: " + "　".join(f"{s:.1f}〜{e:.1f} 秒「{t}」" for s, e, t in segs))
    for who, text, r, near in rows:
        L.append(f"- {'○' if r >= SPEECH_LINE_MIN else '×'} {r * 100:.0f}% {who}「{text}」 ← 近い部分「{near}」")
    L.append(f"- 脚本に無い発話の割合: {extra * 100:.0f}%" + ("　← × 別のことをしゃべっている" if extra > SPEECH_EXTRA_MAX else ""))
    L.append(f"- 目安：どれかの行が {SPEECH_LINE_MIN * 100:.0f}% 未満、または脚本に無い発話が {SPEECH_EXTRA_MAX * 100:.0f}% 超なら×。"
             "ただし近い部分が同じ読みの別の漢字（名前・言い回し）なら○とみなしてよい")
    return L


# ---------------------------------------------------------------- 審査の段階（フレームワークの段 Q）
# 弾くもの：背景の乱れ・物理的におかしい・同じ人が 2 人以上・頭に素材がそのまま出る・画面の割れ。
# 背景の乱れと物理のおかしさは動きの中で起き、0.5 秒ごとのコマ並べでは見えにくい（作り直しの理由として挙がることが少ない）ので、
# 急な変化の前後だけを細かく並べて足す。頭の素材の混入は 0 秒のコマの拡大で見る。

JUMP_STEP = 0.1                 # 急な変化の前後を並べる間隔（秒）。4×2＝8 コマで前後 0.4 秒
JUMP_MAX = 3                    # 細かく並べる急な変化の数（変化の大きい順）
JUMP_EDGE = 0.3                 # 頭からこの秒以内の急な変化は並べない（頭は 0 秒のコマの拡大で見る）。計画のカットの切り替えは並べる（「背景が飛ぶ」の実例 3 件のうち 2 件は切り替えの所で舞台が別の所に変わっていた）
LEAK_MAX = 1.0                  # 頭の素材の混入を探す範囲（秒。最初の 1 秒以内）
LEAK_STILL = 1.5                # 混入の間のコマの差の平均がこれ未満（素材は止まった絵）
LEAK_JUMP = 12.0                # 混入の終わり＝コマの差がこれ以上（素材の絵から動画の絵に変わる）


def jump_sheets(src, base, jumps, duration):
    """急な変化（motion_profile の jumps）の前後を JUMP_STEP 秒ごとに 1 枚（4×2・時刻入り）に並べる。返り値 [(時刻, パス)]"""
    for old in base.parent.glob(base.name + "_jump*.png"):
        old.unlink()                                                      # 前回の審査の残り
    cols, rows = SHEET_TILE
    half = JUMP_STEP * cols * rows / 2
    picks = [(t, d) for t, d in sorted(jumps or [], key=lambda x: -x[1]) if t > JUMP_EDGE][:JUMP_MAX]
    out = []
    for t, _ in sorted(picks):
        a = max(0.0, min(t - half, duration - 2 * half))
        p = base.with_name(f"{base.name}_jump{len(out) + 1}.png")
        vf = (f"fps={1 / JUMP_STEP:g}:round=up,scale={SHEET_W}:-2,"
              f"drawtext=fontfile={FF.FONT}:text='%{{pts\\:hms\\:{a:.3f}}}':x=8:y=8:fontsize=18:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=6,"
              f"tile={cols}x{rows}:padding=4:margin=4:color=0x101319")             # -ss で時刻が 0 に戻るので、表示は a 秒を足す
        FF.run(["ffmpeg", "-hide_banner", "-y", "-ss", f"{a:.3f}", "-t", f"{2 * half:.3f}", "-i", str(src), "-vf", vf, "-frames:v", "1", str(p)])
        if p.exists():
            out.append((round(t, 2), p))
    return out


def head_leak_end(src, fps=30):
    """頭の素材の混入の終わり（秒）。最初のコマから止まった絵が続き、LEAK_MAX 秒以内に大きく変わる所があれば、変わったコマの時刻。無ければ None。
    混入かどうかは AI が 0 秒のコマの拡大で決める（ここは切る位置を探すだけ。混入はあからさまなので AI が見て判断できる）"""
    w, h = MOTION_SIZE
    r = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-t", f"{LEAK_MAX + 0.2:.2f}", "-i", str(src),
              "-vf", f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], text=False)
    n = w * h
    data = r.stdout or b""
    frames = [data[i:i + n] for i in range(0, len(data) - n + 1, n)]
    if len(frames) < 2:
        return None
    try:
        import numpy as np
        arr = [np.frombuffer(f, dtype=np.uint8).astype(np.int16) for f in frames]
        diffs = [float(np.abs(arr[i] - arr[i - 1]).mean()) for i in range(1, len(arr))]
    except ImportError:
        diffs = [sum(abs(a - b) for a, b in zip(frames[i], frames[i - 1])) / n for i in range(1, len(frames))]
    for i, d in enumerate(diffs, 1):                                      # diffs[i-1]＝コマ i-1 → i の差
        if i / fps > LEAK_MAX:
            break
        if d >= LEAK_JUMP:
            before = diffs[:i - 1]
            if not before or sum(before) / len(before) < LEAK_STILL:     # それまでのコマが止まった絵
                return round(i / fps, 3)
            return None
    return None


def review_material(project, n, ver_idx):
    """審査の段に渡す材料 {text, images, leak_end}：0 秒のコマの拡大・0.5 秒ごとのコマ並べ・急な変化の前後の細かいコマ並べと、映るはずの人・生成プロンプト"""
    cut = P.get_cut(project, n)
    vers = cut["video"].get("versions") or []
    if not 0 <= int(ver_idx) < len(vers):
        raise IndexError("版の番号が範囲外です")
    k = int(ver_idx)
    slug = project["slug"]
    root = P.PROJECTS_DIR / slug
    src = root / vers[k]["path"]
    if not src.exists():
        raise FileNotFoundError(f"動画がありません: {vers[k]['path']}")
    out = root / "review"
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"q_cut_{n:02d}_v{k + 1}"
    dur = FF.duration(src)
    head = head_frame(src, base.with_name(base.name + "_head.png"))
    sheets = contact_sheets(src, base, dur)
    motion = motion_profile(src) or {}
    shots = PR.parse_shots(cut.get("prompt_en") or "", dur)
    jumps = jump_sheets(src, base, motion.get("jumps"), dur)
    people = sorted(PR.visible_people(cut))
    names = [f"{(P.find_asset(project, pid) or (None, {}))[1].get('name_ja', pid)}（@{pid}）" for pid in people]
    L = [f"## この版：{P.beat_label(project, n)} の v{k + 1}（長さ {dur:.1f} 秒）", "",
         f"- 映るはずの人：{len(people)} 人（{'、'.join(names) or 'なし'}）",
         "- カットの切り替え（計画）：" + ("、".join(f"{s['start']:.1f} 秒" for s in shots[1:]) or "なし（1 カット）"), "",
         "## 画像（この順に付けてある）", ""]
    imgs = []
    if head:
        imgs.append(head)
        L.append(f"{len(imgs)}. 最初のコマ（0.000 秒）の拡大")
    for i, s in enumerate(sheets, 1):
        imgs.append(s)
        L.append(f"{len(imgs)}. コマ並べ {i}／{len(sheets)}（{SHEET_STEP:g} 秒ごと・左上から右へ・時刻入り）")
    for t, p in jumps:
        imgs.append(p)
        L.append(f"{len(imgs)}. {t:.2f} 秒の急な変化の前後（{JUMP_STEP:g} 秒ごと・時刻入り）")
    L += ["", "## 生成プロンプト（このビートで映すはずのもの）", "", "```", (cut.get("prompt_en") or "").strip(), "```"]
    return {"text": "\n".join(L) + "\n", "images": [str(x) for x in imgs], "leak_end": head_leak_end(src), "duration": dur}


# ---------------------------------------------------------------- 確認の精度（人の★と比べる）

REASON_KINDS = [                                                   # 作り直し理由の分類（第 5 段：前後比較用）
    ("相手・向き", r"相手|向き|背を向け|誰に|話しかけ|カメラに話"),
    ("カメラ目線", r"カメラ目線|レンズ|正面目線"),
    ("表情", r"笑顔|笑|表情|泣|怒|顔が"),
    ("構図・動き", r"引き|寄れ|静止|動かない|ワイド|アップ|カメラ"),
    ("余計な人・分身", r"分身|もう一人|二人に|余計な人|人が増|3人|背景に.*人"),
    ("口と声", r"口|声|無音|しゃべ|セリフ|音声|読み|聞こえ"),
    ("位置・姿勢", r"座|立|位置|左右|入れ替|席"),
    ("時間帯・場所", r"夜|昼|明る|暗|場所|部屋|背景が"),
    ("崩れ・物", r"二重|合成|崩れ|溶け|化け|物体|小道具|文字|看板"),
]


def reason_stats(slugs=None, since=None):
    """版の判定（verdict）を日付で分け、作り直し理由の分類ごとの件数と OK 率を出す（改善の前後比較）。since＝この日付（"YYYY-MM-DD"）以降を「後」"""
    import collections
    out = {"before": collections.Counter(), "after": collections.Counter(), "ok": {"before": [0, 0], "after": [0, 0]}}
    for d in sorted(P.PROJECTS_DIR.iterdir()):
        if not (d / "project.json").exists() or d.name.startswith("_") or (slugs and d.name not in slugs):
            continue
        try:
            pj = P.load(d.name)
        except Exception:
            continue
        for c in pj.get("cuts", []):
            for v in c["video"].get("versions", []):
                vd = v.get("verdict") or {}
                if not vd:
                    continue
                at = (vd.get("at") or v.get("created_at") or "")[:10]
                side = "after" if since and at >= since else "before"
                ok = (vd.get("result") or vd.get("ok")) in ("ok", True)
                out["ok"][side][1] += 1
                out["ok"][side][0] += 1 if ok else 0
                if not ok:
                    r = vd.get("reason") or ""
                    hit = next((k for k, pat in REASON_KINDS if re.search(pat, r)), "その他")
                    out[side][hit] += 1
    lines = [f"# 判定の前後比較（後＝{since or '（区切りなし）'} 以降）", "", "| 分類 | 前 | 後 |", "|---|---|---|"]
    keys = [k for k, _ in REASON_KINDS] + ["その他"]
    for k in keys:
        lines.append(f"| {k} | {out['before'][k]} | {out['after'][k]} |")
    for side, ja in (("before", "前"), ("after", "後")):
        ok, n = out["ok"][side]
        lines.append(f"\n{ja}：判定 {n} 件、OK {ok}（{(100 * ok / n) if n else 0:.0f}%）、作り直し {n - ok}")
    return {"stats": out, "text": "\n".join(lines)}


def accuracy(slugs=None):
    """人の★（1＝使えない、2＝使える、3＝良い）とアシストの判定（versions[].verdict の ok／retry）を版ごとに比べる。
    自動の確認の精度を人の確認と比べるため。返り値 {compared, agree, miss, over, rows, pending}"""
    rows, pending = [], []
    for d in sorted(P.PROJECTS_DIR.iterdir()):
        if not (d / "project.json").exists() or (slugs and d.name not in slugs):
            continue
        try:
            pj = P.load(d.name)
        except Exception:
            continue
        for c in pj.get("cuts", []):
            for i, v in enumerate(c.get("video", {}).get("versions") or []):
                vd = v.get("verdict") or {}
                stars = int(v.get("stars") or 0)
                if not vd.get("result"):
                    continue
                item = {"slug": d.name, "title": pj.get("title_ja") or d.name, "n": c["n"], "beat": P.beat_label(pj, c["n"]), "ver": i + 1,
                        "stars": stars, "auto": vd["result"], "reason": vd.get("reason") or ""}
                if not stars:
                    pending.append(item)                                   # アシストは判定したが、人の★がまだ
                    continue
                item["human"] = "ok" if stars >= 2 else "retry"
                rows.append(item)
    agree = sum(1 for r in rows if r["human"] == r["auto"])
    miss = [r for r in rows if r["human"] == "retry" and r["auto"] == "ok"]      # 人はダメ、自動は OK（見逃し）
    over = [r for r in rows if r["human"] == "ok" and r["auto"] == "retry"]      # 人は使える、自動は作り直し（厳しすぎ）
    return {"compared": len(rows), "agree": agree, "miss": miss, "over": over, "rows": rows, "pending": pending}
