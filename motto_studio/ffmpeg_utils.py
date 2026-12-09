"""ffmpeg / ffprobe の薄いラッパー（エンコードの設定は実測で決めたもの）"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc"   # 日本語テロップ用フォント
AUDIO_SYNC = "aresample=async=1:min_hard_comp=0.01:first_pts=0"   # 音声を時刻にそろえる（重なった分を落とし、空いた分を足す）。ビートを -c copy でつなぐと継ぎ目ごとに音声の端（約 30 ms）が重なり、
                                                                   # 時刻を見ずに音を順に読む処理（atempo・amix など）で声が映像から遅れた（2 分の話で最後に約 1.2 秒。1.25 倍速にするとずれた）


def available():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def run(cmd, log=None):
    """ffmpeg を実行する。失敗したら stderr の末尾を含めて例外にする"""
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write("$ " + " ".join(str(c) for c in cmd) + "\n" + proc.stderr[-4000:] + "\n")
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-8:]
        print("[ffmpeg] 失敗:\n  $ " + " ".join(str(c) for c in cmd)[:600] + "\n  " + "\n  ".join(tail), file=sys.stderr, flush=True)   # 細かい出力はサーバーの出力へ（管理者が見る）
        raise RuntimeError("動画の処理（ffmpeg）が失敗しました：" + _short_reason(tail))   # v2：画面には短い理由だけ（前は 8 行の出力とサーバーのパスがそのまま出ていた）
    return proc


def _short_reason(lines):
    """ffmpeg の出力の最後の行から、サーバーのパスを除いた短い理由"""
    last = next((x.strip() for x in reversed(lines) if x.strip()), "") or "理由は分かりません"
    last = re.sub(r"(?:/[^\s/:'\"]+){2,}/([^\s/:'\"]+)", r"\1", last)   # /a/b/c/file.mp4 → file.mp4
    return last[:160]


_has_filter = {}


def has_filter(name):
    """この ffmpeg にそのフィルターがあるか（Homebrew の ffmpeg には drawtext が無いことがある）"""
    if name not in _has_filter:
        try:
            out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=20).stdout
            _has_filter[name] = bool(re.search(rf"^\s*\S+\s+{re.escape(name)}\s", out, re.M))
        except Exception:
            _has_filter[name] = True
    return _has_filter[name]


def probe(path):
    """ffprobe の JSON（streams と format）"""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe が失敗しました: {proc.stderr.strip()[-300:]}")
    return json.loads(proc.stdout)


def duration(path):
    info = probe(path)
    return float(info.get("format", {}).get("duration") or 0.0)


def streams(path):
    """(映像ストリーム, 音声ストリーム) を返す（無ければ None）"""
    info = probe(path)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    return v, a


def has_audio(path):
    return streams(path)[1] is not None


def last_frame(src, dest):
    """動画の最後のフレームを PNG に切り出す（次のショットの「継続」参照に使う）"""
    from pathlib import Path
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-0.3", "-i", str(src), "-frames:v", "1", "-update", "1", str(dest)])
    return dest


def mock_clip_cmd(out, seconds, label, tone_hz=440, width=1080, height=1920, fps=30):
    """疑似クリップ：カラーバー＋ラベル文字＋一定音。動画生成の代わりに使う"""
    return [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency={tone_hz}:sample_rate=48000:duration={seconds}",
        *(["-vf", f"drawtext=fontfile={FONT}:text='{label}':fontsize=120:fontcolor=white:borderw=6:bordercolor=black:x=(w-text_w)/2:y=(h-text_h)/2"]
          if has_filter("drawtext") else []),                                # drawtext の無い ffmpeg では文字なしのカラーバーだけ（v2）
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out),
    ]


def escape_drawtext(s):
    """drawtext のオプション値で特別な意味を持つ文字を逃がす（textfile を使うので主にパス用）"""
    return str(s).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def drawtext_filter(textfile, start, end, pos="bottom", fontsize=64):
    """日本語テロップ 1 行分の drawtext。textfile を使うのはシェルと ffmpeg の両方の記号問題を避けるため"""
    y = "(h-text_h)/2" if pos == "center" else "h-300"
    return (
        f"drawtext=textfile={escape_drawtext(textfile)}:fontfile={escape_drawtext(FONT)}:fontsize={fontsize}:"
        f"fontcolor=white:borderw=5:bordercolor=black@0.9:box=1:boxcolor=black@0.5:boxborderw=16:"
        f"x=(w-text_w)/2:y={y}:enable='between(t,{start:.3f},{end:.3f})'"
    )


# ---------------------------------------------------------------- ビートの一部だけを直す（部分差し替え）

def scene_cuts(path, thr=0.25, min_gap=0.3):
    """カメラが切り替わる時刻（秒）の一覧。select='gt(scene,thr)' の showinfo の pts_time。先頭・末尾と近すぎるもの、続けて出たものは捨てる"""
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vf", f"select='gt(scene,{thr})',showinfo", "-an", "-f", "null", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    dur = duration(path)
    out = []
    for t in re.findall(r"pts_time:([0-9.]+)", proc.stderr):
        t = float(t)
        if min_gap <= t <= dur - min_gap and (not out or t - out[-1] >= min_gap):
            out.append(round(t, 2))
    return out


def speech_spans(path, noise="-35dB", min_silence=0.25):
    """声（音）のある区間 [(始, 終)]。silencedetect の無音区間を反転する。音声が無ければ空"""
    if not has_audio(path):
        return []
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", f"silencedetect=noise={noise}:d={min_silence}", "-vn", "-f", "null", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    dur = duration(path)
    starts = [float(x) for x in re.findall(r"silence_start: (-?[0-9.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", proc.stderr)]
    spans, t = [], 0.0
    for i, s in enumerate(starts):
        s = max(0.0, s)
        if s - t > 0.05:
            spans.append((round(t, 2), round(s, 2)))
        t = ends[i] if i < len(ends) else dur                           # 最後の無音が終わりまで続くと silence_end が出ない
    if dur - t > 0.05:
        spans.append((round(t, 2), round(dur, 2)))
    return spans


def frame_at(src, t, dest):
    """t 秒の 1 コマを PNG に切り出す（作り直しのアンカー＝残す側のカットの見た目）"""
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-update", "1", str(dest)])
    return dest


def _norm_filter(src):
    """元の動画に大きさ・コマ数・画素形式を合わせるフィルタ（差し込む映像が別の大きさでもつながるように）"""
    v, _ = streams(src)
    w, h = int(v["width"]), int(v["height"])
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},setsar=1,format=yuv420p"


FPS = 24                                                            # 差し込み・切り落としの出力のコマ数（生成される動画の多くと同じ）


def _frame(t):
    """t 秒より前にあるコマの数（t 秒の境目が何コマ目か。秒で切ると端数で 1 コマずれるのでコマ数で切る）"""
    import math
    return max(0, math.ceil(t * FPS - 1e-6))


def splice(orig, gen, a, b, out, src_off=0.0, take=None, voice=False):
    """orig の a〜b 秒を、gen の src_off 秒から take 秒（省略で b−a）で置き換えて out に書く。
    voice=False：音声は元のまま（映像だけ差し替え。口の動きとずれないセリフの無い範囲用）。take は b−a と同じにする。
    voice=True：その範囲は gen の音声も使う（セリフごと作り直し）。つなぎ目に 15 ミリ秒のフェード。take が b−a と違えば版の長さが変わる。
    先に大きさ・24fps をそろえてからコマ数で切る（秒で切ると端数で 1 コマ長くなる）。元の映像は前後 2 か所で使うので split で分岐する。-shortest は付けない"""
    norm = _norm_filter(orig)
    fa, fb, fs = _frame(a), _frame(b), _frame(src_off)
    n_new = _frame(take) if take is not None else fb - fa
    total = _frame(duration(orig))
    parts, labels = [f"[0:v]{norm},split=2[oa][ob]"], []
    if fa > 0:
        parts.append(f"[oa]trim=end_frame={fa},setpts=PTS-STARTPTS[v0]"); labels.append("[v0]")
    else:
        parts.append("[oa]nullsink")
    parts.append(f"[1:v]{norm},trim=start_frame={fs}:end_frame={fs + n_new},setpts=PTS-STARTPTS[vn]"); labels.append("[vn]")
    if fb < total:
        parts.append(f"[ob]trim=start_frame={fb},setpts=PTS-STARTPTS[v2]"); labels.append("[v2]")
    else:
        parts.append("[ob]nullsink")
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[v]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(orig), "-i", str(gen)]
    o_a = streams(orig)[1]
    if voice and o_a and has_audio(gen):                                 # 音声も 前・作り直し・後 をつなぐ（元の周波数・チャンネルにそろえる）
        rate, lay = int(o_a.get("sample_rate") or 48000), ("mono" if int(o_a.get("channels") or 2) == 1 else "stereo")
        fmt = f"aresample={rate},aformat=sample_rates={rate}:channel_layouts={lay}"
        alab = []
        parts.append(f"[0:a]{fmt},asplit=2[xa][xb]")
        if fa > 0:
            parts.append(f"[xa]atrim=0:{fa / FPS:.4f},asetpts=PTS-STARTPTS,afade=t=out:st={max(0, fa / FPS - 0.015):.4f}:d=0.015[a0]"); alab.append("[a0]")
        else:
            parts.append("[xa]anullsink")
        parts.append(f"[1:a]{fmt},atrim={fs / FPS:.4f}:{(fs + n_new) / FPS:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.015,afade=t=out:st={max(0, n_new / FPS - 0.015):.4f}:d=0.015[an]"); alab.append("[an]")
        if fb < total:
            parts.append(f"[xb]atrim=start={fb / FPS:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.015[a2]"); alab.append("[a2]")
        else:
            parts.append("[xb]anullsink")
        parts.append(f"{''.join(alab)}concat=n={len(alab)}:v=0:a=1[aout]")
        cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"] + (["-map", "0:a", "-c:a", "copy"] if o_a else [])
    run(cmd + ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-movflags", "+faststart", str(out)])
    return out


def trim(src, a, b, out):
    """src の a〜b 秒だけを残して out に書く（映像はコマ数で、音声は同じ時刻で切る。カットの切り落とし）"""
    norm = _norm_filter(src)
    fa, fb = _frame(a), _frame(b)
    fc = f"[0:v]{norm},trim=start_frame={fa}:end_frame={fb},setpts=PTS-STARTPTS[v]"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if has_audio(src):
        fc += f";[0:a]atrim={fa / FPS:.4f}:{fb / FPS:.4f},asetpts=PTS-STARTPTS[a]"
        cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-filter_complex", fc, "-map", "[v]"]
    run(cmd + ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-movflags", "+faststart", str(out)])
    return out


def filmstrip(src, dest, count=16, height=120):
    """動画のコマを等間隔に count 枚、横 1 列に並べた画像（クリップ編集の範囲選びの帯）"""
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.1, duration(src))
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", f"fps={count / dur:.5f},scale=-2:{height},tile={count}x1",
         "-frames:v", "1", "-update", "1", str(dest)])
    return dest
