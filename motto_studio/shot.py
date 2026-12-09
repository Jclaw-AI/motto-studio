"""Motto Studio Shot の「回」と字幕（直しても前の回は残す。各回に字幕を自動で付ける）。
回＝1 本につないだ動画（exports/ の結合ファイル）1 つ。直すたびに新しい回が上に積まれ、前の回も見られる。
字幕＝各回の動画に、ビートごとの採用中クリップの文字起こし（whisper。無ければ音の区間）の時刻で、脚本のセリフ（ja）を付ける。
VTT（画面の再生で重ねる）と SRT（焼き込み用）を作り、「字幕つきで書き出す」で libass の subtitles フィルタで焼き込む。
作品の記録：project["short_rounds"] = [{n, ep, file, at, note, files[], vtt, srt, sub_file, sub_error}]。
n は作品全体の通し番号（ファイル名に使う）、ep はどの話の回か（無い古い回は 1 話目）。画面の「第 k 回」は話ごとに 1 から数える"""
import hashlib
import json
import math
import os
import re
import urllib.parse
import subprocess
import threading
import time
from pathlib import Path

from . import project as P
from . import ffmpeg_utils as FF
from . import transitions as TR

FONT_DIR = "/usr/share/fonts/opentype/noto"
FONT_NAME = "Noto Serif CJK JP"      # 人物の紹介の書体＝セリフ体（明朝）
SUB_FONT = "Noto Sans CJK JP"        # セリフの字幕と時間の文字の書体＝ゴシック（太字で焼く）。人物の紹介は明朝のまま
MAXC = 7                              # 字幕 1 行の文字数の既定（作品ごとに sub_style で変えられる。画面の再生・焼き込み共通。字を幅の 14% にしたときに入る数。今の既定の 11% なら 9 文字まで入るが、変えると全部の回が聞き取りから作り直しになるので 7 のまま）
BURN_SINCE = 1795718991               # 焼き込みの見た目（字の大きさ・字間・影・位置）を変えたら今の時刻にする。これより前に焼いた字幕つきの動画は、保存のときに焼き直す
NAME_SNAP = 1.0                         # 人物の紹介の頭を、この秒以内の実際のカットの切り替わりにそろえる
NAME_LEAD, NAME_SEC = 0.2, 2.8           # 人物の紹介（名前とひと言）：紹介の地の文の頭から 0.2 秒後に 2.8 秒（紹介のカットは 3 秒以上＝P.INTRO_MIN）
NAME_TOP, NAME_EDGE, NAME_COL = 0.08, 0.06, 0.45   # 人物の紹介は左上に縦書き（中央の少し下に横書きにすると、セリフの字幕のすぐ上に重なって見えた）：上端は高さの 8%、左端は幅の 6% 内側、1 列は高さの 45% まで（長い文は字を小さくして収める）
NAME_FS, NAME_SUB, NAME_STEP = 0.85, 0.55, 0.72   # 字の大きさは字幕の字の 0.85 倍（名前）・0.55 倍（ひと言）、縦に並べる字の送り（と列の幅）は字の大きさの 0.72 倍＝字 1 つ分（ASS の \\fs は行の高さで、この字体の字そのものは \\fs の約 0.7。画面の再生の縦書きと同じ詰まり方）
INTRO_FX = ("fade", "chars", "slide", "blur")   # 人物の紹介の出方・消え方（作品の字幕の見た目 sub_style の intro_fx）：じわっと（既定）・一字ずつ・すべり込み・ぼかしから
VERT = str.maketrans({"ー": "丨", "－": "丨", "-": "丨", "―": "︱", "—": "︱", "…": "︙", "（": "︵", "）": "︶", "(": "︵", ")": "︶", "「": "﹁", "」": "﹂", "、": "︑", "。": "︒", "〜": "≀", "~": "≀"})   # 縦書きで向きの変わる字（伸ばす棒・かっこ・句読点）を縦の形に
CARD_Y, CARD_VTT, CARD_LEAD, CARD_SEC = 0.50, 45, 0.4, 2.2   # 時間の文字（「十五年前」など）：画面の中央に、場面の頭から 0.4 秒後に 2.2 秒（動画の生成時ではなく、字幕と同じ仕組みであとから入れる）
SUB_FIXED_TALL = {"size": 8.3, "chars": 14, "pos": 72, "lines": 2}   # 縦 9:16 の作品の字幕は全作品この見た目で固定（作品ごと・フレームワークの設定では変えられない。Chrome で 9%・66% の字幕は幅の 79%・中心 72% に見えていた（::cue の大きさと位置はブラウザ任せ）ので、その見た目＝8.3%・72% にそろえ、画面の再生は焼き込みと同じ計算で重ねて描く）
SUB_NAME_TALL = 11                    # 縦の作品の人物の紹介の大きさの基準（字幕の大きさ 11% のときの見た目のまま。字幕を固定したときに人物の紹介まで小さくならないように）
SUB_MARGIN, SUB_MARGIN_TALL = 0.15, 0.07   # 字幕の左右の余白（幅に対して）：横の作品は 15%（配信アプリのボタンと重ならないように）、縦は 9% の字で 14 文字入るよう 7%
SUB_OUTLINE = 0.034                   # 字幕の字の縁取りの太さ（ASS の字の大きさに対して。字そのものの約 0.05 倍＝画面の再生の縁取りと同じ。前の 0.07 は焼き込みだけ太かった）。色は濃いグレー（画面の再生と同じ）。人物の紹介には付けない
SUB_DEFAULT = {"size": 11, "chars": MAXC, "pos": 74, "lines": 2}   # 字幕の見た目の既定：字の大きさ（縦の動画の幅の %。横の動画は高さの 9.5%×size/11）・1 行の文字数・高さ（字幕の塊の中心を上から %）・行数（1 枚の字幕の行の数まで）
SUB_RANGE = {"size": (7, 16), "chars": (4, 12), "pos": (10, 90), "lines": (1, 2)}   # 作品ごとに変えられる範囲（project["sub_style"]。作品の中ではどの話も同じ見た目。横の作品などで 1 行だけにもできる）。横の動画の 1 行の文字数は SUB_CHARS_WIDE まで
SUB_DEFAULT_WIDE = {"size": 7, "chars": 16, "pos": 87, "lines": 1}   # 横 16:9 の作品の既定：字は高さの 6.0%・1 行 16 文字・高さ 87%・1 行だけ（1 行 16 文字なら、セリフの切れ目が不自然になりにくい）
SUB_CHARS_WIDE = 30                    # 横 16:9 の作品の 1 行の文字数の上限（横の幅 1920 に、いちばん小さい字で入る数）
FMT = 12                               # 字幕の作り方の版。変えると、古い版で作った回の字幕を開いたときに作り直す（1＝折り返し無し → 2＝9 文字・2 行ずつ → 3＝意味の切れ目で送る → 4＝句読点を空白に・行の終わりの句読点を消す（中央に見せる）→ 5＝画面の字幕の幅の指定（size:80%）をやめた（Chrome で左に寄った））→ 6＝改行と字幕の分け方を全部の分け方から選ぶ→ 7＝字を大きく（1 行 8 文字）→ 8＝さらに大きく（1 行 7 文字）→ 9＝字幕 1 枚ずつを単語の時刻で置く→ 10＝長い言葉の切り方を直す（「からで／すが」）→ 11＝時刻を回の動画と同じ並べ方で数える→ 12＝言葉の中で切らない・カットの切り替わりにそろえる
_lock = threading.Lock()
_tried = {}                           # (slug, n) → 字幕の無い回を作り始めた時刻（失敗が続いても RETRY_SEC に 1 回だけ）
RETRY_SEC = 300
_working = {}                         # (slug, n, "sub"|"burn"|"bgm"|"reedit") → 始めた時刻：同じ回の同じ作業を二重に動かさない
_took = {}                            # 作業の種類 → 前回かかった秒数（画面の進捗バーの予想時間）
EXPECT = {"reedit": 180, "sub": 180, "burn": 90, "bgm": 20}   # 〔案〕まだ 1 回も終わっていないときの予想秒数（画面の文「数分」「1〜2 分」「数秒」に合わせた）
_sub_prog = {}                        # (slug, n) → [段（len＝ビートの長さを測る・words＝セリフの時刻を聞き取る）, 済んだ数, 全部の数]：字幕を作っている回の進み具合（画面に出す）


def _first_ep(pj):
    eps = pj.get("episodes") or []
    return eps[0]["id"] if eps else None


def mark_scores(slug, ep_scores, pass_mark):
    """工場が点を付けたら、各話の最新の回にその点を書き、合格点以上なら「合格版」の印を付ける（同じ話の前の印は外す。1 話に 1 つ）。
    ep_scores＝{話の id: 点}。戻り値＝印を付けた {話の id: 回の番号}"""
    marked = {}

    def f(p2):
        rs = p2.get("short_rounds") or []
        for ep, score in ep_scores.items():
            mine = [r for r in rs if (r.get("ep") or _first_ep(p2)) == ep]
            if not mine:
                continue
            last = max(mine, key=lambda r: r["n"])
            last["score"] = score
            if score >= pass_mark:
                for r in mine:
                    r.pop("accepted", None)
                last["accepted"] = {"score": score, "at": P.now_iso()}
                marked[ep] = last["n"]
    P.update_fresh(slug, f)
    return marked


def rounds(pj, ep=None):
    """回の一覧（古い順）。ep を渡すとその話の回だけ"""
    rs = list(pj.get("short_rounds") or [])
    if ep is None:
        return rs
    first = _first_ep(pj)
    return [r for r in rs if (r.get("ep") or first) == ep]


def _fit(w, size_px, margin=SUB_MARGIN):
    """幅 w の動画に、大きさ size_px の字が 1 行に何文字入るか（左右 margin ずつの余白の内側。明朝の全角 1 文字の送りは大きさの 0.68 倍＝実測）"""
    return max(4, int((w - 2 * round(w * margin)) / (size_px * 0.68)))


def sub_frame(pj):
    """字幕の大きさを数える動画の枠 (幅, 字の大きさ 1 あたりの px)。縦は 1080×1920 で字は幅の size%、横は 1920×1080 で字は高さの 9.5%×size/11（write_ass と同じ）"""
    return (1080, 1080 / 100) if P.aspect_of(pj) == "9:16" else (1920, 1080 * 0.095 / 11)


def sub_range(pj):
    """作品の向きに合わせた、字幕の見た目の範囲（横の動画は 1 行の文字数を SUB_CHARS_WIDE まで）"""
    if P.aspect_of(pj) == "9:16":
        return {k: (v, v) for k, v in SUB_FIXED_TALL.items()}          # 縦は固定（範囲が 1 つの値＝sub_style が必ずこの値にする）
    return dict(SUB_RANGE, chars=(SUB_RANGE["chars"][0], SUB_CHARS_WIDE))


def sub_default(pj):
    """作品の向きに合わせた、字幕の見た目の既定（横の動画は SUB_DEFAULT_WIDE）。フレームワークの作品は、その版の編集の設定（edit.sub_style）が向きごとの既定を上書きする。
    画面で変えた見た目（project["sub_style"]）はこの既定より優先"""
    if P.aspect_of(pj) == "9:16":
        return dict(SUB_FIXED_TALL)                                   # 縦は固定
    out = dict(SUB_DEFAULT_WIDE)
    from . import framework as FW
    fs = (FW.edit_settings(pj).get("sub_style") or {}).get("wide" if P.aspect_of(pj) != "9:16" else "tall") or {}
    out.update({k: v for k, v in fs.items() if k in out})
    return out


def sub_style(pj):
    """作品の字幕の見た目 {size, chars, pos, lines, fit, maxc, at}。fit＝その大きさで 1 行に入る文字数（作品の向きの枠 sub_frame で数える）、
    maxc＝実際に使う 1 行の文字数（選んだ数が入らなければ入る数まで減らす。画面の再生と焼き込みで改行をそろえる）、lines＝1 枚の字幕の行の数まで、at＝最後に変えた時刻"""
    s = pj.get("sub_style") or {}
    out, rg = {}, sub_range(pj)
    for k, d in sub_default(pj).items():
        lo, hi = rg[k]
        try:
            v = int(round(float(s.get(k, d))))
        except (TypeError, ValueError):
            v = d
        out[k] = min(hi, max(lo, v))
    w, unit = sub_frame(pj)
    out["margin"] = SUB_MARGIN_TALL if P.aspect_of(pj) == "9:16" else SUB_MARGIN   # 左右の余白（write_ass と入る文字数で使う）
    out["fit"] = _fit(w, round(unit * out["size"]), out["margin"])
    out["maxc"] = min(out["chars"], out["fit"])
    out["intro_fx"] = s.get("intro_fx") if s.get("intro_fx") in INTRO_FX else intro_fx_default(pj)   # 人物の紹介の出方（焼き込みと画面の再生の重ね描きで使う。VTT には効かないので style_key に入れない）
    out["name_size"] = SUB_NAME_TALL if P.aspect_of(pj) == "9:16" else out["size"]   # 人物の紹介の大きさの基準（縦は字幕を固定しても 11% のまま）
    out["tall"] = P.aspect_of(pj) == "9:16"                          # 縦の動画か（画面の再生の VTT で人物の紹介の列を置くのに使う）
    try:
        out["at"] = float(s.get("at") or 0)
    except (TypeError, ValueError):
        out["at"] = 0.0
    return out


def intro_fx_default(pj):
    """出方を選んでいない作品の人物の紹介の出方：作品ごとに 4 種類のどれか（作品の ID から決めるので、どの話・いつ開いても同じ）"""
    return INTRO_FX[int(hashlib.md5(str(pj.get("slug") or "").encode("utf-8")).hexdigest(), 16) % len(INTRO_FX)]


def style_key(st):
    """回の字幕ファイル（VTT・SRT）に効く見た目の印（1 行の文字数・高さ・大きさ・行数。大きさは VTT の上端の計算に効く）。
    行数は 2（既定）のとき付けない（行数を足す前に作った回を作り直さない）。末尾の n6＝言葉の途中で切らない直し（「どうぞよ／ろしく」「お／願い」）で組み直した字幕、n5＝セリフの字幕どうしが重ならないように組み直した字幕、n3＝人物の紹介を左上の縦書きにした VTT（n2＝右上）。前の回も開いたら並べ直す"""
    return f"{st['maxc']}:{st['pos']}:{st['size']}" + (f":{st['lines']}" if st.get("lines", 2) != 2 else "") + ":n6"


def sync_round(pj, out: Path, files, note, ep=None):
    """1 本の動画 out が「回」として未記録なら記録し、字幕を裏で作り始める。返り値：新しく記録した回の番号か None"""
    slug = pj["slug"]
    rel = str(out.relative_to(P.PROJECTS_DIR / slug))
    if any(r.get("file") == rel for r in rounds(pj)):
        return None
    res = {}

    def f(p2):
        rs = p2.setdefault("short_rounds", [])
        if any(r.get("file") == rel for r in rs):
            return
        n = (rs[-1]["n"] + 1) if rs else 1
        rs.append({"n": n, "ep": ep or _first_ep(p2), "file": rel, "at": P.now_iso(), "note": (note or "")[:300],
                   "files": [str(Path(x).relative_to(P.PROJECTS_DIR / slug)) for x in files],   # この回に使ったクリップ（字幕の時刻はここから。あとで採用が変わっても回は変わらない）
                   "vtt": None, "srt": None, "sub_file": None, "sub_error": None})
        res["n"] = n
    P.update_fresh(slug, f)
    if res.get("n"):
        ensure_subtitles(slug, res["n"])
    return res.get("n")


def working(slug, n, kind):
    with _lock:
        return (slug, n, kind) in _working


def _finish(key):
    """作業の印を外し、かかった秒数を覚える（_lock を持っている所から呼ぶ）。すぐ終わったもの（失敗・することが無かった）は覚えない"""
    t = _working.pop(key, None)
    if t and time.time() - t >= 3:
        _took[key[2]] = time.time() - t


def prog(slug, n, kind):
    """画面の進捗バー用：その作業を始めた時刻と予想秒数（動いていなければ None）。予想は前回かかった秒数、無ければ EXPECT"""
    with _lock:
        t = _working.get((slug, n, kind))
        return {"started_at": t, "expected": int(_took.get(kind) or EXPECT.get(kind, 120)), "stage": "in_progress", "mini": 1} if t else None


def busy_sig(slug):
    """裏で作っている字幕・焼き込み・BGM と字幕の進み具合の要約（作品の状態 API の「変わったか」の印に入れる。
    入れないと、作り始めても印が変わらず、画面は字幕を作っていることも進み具合も知らないまま、作り直しのボタンだけ隠れていた）"""
    with _lock:
        return repr((sorted((n, k) for s, n, k in _working if s == slug), sorted((n, list(v)) for (s, n), v in _sub_prog.items() if s == slug)))


def reset_subtitles(slug, n):
    """回 n の字幕を作り直す（一度作った字幕は、頼まれるまでそのまま）：
    文と時刻（VTT・SRT・ASS）と、焼き込んだ動画・それを速くした動画・いいね促し／終わりの画面を付けた動画を消し、聞き取りから組み直す。返り値：始めたら True"""
    if working(slug, n, "sub") or working(slug, n, "burn"):
        return False
    exp = P.PROJECTS_DIR / slug / "exports"
    for f in exp.glob(f"round{n}*"):
        if re.match(rf"round{n}(?!\d)", f.name) and (f.suffix in (".vtt", ".srt", ".ass") or "_sub" in f.stem):   # 回 n の字幕と、字幕を焼いた動画（とそれから作った動画）だけ。字幕なしの動画は残す
            f.unlink(missing_ok=True)
    def f(p2):
        for x in p2.get("short_rounds") or []:
            if x["n"] == n:
                for k in ("vtt", "srt", "sub_file", "sub_error", "fmt", "layout_fmt", "fmt_old", "cues", "sub_how"):
                    x.pop(k, None)
    P.update_fresh(slug, f)
    _tried.pop((slug, n), None)
    ensure_subtitles(slug, n)
    return True


def redo_intros(slug, n, wait=False):
    """回 n の話の人物紹介を、フレームワークの今の決まりで付け直し（framework.redo_intros）、字幕を作り直す（前の決まりで付けた紹介を新しい仕組みに合わせる）。
    動画はそのまま。返り値：始めたら True（付け直しているか字幕を作っている途中なら False）。wait＝終わるまで待つ（コマンド用）"""
    from . import framework as FW
    key = (slug, n, "intro")
    with _lock:
        if key in _working or (slug, n, "sub") in _working or (slug, n, "burn") in _working:
            return False
        _working[key] = time.time()

    def run():
        msg = None
        try:
            pj = P.load(slug)
            r = next(x for x in rounds(pj) if x["n"] == n)
            notes = FW.redo_intros(slug, r.get("ep") or _first_ep(pj))
            print(f"[Shot] {slug}: 第 {n} 回の人物紹介を付け直しました" + (f"（{'／'.join(notes)}）" if notes else ""), flush=True)
        except Exception as e:
            msg = str(e)[:200]                                            # 回に残す失敗の理由
            print(f"[Shot] {slug}: 第 {n} 回の人物紹介を付け直せませんでした：{e}", flush=True)

        def f(p2):
            for x in p2.get("short_rounds") or []:
                if x["n"] == n:
                    x.pop("intro_error", None)
                    if msg:
                        x["intro_error"] = msg
                    else:
                        x["intro_at"] = P.now_iso()
        P.update_fresh(slug, f)
        with _lock:
            _working.pop(key, None)
        if not msg:
            reset_subtitles(slug, n)                                      # 紹介の時刻は字幕と一緒に作る（_build_subs）

    if wait:
        run()
    else:
        threading.Thread(target=run, daemon=True, name=f"shot-intro-{slug}-{n}").start()
    return True


def reedit(slug, n, wait=False):
    """回 n の動画を、今の編集（場面の変わり目の遷移・回想の見え方）でつなぎ直し、同じファイルに置き換える（前に作った話にも新しい編集を入れるため。画面の「編集し直す」）。
    その回に使ったクリップを、今の決まりの長さ（round_timeline）でつなぐ。長さが変わらなければ字幕はそのまま。前に作った回は、ビートの終わりの切り詰め方がその後変わっていて
    長さが変わることがある（字幕の時刻がずれる）ので、そのときは字幕を聞き取りから作り直す。BGM 入り・字幕つきなどは、元の動画が新しくなったのを見て作り直される。
    返り値：始めたら True（作っている途中なら False）。wait＝終わるまで待つ（コマンド用）"""
    key = (slug, n, "reedit")
    with _lock:
        if key in _working:
            return False
        _working[key] = time.time()

    def run():
        try:
            pj = P.load(slug)
            r = next(x for x in rounds(pj) if x["n"] == n)
            tl = round_timeline(pj, r)
            if not tl:
                raise RuntimeError("この回に使った動画が見つかりません")
            ep = next((e for e in pj.get("episodes") or [] if e["id"] == (r.get("ep") or _first_ep(pj))), {})
            out = P.PROJECTS_DIR / slug / r["file"]
            before = float(FF.duration(out) or 0) if out.exists() else 0.0
            TR.join_clips([s for s, _c, _k in tl], [c for _s, c, _k in tl], [k for _s, _c, k in tl], ep, P.is_short(pj), out)

            def f(p2):
                for x in p2.get("short_rounds") or []:
                    if x["n"] == n:
                        x["reedit_at"] = P.now_iso()
                        x.pop("reedit_error", None)
            P.update_fresh(slug, f)
            after = float(FF.duration(out) or 0)
            if abs(after - before) > 0.05:                                # 長さが変わった（前の切り詰め方の回）→ 字幕の時刻がずれるので作り直す
                print(f"[Shot] {slug}: 第 {n} 回の長さが {before:.2f} → {after:.2f} 秒になったので字幕を作り直します", flush=True)
                reset_subtitles(slug, n)
            print(f"[Shot] {slug}: 第 {n} 回を編集し直しました", flush=True)
        except Exception as e:
            msg = str(e)[:200]                                            # 回に残す失敗の理由

            def g(p2):
                for x in p2.get("short_rounds") or []:
                    if x["n"] == n:
                        x["reedit_error"] = msg
            try:
                P.update_fresh(slug, g)
            except Exception:
                pass
            print(f"[Shot] {slug}: 第 {n} 回を編集し直せませんでした（{e}）", flush=True)
        finally:
            with _lock:
                _finish(key)

    if wait:
        run()
    else:
        threading.Thread(target=run, daemon=True, name=f"shot-reedit-{slug}-{n}").start()
    return True


def sub_fresh(pj, r, brel=None):
    """回 r の字幕つき動画が、今の元の動画（BGM 入りなど）と今の字幕（SRT）から焼いたものか。
    字幕だけ作り直したとき、元の動画より新しいというだけで古い字幕の焼き込みを「新しい」としていた（保存・1.25 倍が古い字幕のまま）"""
    base = P.PROJECTS_DIR / pj["slug"]
    sf, bf = base / sub_rel(pj, r), base / (brel or base_rel(pj, r))
    srt = base / r["srt"] if r.get("srt") else None
    if not (sf.exists() and bf.exists() and srt is not None and srt.exists()):
        return False
    if r.get("name_cards") and (r.get("burn_fx") or INTRO_FX[0]) != sub_style(pj)["intro_fx"]:   # 焼いたときと人物の紹介の出方が違う（既定が作品ごとの出方になる前に焼いた回はじわっと）→ 焼き直す
        return False
    return sf.stat().st_mtime >= max(bf.stat().st_mtime, srt.stat().st_mtime, SYNC_SINCE, BURN_SINCE, sub_style(pj)["at"])   # 作品の字幕の見た目を変えたら焼き直す


def ensure_subtitles(slug, n):
    """回 n の字幕（VTT・SRT）を裏で作る（すでにあれば何もしない）"""
    key = (slug, n, "sub")
    with _lock:
        if key in _working:
            return
        _working[key] = time.time()
    threading.Thread(target=_build_subs, args=(slug, n), daemon=True, name=f"shot-sub-{slug}-{n}").start()


_keep_cache = {}                                                   # (動画のパス, 更新時刻, 秒) → 残す長さ


def _ends_with_line(pj, cut):
    """ビートの脚本の最後がセリフか（セリフのあとに動きのト書きが無い）。
    生成プロンプトの最後のカットにセリフが無い（セリフのあとに引き・物の寄りなどのカットがある）ときは False（冒頭の引きの画を切り落としてしまうため）"""
    from . import prompts as PR
    try:
        ep = next(e for e in pj.get("episodes") or [] if e.get("id") == cut.get("episode"))
        sc, _sid, k = P._scene_by_ref(ep, cut.get("shot_ref"))
        lines = P.scene_shots(sc)[k][0]
        if not (bool(lines) and lines[-1].get("kind") == "line"):
            return False
        shots = PR.parse_shots(cut.get("prompt_en") or "", cut.get("seconds"))
        return bool(shots[-1]["dialogue"])                                 # 最後のカットでセリフを言っている
    except Exception:
        return False


KEEP_AFTER_LINE = 0.3                                              # セリフで終わるビートで、言い終えてから残す秒（0.6 秒では不要な間に見えた）


def keep_seconds(pj, cut, src):
    """つなぐときに残すビートの長さ（秒）。動画モデルは決まった刻みでしか長さを選べなかったり、頼んだ長さより長く返したりして、ビートの終わりに余りが出る。
    脚本の秒数（0.1 秒単位）まで切り詰めるが、声が続いていればその終わり＋0.3 秒までは残す。
    脚本がセリフで終わるビートは、言い終えた KEEP_AFTER_LINE 秒後で切る（余りを残すとテンポが悪くなる）。
    言い終わりは単語ごとの時刻で見る（まとまりの終わりの時刻は実際の声より 1 秒ほど遅いことがあり、1.2〜1.3 秒の無言が残った）。
    セリフの無いビートは脚本の秒数で切る（文字起こしが無音を「ご視聴ありがとうございました」と聞き違え、2.5 秒のビートが 10 秒残った）。
    Shot だけ。切る量が 0.15 秒未満なら切らない。結合（server._join_build）と字幕（_build_subs）が同じ値を使う"""
    dur = float(FF.duration(src) or 0)
    want = float(cut.get("seconds") or 0)
    if not (P.is_short(pj) and dur):
        return dur
    if not cut.get("dialogue"):                                         # セリフの無いビート：声を探さず脚本の秒数で切る
        return dur if not want or dur - want < 0.15 else round(want, 2)
    ends_line = _ends_with_line(pj, cut)
    if not ends_line and (not want or dur - want < 0.15):
        return dur
    key = (str(src), src.stat().st_mtime_ns, want, ends_line)
    if key in _keep_cache:
        return _keep_cache[key]
    end = None
    try:
        from . import review as RV
        tr = RV.transcribe(src, words=True)
        if tr is not None and not tr.get("error"):
            ws = [float(b) for a, b, t in tr.get("words") or [] if str(t or "").strip()]
            end = max(ws or [float(b) for a, b, t in tr.get("segments") or [] if str(t or "").strip()] or [0.0])
    except Exception:
        end = None
    if end is None:                                                   # 文字起こしが無いときは音のある区間で見る
        try:
            end = max([float(b) for a, b in FF.speech_spans(src)] or [0.0])
        except Exception:
            end = dur
    keep = min(dur, end + KEEP_AFTER_LINE) if ends_line and end else min(dur, max(want, end + 0.3))
    keep = dur if dur - keep < 0.15 else round(keep, 2)
    _keep_cache[key] = keep
    return keep


def _split_by_chars(spans, lines):
    """話している区間 spans [(a,b)] の時間を、脚本の各行の文字数の割合で分けて [(start, end, text)] にする（区間の数と行数が違うとき）。
    区間の中だけを使う（区間の間の無音は飛ばす）ので、間が長くても字幕が無音に食い込まない"""
    total = sum(len(t) for t in lines) or 1
    talk = sum(b - a for a, b in spans) or 1

    def at(ratio):                                                   # 話した時間の ratio（0〜1）の時点
        want = talk * ratio
        for a, b in spans:
            if want <= b - a:
                return a + want
            want -= b - a
        return spans[-1][1]
    out, done = [], 0
    for s in lines:
        a, b = at(done / total), at((done + len(s)) / total)
        out.append((a, b, s))
        done += len(s)
    return out


def _char_times(script, words):
    """台本の文字（script。句読点・空白を除いた並び）ごとの話した時刻。聞き取りの単語の時刻を文字に配り、台本と聞き取りの文字を突き合わせて当てる。
    合わなかった文字は前後の合った文字の時刻から補う。返り値：script と同じ長さの [時刻]（合う文字が少なすぎれば None）"""
    import difflib
    from . import review as RV
    rec, rt = [], []
    for a, b, w in words:
        s = RV._norm(w)
        for k, ch in enumerate(s):
            rec.append(ch)
            rt.append(a + (b - a) * k / max(1, len(s)))
    if not rec or not script:
        return None
    sm = difflib.SequenceMatcher(None, script, "".join(rec), autojunk=False)
    known = [None] * len(script)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            known[blk.a + k] = rt[blk.b + k]
    hit = [i for i, x in enumerate(known) if x is not None]
    if len(hit) < max(2, len(script) * 0.3):                         # 3 割も合わない（聞き取りが崩れた）→ 使わない
        return None
    first, last = hit[0], hit[-1]
    for i in range(len(script)):
        if known[i] is not None:
            continue
        if i < first:                                                 # 頭の合わない文字（数字の書き方の違いなど）：聞き取りの最初の言葉から合った文字までに並べる
            t0 = min(rt[0], known[first])
            known[i] = t0 + (known[first] - t0) * i / first
        elif i > last:                                                # 終わりの合わない文字：合った文字から聞き取りの最後までに並べる
            t1 = max(rt[-1], known[last])
            known[i] = known[last] + (t1 - known[last]) * (i - last) / (len(script) - 1 - last)
        else:
            lo = max(j for j in hit if j < i)
            hi = min(j for j in hit if j > i)
            known[i] = known[lo] + (known[hi] - known[lo]) * (i - lo) / (hi - lo)
    return known


def _word_rows(lines, words, offset, maxc, maxl=2):
    """セリフ（lines）を字幕の 1 枚ずつ（split_cues。1 行 maxc 文字・maxl 行まで）に分け、各枚を、その文字を話している時刻に置く。返り値 [(start, end, text)] か None"""
    from . import review as RV
    script = "".join(RV._norm(l) for l in lines)
    times = _char_times(script, words)
    if times is None:
        return None
    rows, pos = [], 0
    for line in lines:
        for g in split_cues(line, maxc, maxl):
            n = len(RV._norm("".join(g)))
            text = "\n".join(x for x in (disp_line(l) for l in g) if x)
            if n and text:
                a, b = times[pos], times[min(len(times) - 1, pos + n - 1)] + 0.25
                rows.append([offset + a, offset + b, text])
            pos += n
    for r in rows:
        r[1] = max(r[1], r[0] + 0.6)                                  # 一瞬で消えない
    for i in range(len(rows) - 1):                                    # 次の字幕と重ねない・すき間が短ければ次まで出しておく（0.6 秒に延ばしたあとで切る。先に切ってから延ばしていて、次の字幕と重なり、同じ高さで 2 枚が重なって読めなかった）
        nxt = rows[i + 1][0]
        rows[i][1] = nxt if nxt - rows[i][1] < 0.4 else min(rows[i][1], nxt)
    return [tuple(r) for r in rows]


def _cues_for_clip(pj, cut, src: Path, offset):
    """1 クリップ分の字幕の元（_compose が 1 行の文字数に合わせて字幕にする）と作り方。文は必ず脚本のセリフ（dialogue[].ja。生成プロンプトの元）。
    元は {"kind": "words", lines, words, offset}（単語の時刻）か {"kind": "cues", cues: [(start, end, セリフ 1 つ)]}（行に分ける前）か None。
    時刻は whisper（音声の文字起こし）の区間から：区間の数が行数と同じならそのまま、違えば話した時間を行の文字数の割合で分ける。
    whisper が無ければ音の区間（silencedetect）で同じことをする（台本とプロンプトをもとに当てる）"""
    lines = [str(l.get("ja") or "").strip() for l in (cut.get("dialogue") or []) if str(l.get("ja") or "").strip()]
    if not lines:
        return None, "none"
    spans, how = [], "none"
    try:
        from . import review as RV
        tr = RV.transcribe(src, words=True)
        if tr is not None and not tr.get("error"):
            words = [list(w) for w in tr.get("words") or []]
            if words and _word_rows(lines, words, offset, MAXC):       # 字幕 1 枚ずつを、その言葉を話している時刻に
                return {"kind": "words", "lines": lines, "words": words, "offset": offset}, "words"
            if words:                                                 # 聞き取れたが台本と合わない（使うと 2 人のセリフが最後の数秒に詰まることがある）→ 聞き取りの区間は使わず、カット割りどおりに出す
                segs = _shot_rows(cut, lines, FF.scene_cuts(src), float(FF.duration(src) or 0))
                if segs:
                    return {"kind": "cues", "cues": [[offset + a, offset + b, t] for a, b, t in segs]}, "shots"
            spans = [(float(a), float(b)) for a, b, t in tr.get("segments") or [] if str(t or "").strip() and float(b) > float(a)]
            how = "whisper"
            need = sum(len(s) for s in lines) / P.SPEECH_CPS              # 台本のセリフを普通の速さで話すのにかかる秒数
            if spans and sum(b - a for a, b in spans) < need * 0.4:      # 聞き取れた時間が短すぎる（叫び声などで一部しか取れない）→ 音の区間に任せる（使うと 5 秒のセリフの字幕が 0.3 秒ずつで流れてしまう）
                spans = []
    except Exception:
        spans = []
    if not spans:
        try:
            spans = [tuple(x) for x in FF.speech_spans(src)]
            spans = [(float(a), float(b)) for a, b in spans if b > a]
        except Exception:
            spans = []
        how = "silence" if spans else "none"
    if not spans:
        return None, how
    if len(spans) == len(lines):
        segs = [(a, b, t) for (a, b), t in zip(spans, lines)]
    else:
        segs = _split_by_chars(spans, lines)
    return {"kind": "cues", "cues": [[offset + a, offset + max(b, a + 0.6), t] for a, b, t in segs]}, how


def _name_at(t0, a, end, name, say, vcuts):
    """人物の紹介 1 つの出る時刻 (start, end, 名前, ひと言)。t0＝そのクリップの頭、a＝紹介のカットの頭（プロンプトの秒から数えた回の中の秒）、end＝そのクリップの終わり（いずれも回の中の秒）。
    ビートの途中のカットなら、近く（NAME_SNAP 秒以内）の回の動画の実際の切り替わりを頭にする（プロンプトの秒と実際の切り替わりは 0.5 秒前後ずれる）"""
    near = [c for c in vcuts if abs(c - a) <= NAME_SNAP and t0 + 0.3 < c and c + NAME_LEAD + 0.5 < end] if a > t0 + 0.05 else []
    if near:
        a = min(near, key=lambda c: abs(c - a))
    return (a + NAME_LEAD, min(end, a + NAME_LEAD + NAME_SEC), name, say)


def _shot_rows(cut, lines, cuts_at, dur):
    """生成プロンプトのカット割り（どのカットでどのセリフを言うか）どおりに、各セリフをそのカットの間に置く → [(start, end, text)] か None。
    カットの区切りは実際の切り替わり（cuts_at の数がカットの数 −1 と同じとき）、違えばプロンプトの秒数。声の時刻が分からないときだけ使う"""
    from . import prompts as PR
    shots = PR.parse_shots(cut.get("prompt_en") or "", cut.get("seconds"))
    if not dur or sum(len(s["dialogue"]) for s in shots) != len(lines):
        return None
    edges = [0.0] + list(cuts_at) + [dur] if len(cuts_at) == len(shots) - 1 else [min(s["start"], dur) for s in shots] + [dur]
    out, k = [], 0
    for i, s in enumerate(shots):
        ls = lines[k:k + len(s["dialogue"])]
        k += len(ls)
        if ls and edges[i + 1] > edges[i]:
            out += _split_by_chars([(edges[i], edges[i + 1])], ls)
    return out or None


SNAP_SEC = 0.5                                                      # 字幕の出入りがカットの切り替わりからこの秒以内なら、切り替わりにそろえる（Netflix の字幕の決まり：7 フレーム以内はそろえる。こちらは 1 カット 1 人なので 0.5 秒まで）


def _snap(cues, cuts):
    """字幕 [(start, end, text)] を、近くのカットの切り替わり cuts（回の中の秒）にそろえる。前の人のセリフが次の人のカットに残らない。
    0.6 秒より短くなるときはそろえない（読めない）。出だしをそろえたときは、すぐ前の字幕を切り替わりまで出しておく（一瞬消えない）"""
    out = []
    for a, b, x in cues:
        for c in cuts:
            if a + 0.05 < c < b - 0.05:
                if b - c <= SNAP_SEC and c - a >= 0.6:
                    b = c
                elif c - a <= SNAP_SEC and b - c >= 0.6:
                    if out and out[-1][1] >= a - 0.05:
                        out[-1] = (out[-1][0], c, out[-1][2])
                    a = c
        out.append((a, b, x))
    return out


def _compose(items, maxc, maxl=2):
    """字幕の元（回の round<n>.src.json：クリップごとの _cues_for_clip の元＋そのクリップの終わり end）→ 字幕 [(start, end, text)]（1 行 maxc 文字・maxl 行ずつ）。
    1 行の文字数を変えたときは、聞き取りをやり直さずにここから組み直す"""
    cues = []
    for it in items:
        if it["kind"] == "words":
            cs = _word_rows(it["lines"], it["words"], it["offset"], maxc, maxl) or []
        else:
            src = sorted(tuple(x) for x in it["cues"])
            src = [(a, max(a + 0.1, min(b, src[i + 1][0])) if i + 1 < len(src) else b, x) for i, (a, b, x) in enumerate(src)]   # 次のセリフの頭で切る（_cues_for_clip が 0.6 秒に延ばした分が次と重なっていた）
            cs = layout(src, maxc, maxl)
        cues.extend((a, min(b, it["end"]), x) for a, b, x in _snap(cs, it.get("cuts") or []) if a < it["end"])
    return cues


def _fmt(t, sep):
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d}{sep}{int(round((s - int(s)) * 1000)):03d}"


def round_timeline(pj, r, on_clip=None):
    """回 r の動画の中でのビートの並べ方 [(クリップ, ビート, 長さ)]。字幕の時刻といいね促しの切れ目は必ずこれで数える。
    今はビートの終わりの余りを切り詰めてつなぐが、以前につないだ回の動画は丸ごとの長さ。どちらでつないだかは記録が無いので、
    回の動画の長さに近いほうを使う（違う数え方の字幕を重ねると、最後で数秒ずれる）。
    on_clip(済んだ数, 全部の数)：1 本測るたびに呼ぶ（残す長さは聞き取りで決めるので 1 本数秒かかる。字幕の進み具合に使う）"""
    slug = pj["slug"]
    cuts = {str(Path(v["path"]).name): c for c in pj.get("cuts", []) for v in c["video"].get("versions") or [] if v.get("path")}
    clips, files = [], r.get("files") or []
    for i, rel in enumerate(files, 1):
        src = P.PROJECTS_DIR / slug / rel
        if src.exists():
            cut = cuts.get(src.name)
            full = float(FF.duration(src) or 0)
            ver = next((v for v in (cut or {}).get("video", {}).get("versions") or [] if Path(str(v.get("path") or "")).name == src.name), {})
            clips.append((src, cut, full, keep_seconds(pj, cut, src) if cut is not None else full, float(ver.get("keep") or 0) or None))   # 最後＝つないだときに記録した残す長さ（版の keep）
        if on_clip:
            on_clip(i, len(files))
    video = P.PROJECTS_DIR / slug / r["file"]
    vdur = float(FF.duration(video) or 0) if video.exists() else 0.0
    ways = [[c[3] for c in clips], [c[4] or c[3] for c in clips], [c[2] for c in clips]]   # 今の決まりで切り詰めた長さ・つないだときに記録した長さ・丸ごとの長さ
    best = min(ways, key=lambda w: abs(vdur - sum(w))) if vdur else ways[0]   # 回の動画の長さにいちばん近い数え方（つないだ後に脚本を直したビートで今の決まりの長さが変わり、後ろの字幕が数秒ずれることがある）
    return [(c[0], c[1], k) for c, k in zip(clips, best)]


def _build_subs(slug, n):
    try:
        pj = P.load(slug)
        r = next((x for x in rounds(pj) if x["n"] == n), None)
        if not r:
            return
        items, t, hows = [], 0.0, set()
        def measured(i, total):
            _sub_prog[(slug, n)] = ["len", i, total]
        tl = round_timeline(pj, r, measured)                          # 回の動画と同じ並べ方
        prog = _sub_prog[(slug, n)] = ["words", 0, sum(1 for _s, c, _k in tl if c is not None)]
        used = [c for _s, c, _k in tl if c is not None]
        ep = next((e for e in pj.get("episodes") or [] if used and e.get("id") == used[0].get("episode")), None)
        texts = iter(TR.time_cards(ep, used) if ep else [None] * len(used))
        cards = []                                                    # 時間が飛ぶ場面の頭の文字 [(start, end, text)]
        names, named = [], set()                                      # 人物の紹介 [(start, end, 名前, ひと言)]（同じ人は回の中で 1 度だけ）
        for src, cut, keep in tl:
            if cut is not None:
                card = next(texts)
                if card and keep > CARD_LEAD + 0.5:
                    cards.append((t + CARD_LEAD, t + min(keep, CARD_LEAD + CARD_SEC), card))
                for off, name, say in P.cut_intros(pj, cut):
                    if name not in named and off + NAME_LEAD + 0.5 < keep:
                        names.append((t, t + off, t + keep, name, say))          # 紹介のカットの頭（プロンプトの秒）とクリップの終わり。出す時刻は下で実際の切り替わりにそろえてから
                        named.add(name)
                it, how = _cues_for_clip(pj, cut, src, t)
                if it:
                    items.append(dict(it, end=t + keep))
                hows.add(how)
                prog[1] += 1
            t += keep
        video = P.PROJECTS_DIR / slug / r["file"]
        try:
            vcuts = FF.scene_cuts(video) if video.exists() else []       # 回の動画そのもののカットの切り替わり（字幕をそろえる。ビートごとに測ると、つなぐときのコマの丸めのずれ 0.2〜0.4 秒で合わなかった）
        except Exception:
            vcuts = []
        names = [_name_at(t0, a, e, m, s2, vcuts) for t0, a, e, m, s2 in names]
        for it in items:
            a0 = it["offset"] if it["kind"] == "words" else min([c[0] for c in it["cues"]] or [it["end"]])
            it["cuts"] = [c for c in vcuts if a0 - 1 <= c <= it["end"] + 1]   # そのクリップの字幕がまたぎうる切り替わりだけ
        exp = P.PROJECTS_DIR / slug / "exports"
        exp.mkdir(parents=True, exist_ok=True)
        vtt, srt = exp / f"round{n}.vtt", exp / f"round{n}.srt"
        (exp / f"round{n}.orig.srt").unlink(missing_ok=True)          # 前の作り方の最初の SRT（restyle 用）は要らなくなる
        (exp / f"round{n}.src.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")   # 字幕の元（聞き取りの結果）。見た目を変えたらここから組み直す（restyle）
        st = sub_style(P.load(slug))                                  # 聞き取りの間に見た目が変わっても、今の見た目で書く
        cues = _compose(items, st["maxc"], st["lines"])                            # 画面の再生も焼き込みと同じ区切り（1 行 maxc 文字・2 行ずつ）。ブラウザ任せだと折り返されず幅で切れた
        _write_files(vtt, srt, cues, cards, st, names)
        rel_v, rel_s = str(vtt.relative_to(P.PROJECTS_DIR / slug)), str(srt.relative_to(P.PROJECTS_DIR / slug))

        def f(p2):
            for x in p2.get("short_rounds") or []:
                if x["n"] == n:
                    x.update(vtt=rel_v, srt=rel_s, cues=len(cues), time_cards=[[round(a, 3), round(b, 3), c] for a, b, c in cards], name_cards=[[round(a, 3), round(b, 3), m, s2] for a, b, m, s2 in names], sub_how="・".join(sorted(hows)) or "none", fmt=FMT, maxc=st["maxc"], style_key=style_key(st))
                    if x.get("fmt_old"):                                   # 作り方が変わって作り直したとき：古い焼き込みは外す（「字幕つきで書き出す」からもう一度）
                        x.update(sub_file=None, fmt_old=None)
        P.update_fresh(slug, f)
        print(f"[Shot] {slug}: 第 {n} 回の字幕 {len(cues)} 件（{'・'.join(sorted(hows))}）", flush=True)
    except Exception as e:
        print(f"[Shot] {slug}: 第 {n} 回の字幕を作れませんでした（{e}）", flush=True)
    finally:
        with _lock:
            _finish((slug, n, "sub"))
            _sub_prog.pop((slug, n), None)


def burn(slug, n):
    """回 n の動画に字幕を焼き込んだ exports/round<n>_sub.mp4 を裏で作る（libass）。返り値：始めたら True"""
    key = (slug, n, "burn")
    with _lock:
        if key in _working:
            return False
        _working[key] = time.time()
    threading.Thread(target=_burn, args=(slug, n), daemon=True, name=f"shot-burn-{slug}-{n}").start()
    return True


BGM_DIR = Path(os.environ.get("MOTTO_BGM_DIR") or (Path.home() / "motto-studio" / "bgm"))   # 共通の BGM 置き場（読むだけ。環境変数 MOTTO_BGM_DIR で場所を指定）
BGM_EXT = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac")
BGM_VOLS = {"low": -34.0, "lowmid": -32.0, "mid": -30.0, "high": -26.0}   # 音量（小・やや小・中・大）＝曲の平均の大きさをこの dB に揃える（曲ごとに元の大きさが違うため。セリフは平均 −19 dB 前後）
BGM_VOL_JA = {"low": "小", "lowmid": "やや小", "mid": "中", "high": "大"}
_bgm_mean = {}


def _bgm_level(f: Path):
    """曲の平均の大きさ（dB。volumedetect、最初の 90 秒）"""
    key = (str(f), f.stat().st_mtime_ns)
    if key not in _bgm_mean:
        o = subprocess.run(["ffmpeg", "-hide_banner", "-t", "90", "-i", str(f), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=120).stderr
        m = re.search(r"mean_volume: (-?[\d.]+) dB", o)
        _bgm_mean[key] = float(m.group(1)) if m else -20.0
    return _bgm_mean[key]
LUFS_OFFSET = 3.0                                                       # 作品の 16 曲は耳の聞こえ方の大きさ（LUFS）で BGM_VOLS＋この値にそろえる（ある作品の 16 曲で LUFS と平均の強さの差の中央値 2.9 dB。1 曲を通すときと同じくらいの大きさになる）


def _bgm_lufs(f: Path):
    """曲の耳の聞こえ方の大きさ（LUFS。ebur128 の Integrated、最初の 90 秒）。低音の多い曲は平均の強さでそろえると小さく聞こえた"""
    key = ("lufs", str(f), f.stat().st_mtime_ns)
    if key not in _bgm_mean:
        o = subprocess.run(["ffmpeg", "-hide_banner", "-t", "90", "-i", str(f), "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True, timeout=120).stderr
        m = re.findall(r"I:\s*(-?[\d.]+) LUFS", o)
        _bgm_mean[key] = float(m[-1]) if m else -20.0
    return _bgm_mean[key]


_bgm_dur = {}
_bgm_err = {}


def bgm_library():
    """曲の一覧 [{rel, mood, title, author, credit, duration}]（気分のフォルダ順）"""
    try:
        credits = json.loads((BGM_DIR / "credits.json").read_text(encoding="utf-8"))
    except Exception:
        credits = {}
    out = []
    if not BGM_DIR.is_dir():
        return out
    for d in sorted(p for p in BGM_DIR.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
        for f in sorted(d.iterdir()):
            if f.suffix.lower() not in BGM_EXT or f.name.startswith("."):
                continue
            rel = f"{d.name}/{f.name}"
            key = (rel, f.stat().st_mtime_ns)
            if key not in _bgm_dur:
                try:
                    _bgm_dur[key] = round(float(FF.probe(f).get("format", {}).get("duration") or 0), 1)
                except Exception:
                    _bgm_dur[key] = 0
            cr = credits.get(rel) or {}
            out.append({"rel": rel, "mood": d.name, "title": cr.get("title") or f.stem, "author": cr.get("author") or "",
                        "credit": "" if cr.get("no_credit") else (cr.get("credit") or ""), "duration": _bgm_dur[key]})
    return out


UP_PREFIX = "up/"                       # アップロードした曲の rel（作品の bgm/ フォルダ）
UP_MAX_BYTES = 40 * 1024 * 1024
UP_MOOD = "この作品にアップロードした曲"


def up_dir(slug):
    return P.PROJECTS_DIR / slug / "bgm"


SET_PREFIX = "set/"                     # 作品の BGM のそろい（作品の bgm/set/<役目>.mp3。music.py が作る）


def bgm_file(rel, slug=None):
    """曲の rel → 実ファイル（置き場の外・無いものは None）。up/… はその作品の bgm/ の中、set/… はその作品の bgm/set/ の中"""
    if not rel:
        return None
    own = rel.startswith((UP_PREFIX, SET_PREFIX))
    if own and not slug:
        return None
    root = (up_dir(slug) / "set" if rel.startswith(SET_PREFIX) else up_dir(slug)) if own else BGM_DIR
    f = (root / (rel.split("/", 1)[1] if own else rel)).resolve()
    return f if root.resolve() in f.parents and f.is_file() and f.suffix.lower() in BGM_EXT else None


def uploads(slug):
    """作品にアップロードした曲の一覧（bgm_library と同じ形）"""
    d = up_dir(slug)
    out = []
    for f in sorted(d.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True) if d.is_dir() else []:
        if f.suffix.lower() not in BGM_EXT or f.name.startswith("."):
            continue
        key = (str(f), f.stat().st_mtime_ns)
        if key not in _bgm_dur:
            try:
                _bgm_dur[key] = round(float(FF.probe(f).get("format", {}).get("duration") or 0), 1)
            except Exception:
                _bgm_dur[key] = 0
        out.append({"rel": UP_PREFIX + f.name, "mood": UP_MOOD, "title": f.stem, "author": "", "credit": "", "duration": _bgm_dur[key], "uploaded": True})
    return out


def add_upload(slug, name, data):
    """曲を作品の bgm/ に置く。返り値 rel。音の無いファイル・大きすぎるものは ValueError"""
    ext = Path(name or "").suffix.lower()
    if ext not in BGM_EXT:
        raise ValueError("MP3・M4A・WAV・OGG・FLAC・AAC の音楽ファイルを選んでください")
    if len(data) > UP_MAX_BYTES:
        raise ValueError(f"ファイルが大きすぎます（{UP_MAX_BYTES // 1024 // 1024} MB まで）")
    stem = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", Path(name).stem).strip(" .")[:80] or "music"
    d = up_dir(slug)
    d.mkdir(parents=True, exist_ok=True)
    dest, k = d / f"{stem}{ext}", 2
    while dest.exists():
        dest, k = d / f"{stem}_{k}{ext}", k + 1
    tmp = d / f".{os.getpid()}.{threading.get_ident()}{ext}"
    tmp.write_bytes(data)
    try:
        if not any(s.get("codec_type") == "audio" for s in FF.probe(tmp).get("streams", [])):
            raise ValueError("音の入っていないファイルです")
    except ValueError:
        tmp.unlink(missing_ok=True)
        raise
    except Exception:
        tmp.unlink(missing_ok=True)
        raise ValueError("音楽ファイルとして読めませんでした")
    tmp.replace(dest)
    return UP_PREFIX + dest.name


def delete_upload(pj, rel):
    """アップロードした曲を消す（どの話でも使っていないものだけ）"""
    if any((c or {}).get("rel") == rel for c in (pj.get("short_bgm") or {}).values()):
        raise ValueError("この曲は話の BGM に使っています。先に別の曲かなしにしてください")
    f = bgm_file(rel, pj["slug"]) if rel.startswith(UP_PREFIX) else None
    if not f:
        raise ValueError("その曲はありません")
    f.unlink()


def _auto_roles(pj, c, ep):
    """自動（ビートの区間ごとの曲）の設定から、ファイルのある役目だけの [(区間の最初のビートの id, 役目)]"""
    from . import music as M
    bs = M.beats_of(pj, ep)
    return [(bs[x["a"]].get("id"), x["role"]) for x in M.ranges(pj, ep, c.get("auto") or {}) if x["role"] == M.NONE or M.track_file(pj["slug"], x["role"])]


def bgm_of(pj, ep):
    """その話の BGM の設定（無ければ None）。project["short_bgm"] = {話の id: {rel, vol, loop}}。loop が無いのは繰り返す。
    自動＝{auto: {ranges: [{from, role}]}, vol}：ビートの区間ごとに作品のそろいの曲を当てる（music.py）"""
    ep = ep or _first_ep(pj)
    c = (pj.get("short_bgm") or {}).get(ep)
    if c and c.get("auto"):
        return c if any(r != "none" for _, r in _auto_roles(pj, c, ep)) else None
    return c if c and bgm_file(c.get("rel"), pj["slug"]) else None


def _tag(pj, r):
    """回 r の BGM の印（ファイル名に付ける。曲・音量が変わると別のファイルになる）"""
    c = bgm_of(pj, r.get("ep"))
    if c and c.get("auto"):                                               # 区間ごとの役目・曲のファイル・音量・混ぜ方の版
        from . import music as M
        mt = lambda ro: int(f.stat().st_mtime) if ro != M.NONE and (f := M.track_file(pj["slug"], ro)) else 0   # 曲のファイルの時刻（作り直し中で無い曲は 0）
        sig = "|".join(f"{t}={ro}:{mt(ro)}" for t, ro in _auto_roles(pj, c, r.get("ep") or _first_ep(pj)))
        return "_b" + hashlib.sha1(f"auto|{sig}|{c.get('vol') or 'mid'}|2".encode()).hexdigest()[:8]   # |2＝LUFS でそろえる版
    return "_b" + hashlib.sha1(f"{c['rel']}|{c.get('vol') or 'mid'}|3{'' if c.get('loop', True) else '|once'}".encode()).hexdigest()[:8] if c else ""   # |3＝混ぜ方の版（変えたら作り直す）。|once＝繰り返さない（繰り返すときは前と同じ印のまま）


def base_rel(pj, r):
    """回 r の元になる動画（BGM があれば BGM を入れた動画、無ければつないだ動画）の作品からの相対パス"""
    t = _tag(pj, r)
    return f"exports/round{r['n']}{t}.mp4" if t else r["file"]


def sub_rel(pj, r):
    return f"exports/round{r['n']}{_tag(pj, r)}_sub.mp4"


def make_bgm(slug, n):
    """回 n に、その話の BGM を入れた動画を作って返す（あれば作らない。BGM が無ければ元の動画）。映像はそのまま、音だけ混ぜる"""
    pj = P.load(slug)
    r = next((x for x in rounds(pj) if x["n"] == n), None)
    if not r:
        raise RuntimeError("この回がありません")
    src = P.PROJECTS_DIR / slug / r["file"]
    if not src.exists():
        raise RuntimeError("この回の動画が残っていません")
    c = bgm_of(pj, r.get("ep"))
    if not c:
        return src
    out = P.PROJECTS_DIR / slug / base_rel(pj, r)
    if out.exists() and out.stat().st_mtime >= max(src.stat().st_mtime, SYNC_SINCE):
        return out
    info = FF.probe(src)
    dur = float(info.get("format", {}).get("duration") or 0)
    has_a = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    if c.get("auto"):
        return _make_bgm_auto(pj, r, c, src, out, dur, has_a)
    bf = bgm_file(c["rel"], slug)
    vol = BGM_VOLS.get(c.get("vol") or "mid", -30.0) - _bgm_level(bf)   # 曲の大きさを揃えるための増減
    fade = min(2.0, dur / 4)
    loop = c.get("loop", True)                                            # 曲が動画より短いとき繰り返すか（繰り返さないと、曲が終わったあとは BGM なし）
    cut = loop or float(FF.probe(bf).get("format", {}).get("duration") or 0) > dur   # 動画の終わりで曲を切る → 消えていくように。曲が先に終わるときは曲の終わりのまま
    fc = [f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,volume={vol}dB,"
          f"afade=t=in:d=0.5" + (f",afade=t=out:st={max(0.0, dur - fade):.3f}:d={fade:.3f}" if cut else "") + f",apad=whole_dur={dur:.3f}[bg0]"]
    if has_a:
        fc += [f"[0:a]{FF.AUDIO_SYNC},aformat=sample_rates=48000:channel_layouts=stereo[v]",
               "[v][bg0]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]"]   # セリフの間も BGM は同じ大きさ（自動で小さくはしない）
    else:
        fc += ["[bg0]anull[a]"]
    tmp = out.with_name(f"{out.stem}.{os.getpid()}.{threading.get_ident()}.tmp.mp4")   # 同時に作っても混ざらない名前（画面の見回りと字幕の焼き込みが同時に呼ぶことがある）
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), *(["-stream_loop", "-1"] if loop else []), "-i", str(bf),
                    "-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-t", f"{dur:.3f}", "-movflags", "+faststart", str(tmp)], check=True, timeout=900, capture_output=True)
    tmp.replace(out)
    for old in out.parent.glob(f"round{n}_b*.mp4"):                       # 前に選んだ曲・音量の動画（字幕つき・速くしたものも）は消す（曲を変えるたびに増えないように）
        if not old.name.startswith(out.stem) and ".tmp." not in old.name:
            try:
                old.unlink()
            except OSError:
                pass
    return out


XFADE = 1.5                             # シーンの切れ目で前の曲と次の曲を重ねる秒数〔案〕


def _make_bgm_auto(pj, r, c, src, out, dur, has_a):
    """ビートの区間ごとに曲を変えて混ぜる（場面に合わせて自動で当てる）。
    区間＝music.segments（同じ役目が続く所は 1 曲を途切れさせない）。切れ目は XFADE 秒重ねて、前の曲は消え・次の曲は入ってくる。none の区間は音楽なし。
    曲の大きさは耳の聞こえ方の大きさ（LUFS）で BGM_VOLS＋LUFS_OFFSET にそろえる（1 曲を通すときは平均の強さのまま）。曲が区間より短ければ繰り返す"""
    from . import music as M
    slug = pj["slug"]
    segs = [s for s in M.segments(pj, r, c["auto"]) if s[2] != M.NONE and M.track_file(slug, s[2])]
    target = BGM_VOLS.get(c.get("vol") or "mid", -30.0)
    ins, fc, labs = ["-i", str(src)], [], []
    for k, (a, b, role) in enumerate(segs, 1):
        bf = M.track_file(slug, role)
        first, last = a <= 0.01, b >= dur - 0.05
        st = max(0.0, a - (0 if first else XFADE / 2))                   # 切れ目の前後に半分ずつ重ねる
        en = min(dur, b + (0 if last else XFADE / 2))
        ln = max(0.1, en - st)
        fin = 0.5 if first else min(XFADE, ln / 2)
        fout = min(2.0, ln / 4) if last else min(XFADE, ln / 2)
        ins += ["-stream_loop", "-1", "-i", str(bf)]
        fc.append(f"[{k}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{ln:.3f},asetpts=PTS-STARTPTS,volume={target + LUFS_OFFSET - _bgm_lufs(bf):.2f}dB,"
                  f"afade=t=in:d={fin:.3f},afade=t=out:st={max(0.0, ln - fout):.3f}:d={fout:.3f},adelay={int(st * 1000)}:all=1,apad=whole_dur={dur:.3f}[s{k}]")
        labs.append(f"[s{k}]")
    if labs:
        fc.append("".join(labs) + f"amix=inputs={len(labs)}:duration=longest:dropout_transition=0:normalize=0,atrim=0:{dur:.3f}[bg0]")
    else:
        fc.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[bg0]")
    if has_a:
        fc += [f"[0:a]{FF.AUDIO_SYNC},aformat=sample_rates=48000:channel_layouts=stereo[v]",
               "[v][bg0]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]"]
    else:
        fc += ["[bg0]anull[a]"]
    tmp = out.with_name(f"{out.stem}.{os.getpid()}.{threading.get_ident()}.tmp.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *ins, "-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{dur:.3f}", "-movflags", "+faststart", str(tmp)],
                   check=True, timeout=900, capture_output=True)
    tmp.replace(out)
    for old in out.parent.glob(f"round{r['n']}_b*.mp4"):                 # 前の曲・当て方の動画は消す
        if not old.name.startswith(out.stem) and ".tmp." not in old.name:
            try:
                old.unlink()
            except OSError:
                pass
    return out


def bgm(slug, n):
    """make_bgm を裏で始める。返り値：始めたら True"""
    key = (slug, n, "bgm")
    with _lock:
        if key in _working:
            return False
        _working[key] = time.time()

    def run():
        tag = ""
        try:
            pj = P.load(slug)
            r = next((x for x in rounds(pj) if x["n"] == n), None)
            tag = _tag(pj, r) if r else ""
            make_bgm(slug, n)
            print(f"[Shot] {slug}: 第 {n} 回に BGM を入れた", flush=True)
        except Exception as e:
            _bgm_err[(slug, n, tag)] = str(e)[:200]                       # 曲・音量ごと（変えたらもう一度試す）
            print(f"[Shot] {slug}: 第 {n} 回に BGM を入れられませんでした（{e}）", flush=True)
        finally:
            with _lock:
                _finish(key)
    threading.Thread(target=run, daemon=True, name=f"shot-bgm-{slug}-{n}").start()
    return True


SYNC_SINCE = 1792635508               # 音声を時刻にそろえる直し（FF.AUDIO_SYNC）より前に作った BGM 入り・いいね促し・終わりの画面の動画は作り直す（声が映像から遅れていた）


ENDCARD = Path(os.environ.get("MOTTO_ENDCARD") or Path(__file__).with_name("endcards") / "end.mp4")   # ダウンロードの最後に付ける画面（縦 1080×1920 の mp4。環境変数 MOTTO_ENDCARD で場所を指定。無ければ付けない）
_end_lock = threading.Lock()
_end_busy = {}


def endcard_on(pj):
    """この作品のダウンロードに終わりの画面を付けるか（画面の動画があれば既定で付ける。settings.short_endcard が False なら付けない）。
    横 16:9 の作品には付けない（終わりの画面は縦の動画で、横の動画に付けると左右が黒い帯になる）"""
    return ENDCARD.is_file() and (pj.get("settings") or {}).get("short_endcard") is not False and P.aspect_of(pj) == "9:16"


LIKE_SOUND = Path(__file__).with_name("endcards") / "heartbeat.wav"   # いいね促しの心臓の音（tools/make_sounds.py で合成）
LIKE_TEXT = "続きが気になったら\n画面を[2回タップ]して\nいいねで応援してね"   # いいねのやり方（2 回タップ）をはっきり書き、[ ] の所を黄色・大きく強調する（likecard.EMPH）。TikTok の規約（いいねを強いる・見返りの言い方は「おすすめ」に載らない）に当たらないよう、押すと何かが見られるとは書かない
LIKE_SECONDS, LIKE_RECAP, LIKE_AT = 4.0, 10.0, 0.65                    # 既定：4 秒・直前 10 秒・全体の 65% あたり
LIKE_SINCE = 1793004302                                                 # これより前に作ったいいね促しの動画は作り直す（作り・文言を変えたら今の時刻にする）


def like_on(pj):
    """この作品のダウンロードに、途中でいいねを促すカットを入れるか（既定は入れない）"""
    return LIKE_SOUND.exists() and bool((pj.get("settings") or {}).get("short_like")) and P.aspect_of(pj) == "9:16"   # 横 16:9 の作品には入れない（いいね促しは縦 1080×1920 の画で、2 回タップは縦のアプリの操作）


def dl_url(pj, rel, name):
    """保存用の URL。終わりの画面・いいね促しを付けるなら付けた版を返す受け口（プレビュー・公開先に上げる動画には付けない）"""
    q = f"path={urllib.parse.quote(rel)}&name={urllib.parse.quote(name)}"
    return f"/api/project/{pj['slug']}/short_dl?{q}" if (endcard_on(pj) or like_on(pj) or cutin_on(pj)) else f"/api/file?path={pj['slug']}/{rel}&name={urllib.parse.quote(name)}"


CUTIN_SOUND = Path(__file__).with_name("endcards") / "cutin_fon.wav"   # カットインの効果音「ふぉん！」（風を切る音＋低い胴の鳴り。tools/make_cutin_sound.py で合成）
CUTIN_SEC = 1.0                                                      # カットインの長さ
CUTIN_ZOOM, CUTIN_FLASH, CUTIN_GLINT = 0.06, 0.07, (0.12, 0.55)      # ゆっくり寄る量（1 秒で 6%）・白く光って入る速さ（秒）・光が横切る時間（秒）
CUTIN_SINCE = 1794465375                                              # これより前に作ったカットイン入りの動画は作り直す（作り・音を変えたら今の時刻にする）


def cutin_pick(pj, ep_id):
    """話 ep_id のカットインに選んだ 1 コマ {n, path, off}（settings.short_cutin[話]）。選んでいない・元の動画が無いなら None"""
    pk = ((pj.get("settings") or {}).get("short_cutin") or {}).get(ep_id)
    if not pk or not pk.get("path") or not (P.PROJECTS_DIR / pj["slug"] / pk["path"]).exists():
        return None
    return pk


CUTIN_OWN = "cutin_sound.wav"                                        # 作品ごとのカットインの音（projects/<slug>/cutin_sound.wav。あればこちらを使う。作品の主題と同じ楽器の決めの和音などにできる）


def cutin_sound(slug):
    """この作品のカットインの音：作品の音（cutin_sound.wav）があればそれ、無ければ既定の「ふぉん！」"""
    own = P.PROJECTS_DIR / slug / CUTIN_OWN
    return own if own.exists() else CUTIN_SOUND


def set_cutin_sound(slug, src):
    """作品のカットインの音を置く（src の音を 48 kHz・ステレオの wav にして projects/<slug>/cutin_sound.wav へ。頭から CUTIN_SEC 秒だけ、終わりは 0.2 秒で消す）。src が None なら外して既定の音に戻す"""
    P.load(slug)                                                        # 作品があるか
    own = P.PROJECTS_DIR / slug / CUTIN_OWN
    if src is None:
        own.unlink(missing_ok=True)
        return None
    tmp = own.with_name(own.stem + ".tmp.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-t", f"{CUTIN_SEC:.3f}", "-af", f"afade=t=out:st={CUTIN_SEC - 0.2:.3f}:d=0.2,aresample=48000",
                    "-ac", "2", "-c:a", "pcm_s16le", str(tmp)], check=True, timeout=60, capture_output=True)
    tmp.replace(own)
    return own


def cutin_on(pj):
    """どこかの話でカットインを選んでいるか（保存の URL を作り直しの受け口にするかの判定）"""
    return cutin_sound(pj["slug"]).exists() and any(cutin_pick(pj, e["id"]) for e in pj.get("episodes") or [])


def _ease_out(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3                                          # ゆっくり止まる


def _cutin_frames(frame_png, w, h, n):
    """選んだ 1 コマから、白く光って入り → ゆっくり寄り → 光が斜めに横切る n コマ（rgb24 のバイト列）を順に返す。文字は入れない（テロップを使わない決まり）"""
    from PIL import Image
    im = Image.open(frame_png).convert("RGB")
    k = max(w / im.width, h / im.height)                             # 画面いっぱいに（はみ出す所は切る）
    im = im.resize((max(w, round(im.width * k)), max(h, round(im.height * k))), Image.LANCZOS)
    l, t = (im.width - w) // 2, (im.height - h) // 2
    im = im.crop((l, t, l + w, t + h))
    bw = max(8, w // 6)                                              # 光の帯の幅
    prof = Image.new("L", (bw * 2, 1))
    prof.putdata([int(150 * max(0.0, 1 - abs(x - bw) / bw) ** 2) for x in range(bw * 2)])   # 中央が明るく、端に向かって消える
    band = prof.resize((bw * 2, h * 2)).rotate(-20, expand=True, resample=Image.BILINEAR)   # 少し斜めの帯
    white = Image.new("RGB", (w, h), (255, 255, 255))
    for i in range(n):
        tt = i / n * CUTIN_SEC
        z = 1 + CUTIN_ZOOM * _ease_out(tt / CUTIN_SEC)
        cw, ch = w / z, h / z
        fr = im.resize((w, h), Image.BILINEAR, box=((w - cw) / 2, (h - ch) / 2, (w + cw) / 2, (h + ch) / 2))
        g0, g1 = CUTIN_GLINT
        if g0 <= tt <= g1:                                           # 光が左から右へ横切る
            x = int(-band.width + (w + band.width) * _ease_out((tt - g0) / (g1 - g0)))
            y = (h - band.height) // 2
            fr.paste((255, 255, 255), (x, y, x + band.width, y + band.height), band)   # 帯の形で白を重ねる
        a = 0.9 * math.exp(-tt / CUTIN_FLASH)                        # 頭で白く光って、すぐ引く
        if a > 0.01:
            fr = Image.blend(fr, white, a)
        yield fr.tobytes()


def with_cutin(slug, rel, ep_id):
    """exports/ の動画 rel の最後に、話 ep_id で選んだ 1 コマのカットイン（約 1 秒・ふぉん！の音）を付けた exports/<名前>_cut<印>.mp4 を作って、その rel を返す（あれば作らない）。
    選んでいない話はそのまま rel を返す。大きさ・コマ数は元の動画に合わせる"""
    pj = P.load(slug)
    pk = cutin_pick(pj, ep_id)
    snd = cutin_sound(slug)
    if not pk or not snd.exists():
        return rel
    base = P.PROJECTS_DIR / slug
    src = (base / rel).resolve()
    if not rel.startswith("exports/") or not rel.endswith(".mp4") or base.resolve() not in src.parents or not src.exists():
        raise RuntimeError("この動画はありません")
    clip = base / pk["path"]
    mark = hashlib.sha1(f"{pk['path']}|{float(pk.get('off') or 0):.2f}|{snd.name}".encode("utf-8")).hexdigest()[:8]   # 選んだコマ・音（作品の音か既定か）が変われば別の名前＝作り直し
    out = src.with_name(src.stem + f"_cut{mark}.mp4")
    with _end_lock:
        lk = _end_busy.setdefault(str(out), threading.Lock())
    with lk:                                                            # 同じ動画を同時に 2 回作らない
        if out.exists() and out.stat().st_mtime >= max(src.stat().st_mtime, clip.stat().st_mtime, snd.stat().st_mtime, CUTIN_SINCE, SYNC_SINCE):
            return str(out.relative_to(base))
        st = FF.probe(src).get("streams", [])
        vs = next((s for s in st if s.get("codec_type") == "video"), {})
        if not any(s.get("codec_type") == "audio" for s in st):
            raise RuntimeError("音の無い動画には付けられません")
        w, h = int(vs.get("width") or 720) // 2 * 2, int(vs.get("height") or 1280) // 2 * 2
        fps = vs.get("r_frame_rate") or "24"
        try:
            a, b = (fps.split("/") + ["1"])[:2]
            fpsf = float(a) / float(b or 1)
        except (ValueError, ZeroDivisionError):
            fps, fpsf = "24", 24.0
        n = max(1, int(round(CUTIN_SEC * fpsf)))
        off = max(0.0, min(float(pk.get("off") or 0), float(FF.duration(clip) or 0) - 0.05))   # 元のビートの動画（字幕の無い動画）から 1 コマ
        png = out.with_name(out.stem + ".frame.png")
        card = out.with_name(out.stem + ".card.mp4")
        tmp = out.with_name(out.stem + ".tmp.mp4")
        try:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{off:.3f}", "-i", str(clip), "-frames:v", "1", str(png)], check=True, timeout=120, capture_output=True)
            enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", fps, "-i", "pipe:0",
                                    "-i", str(snd), "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                                    "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k", "-t", f"{n / fpsf:.3f}", str(card)],
                                   stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            for fr in _cutin_frames(png, w, h, n):
                enc.stdin.write(fr)
            enc.stdin.close()
            if enc.wait(timeout=300) != 0:
                raise RuntimeError("カットインを作れませんでした：" + enc.stderr.read().decode("utf-8", "replace")[-200:])
            fc = (f"[0:v]fps={fps},format=yuv420p,setsar=1[v0];[1:v]fps={fps},format=yuv420p,setsar=1[v1];"
                  f"[0:a]{FF.AUDIO_SYNC},aresample=48000,aformat=channel_layouts=stereo[a0];[1:a]apad,atrim=0:{n / fpsf:.3f},aresample=48000,aformat=channel_layouts=stereo[a1];"
                  "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-i", str(card), "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)],
                           check=True, timeout=900, capture_output=True)
            tmp.replace(out)
        finally:
            for f in (png, card, tmp):
                f.unlink(missing_ok=True)
        for old in src.parent.glob(src.stem + "_cut*.mp4"):              # 前に選んだコマで作った版は消す（選び直すたびに増えないように）
            if old != out and re.fullmatch(re.escape(src.stem) + r"_cut[0-9a-f]{8}", old.stem):
                old.unlink(missing_ok=True)
        print(f"[Shot] {slug}: 最後にカットインを付けた（{out.name}）", flush=True)
        return str(out.relative_to(base))


def finalize(slug, rel):
    """保存する動画：いいね促しを途中に入れ（入れる設定なら）、最後にその話のカットイン（選んでいれば）、さらに最後に終わりの画面（ENDCARD）を付ける（付ける設定なら）。返り値は作った動画の rel"""
    pj = P.load(slug)
    out = rel
    if like_on(pj):
        out = with_like(slug, out)
    if cutin_on(pj):
        rd = _round_of(pj, rel)                                         # この動画の話（回の記録から）
        out = with_cutin(slug, out, (rd or {}).get("ep") or _first_ep(pj))
    if endcard_on(pj):
        out = with_end(slug, out)
    return out


def _round_of(pj, rel):
    """exports/ の動画 rel がどの回のものか（つないだ動画そのもの、または round<n>…＝BGM・字幕・速さを変えた版）"""
    name = Path(rel).name
    return next((r for r in rounds(pj) if r.get("file") == rel or re.match(rf"round{r['n']}(?!\d)", name)), None)


def _snap_cut(src, t, win=0.4):
    """t の前後 win 秒で画が一番大きく変わるコマ（ビートの継ぎ目）の時刻。はっきりした変わり目が無ければ t のまま。
    計算した切れ目は、つなぐときにビートごとにコマ単位へ丸まる分だけ実際の継ぎ目からずれる（14 ビートで約 0.1 秒）ので合わせる"""
    s = max(0.0, t - win)
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", f"{s:.3f}", "-t", f"{2 * win:.3f}", "-i", str(src), "-an",
                            "-vf", "select='gte(scene,0)',metadata=print", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
        best, at, pts = 0.0, None, None
        for ln in r.stderr.splitlines():
            m = re.search(r"pts_time:([0-9.]+)", ln)
            if m:
                pts = float(m.group(1))
            m = re.search(r"lavfi\.scene_score=([0-9.]+)", ln)
            if m and pts is not None and float(m.group(1)) > best:
                best, at = float(m.group(1)), pts
        return s + at if at is not None and best >= 0.2 else t
    except Exception:
        return t


def like_bounds(pj, ep_id, files=None, exact=False):
    """話 ep_id をつないだ動画の中の、ビートの切れ目 [(ビート番号 n, そのビートの終わりの秒)] と全体の秒数。最後のビートの後ろは切れ目に入れない。
    files（回の short_rounds[].files）を渡すとその回に使ったクリップで、無ければ今選んでいる版で数える。
    exact＝True なら終わりの余りを切った長さを計算する（保存のとき）。False なら記録（versions[].keep）か元の長さ（画面用。速い）"""
    base = P.PROJECTS_DIR / pj["slug"]
    cs = [c for c in pj.get("cuts") or [] if c.get("episode") == ep_id]
    if files:
        byp = {v["path"]: (c, v) for c in cs for v in c["video"].get("versions") or [] if v.get("path")}
        used = [byp[f] for f in files if f in byp]
    else:
        used = [(c, P.selected_version(c, "video")) for c in cs if not c.get("skip_export")]   # 人の審査で削ったビートは 1 本に入らない
    t, out = 0.0, []
    for c, v in used:
        src = base / v["path"] if v and v.get("path") else None
        if not src or not src.exists():
            continue
        d = keep_seconds(pj, c, src) if exact else float(v.get("keep") or v.get("duration") or c.get("seconds") or 0)
        t += float(d or 0)
        out.append((c["n"], round(t, 3)))
    return out[:-1], round(t, 3)


def like_after(pj, ep_id, bounds, total, picked=True):
    """いいね促しを入れる切れ目（このビートのあと）：画面で選んだもの（settings.short_like_after[話]）か、全体の 65% に一番近い切れ目（picked=False なら必ずこちら）"""
    if not bounds:
        return None
    pick = ((pj.get("settings") or {}).get("short_like_after") or {}).get(ep_id) if picked else None
    if pick and any(n == pick for n, _ in bounds):
        return pick
    return min(bounds, key=lambda b: abs(b[1] - total * LIKE_AT))[0]


def with_like(slug, rel):
    """exports/ の動画 rel のビートの切れ目（like_after：画面で選んだ所か、全体の 65% に一番近い所）に、直前 10 秒を白黒で早回しにした背景に
    ハートを 2 回タップする 4 秒のカット（likecard）を入れた exports/<名前>_like<ビート番号>.mp4 を作って、その rel を返す（あれば作らない）"""
    from . import likecard
    base = P.PROJECTS_DIR / slug
    src = (base / rel).resolve()
    if not rel.startswith("exports/") or not rel.endswith(".mp4") or base.resolve() not in src.parents or not src.exists():
        raise RuntimeError("この動画はありません")
    with _end_lock:
        lk = _end_busy.setdefault(str(src) + ":like", threading.Lock())
    with lk:
        dur = float(FF.duration(src) or 0)
        if dur < 8:
            raise RuntimeError("短すぎる動画には入れません")
        pj = P.load(slug)
        rd = _round_of(pj, rel)                                         # この動画の回（とその話・使ったクリップ）
        ep_id = (rd or {}).get("ep") or _first_ep(pj)
        if rd:                                                          # 回の動画と同じ並べ方で切れ目を数える（字幕と同じ）
            tl = round_timeline(pj, rd); acc = 0.0; bounds = []
            for src_, cut_, keep_ in tl:
                acc += keep_
                if cut_ is not None:
                    bounds.append((cut_["n"], round(acc, 3)))
            bounds, total = bounds[:-1], round(acc, 3)
        else:
            bounds, total = like_bounds(pj, ep_id, None, exact=True)
        n = like_after(pj, ep_id, bounds, total)
        if n is None:
            raise RuntimeError("ビートの切れ目がありません")
        t = _snap_cut(src, next(b for k, b in bounds if k == n) * (dur / total if total else 1))   # 速さを変えた版（1.25 倍など）は同じ割合で縮める
        out = src.with_name(src.stem + f"_like{n}.mp4")
        if out.exists() and out.stat().st_mtime >= max(src.stat().st_mtime, LIKE_SOUND.stat().st_mtime, Path(likecard.__file__).stat().st_mtime, SYNC_SINCE, LIKE_SINCE):
            return str(out.relative_to(base))
        recap = min(LIKE_RECAP, t)
        clean = base / rd["file"] if rd and (base / rd["file"]).exists() else src   # 回想は字幕の無い動画（回のつないだ動画）から切り出す（回想には字幕を付けない）
        k = float(FF.duration(clean) or dur) / dur if clean != src else 1.0          # 速さを変えた版は、元の速さの動画の同じ所（時刻は同じ割合で伸ばす）
        bg = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{(t - recap) * k:.3f}", "-t", f"{recap * k:.3f}", "-i", str(clean),
              "-filter_complex", f"[0:v]setpts=PTS-STARTPTS,setpts=PTS*{LIKE_SECONDS / (recap * k):.5f},fps={likecard.FPS},"
                                 f"scale={likecard.W}:{likecard.H}:force_original_aspect_ratio=increase,crop={likecard.W}:{likecard.H},"
                                 "hue=s=0,eq=brightness=-0.05:contrast=1.10,tpad=stop_mode=clone:stop_duration=1,format=rgb24[v]",
              "-map", "[v]", "-frames:v", str(int(round(LIKE_SECONDS * likecard.FPS))), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        card = out.with_name(out.stem + ".card.mp4")
        likecard.render(card, bg, LIKE_TEXT, seconds=LIKE_SECONDS, sound=LIKE_SOUND, pop=None)
        st = FF.probe(src).get("streams", [])
        vs = next((s for s in st if s.get("codec_type") == "video"), {})
        w, h = int(vs.get("width") or 720) // 2 * 2, int(vs.get("height") or 1280) // 2 * 2
        fps = vs.get("r_frame_rate") or "24"
        if not any(s.get("codec_type") == "audio" for s in st):
            raise RuntimeError("音の無い動画には入れられません")
        norm_v = f"fps={fps},format=yuv420p,setsar=1"
        norm_a = "aresample=48000,aformat=channel_layouts=stereo"
        fc = (f"[0:v]trim=0:{t:.3f},setpts=PTS-STARTPTS,{norm_v}[v0];[0:a]{FF.AUDIO_SYNC},atrim=0:{t:.3f},asetpts=PTS-STARTPTS,{norm_a}[a0];"
              f"[1:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,{norm_v}[v1];[1:a]{norm_a}[a1];"
              f"[0:v]trim=start={t:.3f},setpts=PTS-STARTPTS,{norm_v}[v2];[0:a]{FF.AUDIO_SYNC},atrim=start={t:.3f},asetpts=PTS-STARTPTS,{norm_a}[a2];"
              "[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[v][a]")
        tmp = out.with_name(out.stem + ".tmp.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-i", str(card), "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)],
                       check=True, timeout=900, capture_output=True)
        tmp.replace(out)
        card.unlink(missing_ok=True)
        print(f"[Shot] {slug}: いいね促しを {t:.1f} 秒に入れた（{out.name}）", flush=True)
        return str(out.relative_to(base))


def with_end(slug, rel):
    """exports/ の動画 rel の最後に終わりの画面（ENDCARD）を付けた exports/<名前>_end.mp4 を作って、その rel を返す（あれば作らない）。
    大きさ・コマ数は元の動画に合わせる（終わりの画面を縮める）。約 10 秒（2 分の動画）"""
    base = P.PROJECTS_DIR / slug
    src = (base / rel).resolve()
    if not rel.startswith("exports/") or not rel.endswith(".mp4") or base.resolve() not in src.parents or not src.exists():
        raise RuntimeError("この動画はありません")
    out = src.with_name(src.stem + "_end.mp4")
    with _end_lock:
        lk = _end_busy.setdefault(str(out), threading.Lock())
    with lk:                                                            # 同じ動画を同時に 2 回作らない
        if out.exists() and out.stat().st_mtime >= max(src.stat().st_mtime, ENDCARD.stat().st_mtime, SYNC_SINCE):
            return str(out.relative_to(base))
        st = FF.probe(src).get("streams", [])
        vs = next((s for s in st if s.get("codec_type") == "video"), {})
        w, h = int(vs.get("width") or 720) // 2 * 2, int(vs.get("height") or 1280) // 2 * 2
        fps = vs.get("r_frame_rate") or "24"
        has_a = any(s.get("codec_type") == "audio" for s in st)
        fc = (f"[0:v]fps={fps},format=yuv420p,setsar=1[v0];"
              f"[1:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps},format=yuv420p,setsar=1[v1];"
              f"[0:a]{FF.AUDIO_SYNC},aresample=48000,aformat=channel_layouts=stereo[a0];[1:a]aresample=48000,aformat=channel_layouts=stereo[a1];"
              "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
        if not has_a:
            raise RuntimeError("音の無い動画には付けられません")
        tmp = out.with_name(out.stem + ".tmp.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-i", str(ENDCARD), "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)],
                       check=True, timeout=900, capture_output=True)
        tmp.replace(out)
        return str(out.relative_to(base))




VTT_LH = 5.55                         # 画面の再生の字幕 1 行の箱の高さ（動画の高さの %。字の大きさ 11%＝1.4em のとき。字は動画の高さに比例する。Chrome で実測：2 行で 11.1%）


def _vtt_top(st, text):
    """画面の再生（VTT）の字幕の line の値（%）。Chrome は line:N% の所に字幕の箱の上から N% の点を合わせる（箱の上端＝N%×(高さ−箱の高さ)。実測：
    2 行の字幕で line 30 → 字の上端 27.9%、line 67 → 60.8%）。line の揃え（line:N%,center）は使えない。
    塊の中心が焼き込みと同じ高さ（st["pos"]%）に来るように、行の数から箱の高さを出して逆算する"""
    box = max(1, text.count("\n") + 1) * VTT_LH * st["size"] / 11
    return max(0, min(100, round((st["pos"] - box / 2) / (1 - box / 100), 1)))


def _name_cols(w, h, size, name, say):
    """人物の紹介を左上に縦書きで置く列 [(列の中心 x, 上端 y, 字の大きさ, 字の並び, 元の文)]。名前が右、ひと言はその左（縦書きは右の列から読む）で、まとまりの左端を幅の NAME_EDGE に。
    1 列が高さの NAME_COL に入らない長い文は字を小さくする。焼き込み（write_ass）と画面の再生（_write_vtt）が同じ置き方を使う"""
    cols, right = [], 0.0
    for txt, fs in ((name, size * NAME_FS), (say, size * NAME_SUB)):
        chars = list((txt or "").strip().translate(VERT))
        if not chars:
            continue
        fs = min(fs, h * NAME_COL / (len(chars) * NAME_STEP))
        cw = fs * NAME_STEP                                            # 列の幅＝字 1 つ分
        cols.append((right - cw / 2, h * NAME_TOP, fs, chars, txt.strip()))
        right -= cw + size * 0.2                                       # 列の間は字幕の字の 0.2 倍
    left = min((x - fs * NAME_STEP / 2 for x, _t, fs, *_r in cols), default=0.0)
    return [(x - left + w * NAME_EDGE, t, fs, *r) for x, t, fs, *r in cols]   # 右から並べた列を、左端が幅の NAME_EDGE に来るようにずらす


def _name_px(st, w, h):
    """人物の紹介の基準の字の大きさ（px。ASS の字の大きさ）。縦は st["name_size"]（11%）、横は字幕と同じ"""
    ns = st.get("name_size", st["size"])
    return w * ns / 100 if st.get("tall", True) else h * 0.095 * ns / 11


def name_layout(st, names):
    """画面の再生で人物の紹介を動画の上に重ねて描くための位置 [{a, b, cols: [{x, top, fs, step, chars}]}]（x・top は動画の幅・高さに対する割合、fs（ASS の字の大きさ）・step（字の送り）は高さに対する割合）。
    置き方は焼き込みと同じ _name_cols（VTT の字幕では出方の効果を付けられないため）"""
    w, h = (1080, 1920) if st.get("tall", True) else (1920, 1080)
    size = _name_px(st, w, h)                                       # write_ass と同じ字の大きさ
    return [{"a": a, "b": b, "cols": [{"x": round(x / w, 4), "top": round(top / h, 4), "fs": round(fs / h, 5), "step": round(fs * NAME_STEP / h, 5), "chars": chars}
                                     for x, top, fs, chars, _raw in _name_cols(w, h, size, m, s2)]} for a, b, m, s2 in names or ()]


def _write_vtt(path: Path, cues, cards, st, names=()):
    """画面の再生用の VTT。幅（size）は付けない（Chrome で左に寄った）。行はこちらで区切ってあるので幅は要らない。位置は左右の中央・高さは _vtt_top。
    cards＝時間の文字（画面の中央。上端を高さの CARD_VTT%）、names＝人物の紹介 [(start, end, 名前, ひと言)]：左上に縦書き（_name_cols と同じ列の位置）。
    字幕の縦書きの指定（vertical:lr。line＝列の左端・position＝上端）で出す：1 字ずつ改行すると字の間が行の高さぶん空いた（Chrome で確かめた）。
    名前は <c.nm>・ひと言は <c.say> で字を小さく＝index.html の video::cue(.nm)・(.say)"""
    rows = sorted([(a, b, text, f"line:{_vtt_top(st, text):g}% align:center", "") for a, b, text in cues]
                  + [(a, b, text, f"line:{CARD_VTT:g}% align:center", f"card{i}\n") for i, (a, b, text) in enumerate(cards or (), 1)])   # 時間の文字には id（card1…）を付ける（画面で見た目を試すとき動かさない）
    w, h = (1080, 1920) if st.get("tall", True) else (1920, 1080)
    size = _name_px(st, w, h)                                       # write_ass と同じ字の大きさ
    for i, (a, b, m, s2) in enumerate(names or (), 1):
        for k, (x, top, fs, _chars, raw) in enumerate(_name_cols(w, h, size, m, s2)):
            cls = "say" if k and s2 else "nm"
            rows.append((a, b, f"<c.{cls}>{raw}</c>", f"vertical:lr line:{(x - fs * NAME_STEP / 2) / w * 100:.1f}% position:{top / h * 100:g}% align:start", f"name{i}{'s' if k else ''}\n"))   # 伸ばす棒・かっこはブラウザが縦の形にする。人物の紹介の id は name1…（名前）・name1s…（ひと言）。画面で見た目を試すとき動かさない
    rows.sort(key=lambda r: (r[0], r[1]))
    path.write_text("WEBVTT\n\n" + "".join(f"{cid}{_fmt(a, '.')} --> {_fmt(b, '.')} {pos}\n{text}\n\n" for a, b, text, pos, cid in rows), encoding="utf-8")


def _write_files(vtt: Path, srt: Path, cues, cards, st, names=()):
    """回の字幕ファイル（画面の再生の VTT・焼き込みの元の SRT）を書く。返り値：SRT の中身が変わったか（変われば焼き込みは作り直し）"""
    _write_vtt(vtt, cues, cards, st, names)
    body = "".join(f"{i}\n{_fmt(a, ',')} --> {_fmt(b, ',')}\n{text}\n\n" for i, (a, b, text) in enumerate(cues, 1))
    old = srt.read_text(encoding="utf-8") if srt.exists() else None
    if old != body:
        srt.write_text(body, encoding="utf-8")
    return old != body


def restyle(slug, n, fmt_old=False):
    """回 n の字幕を、作品の今の見た目（sub_style の 1 行の文字数・高さ・大きさ）で書き直す（文と時刻はそのまま。聞き取りはやり直さない）。
    字幕の元（round<n>.src.json）があればそこから組み直す。無い古い回は最初の SRT（round<n>.orig.srt）の行を 1 つに戻して並べ直す（文字数が既定と違うとき・作り方の版が古いときだけ）。
    fmt_old＝作り方の版が古い回（聞き取りからの作り直しが終わるまで、今の文字数で並べ直したものを見せる）。返り値：更新後の回"""
    base = P.PROJECTS_DIR / slug
    pj = P.load(slug)
    r = next((x for x in rounds(pj) if x["n"] == n), None)
    if not r or not r.get("srt") or not r.get("vtt") or not (base / r["srt"]).exists():
        return None
    st = sub_style(pj)
    vtt, srt = base / r["vtt"], base / r["srt"]
    srcf = base / "exports" / f"round{n}.src.json"
    if srcf.exists() and not fmt_old:
        cues = _compose(json.loads(srcf.read_text(encoding="utf-8")), st["maxc"], st["lines"])
    else:
        orig = srt.with_name(f"round{n}.orig.srt")                    # 字幕の元の無い回：最初の SRT を残し、いつもそこから並べ直す（並べ直した物を並べ直すと、細かく分けた字幕が戻らない）
        if not orig.exists():
            orig.write_text(srt.read_text(encoding="utf-8"), encoding="utf-8")
        cues = _parse_srt(orig)
        if r.get("fmt") != FMT or st["maxc"] != MAXC or st["lines"] != 2:   # 最初の SRT は 1 行 MAXC 文字・2 行まで（作り方の版が今のものなら）。そのままなら改行も最初のまま
            cues = layout([(a, b, t.replace("\n", "")) for a, b, t in cues], st["maxc"], st["lines"])   # 行を 1 つに戻してから分け直す
    _write_files(vtt, srt, cues, r.get("time_cards") or [], st, r.get("name_cards") or [])
    out = {}
    def f(p2):
        for x in p2.get("short_rounds") or []:
            if x["n"] == n:
                x.update(cues=len(cues), maxc=st["maxc"], style_key=style_key(st))
                if fmt_old:
                    x.update(layout_fmt=FMT, sub_file=None)                 # 並べ直しだけ済み（fmt は聞き取りからの作り直しが終わったら上がる）。古い焼き込みは外す
                out.update(x)
    P.update_fresh(slug, f)
    return out or None


def _parse_srt(path: Path):
    """SRT → [(start, end, text)]"""
    out = []
    for block in path.read_text(encoding="utf-8").strip().split("\n\n"):
        ls = [x for x in block.split("\n") if x.strip()]
        if len(ls) < 3 or "-->" not in ls[1]:
            continue
        a, b = [x.strip() for x in ls[1].split("-->")]
        out.append((_sec(a), _sec(b), "\n".join(ls[2:])))
    return out


def _sec(s):
    h, m, rest = s.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def _ass_time(t):
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


_PUNCT = "、。？！…"
_CLOSE = "」』）"
_PARTS = ("から", "まで", "だけ", "って", "ので", "けど", "は", "が", "を", "に", "へ", "で", "と", "も", "ね", "よ", "の")   # この助詞の後ろが文節の切れ目
_PART1 = "はがをにへでともねよの"
_FINAL_YO_NE = ("だよ", "わよ", "のよ", "すよ", "てよ", "いよ", "だね", "わね", "のね", "すね", "てね", "でね", "いね", "るよ", "るね", "たよ", "たね", "うよ", "うね")   # 終助詞の「よ」「ね」らしい形（この後ろでは塊を切ってよい）。「ぞよ」は外した（「どうぞよ／ろしく」と切ってしまう）
_NOT_AFTER = {"で": "すし", "の": "で", "と": "きこ", "ら": "せなれずさ", "も": "らりれ", "が": "ら"}   # 「です・でしょ」「ので」「とき・ところ」「預から／せて」「分から／ない」「もら／う」「つも／り」「なが／ら」は助詞ではないので切らない
_NO_HEAD = "んっぁぃぅぇぉゃゅょーてたうるす"                              # 言葉の頭にならない字（「待っ／て」「つなが／って」「させよ／う」は助詞の後ろではない）
_KOSOADO = ("この", "その", "あの", "どの")                                  # 「この辺り」の「の」は助詞ではない


def chunks_ja(text):
    """日本語を意味の切れ目（句読点・助詞の後ろ）で塊に分ける。形態素解析は使わない（依存を増やさない）ので目安だが、文の途中で切るより読める"""
    out, cur, i = [], "", 0
    text = text.replace("\n", "")
    while i < len(text):
        ch = text[i]
        cur += ch
        if ch in _PUNCT:
            while i + 1 < len(text) and (text[i + 1] in _CLOSE + "。？！、" or (text[i + 1] == "…" and text[i] == "…")):   # 「。」」「？！」「……」のように続く記号は同じ塊に（文の終わりの後の「……」は次の文の頭）
                i += 1
                cur += text[i]
            out.append(cur)
            cur = ""
        elif (i + 1 < len(text) and text[i + 1] not in _PUNCT + _CLOSE and text[i + 1] not in _PART1 and len(cur) >= 2
              and any(cur.endswith(p) for p in _PARTS) and text[i + 1] not in _NOT_AFTER.get(ch, "") and cur not in _KOSOADO
              and text[i + 1] not in _NO_HEAD
              and not (ch in "てで" and text[i + 1:].startswith(_AUX_AFTER_TE))   # 「習って／います」「手伝って／もらう」は割らない（_best_cut と同じ決まり）
              and not (ch in "よね" and not cur.endswith(_FINAL_YO_NE))):   # 文の途中の「よ」「ね」は言葉の頭のことが多い（よかった・よい・よう・寝る）。終助詞らしい形（だよ・のね…）のときだけ切る（「すればよ／かった」「真っ直でよ／い」）
            out.append(cur)                                               # 助詞の後ろで切る（「には」「とは」のように助詞が続くときは続きを待つ）
            cur = ""
        i += 1
    if cur:
        out.append(cur)
    return [c for c in out if c.strip()]


def _w(s):
    """字幕に出したときの文字数（読点は空白 1 文字に、行の終わりの句読点は消える。disp_line）"""
    return len(disp_line(s))


def _strength(chunk):
    """塊の後ろで区切ったときの切れのよさ（大きいほど意味が切れる）"""
    if chunk[-1] in "。？！":
        return 5
    if chunk[-1] in "、…" or chunk[-1] in _CLOSE:
        return 3
    if chunk.endswith(("から", "ので", "けど", "って", "は", "が", "を", "も")):
        return 2
    if chunk.endswith(("に", "へ", "で", "と", "ね", "よ", "まで")):
        return 1.5
    if chunk.endswith("の"):
        return 0.5                                                    # 「お孫さんの／事故」は名詞のかたまりを割るので弱い
    return 1


def _cut_long(c, maxc):
    """1 行に入らない長い塊を、言葉の切れ目らしい所で分ける（「相談して／いきませんか」「て」の後ろ＞かな→漢字の境目）。文字数だけで切らない"""
    if _w(c) <= maxc:
        return [c]
    best = _best_cut(c, maxc)
    if best is None:
        return [c[:maxc], c[maxc:]]
    return _cut_long(best[2], maxc) + _cut_long(best[3], maxc)


_ADVERBS = ("みんな", "もう", "まだ", "すぐ", "ちょっと", "きっと", "やっぱり", "とても", "どうか", "もっと", "ずっと", "いつも", "やはり", "たぶん", "どうして", "なぜ", "いくら")   # この言葉の後ろは切ってよい（「みんな／つぶれてる」）


def _best_cut(c, maxc):
    """塊 c をいちばん言葉の切れ目らしい所で 2 つに分ける → (悪さ, 切れ目の点数, 前, 後)。候補が無ければ None"""
    best = None
    for j in range(2, len(c) - 1):
        a, b = c[:j], c[j:]
        p, n = a[-1], b[0]
        score = 0
        if b.startswith(("ください", "そう", "よう", "みたい", "らしい", "くらい", "ぐらい")) and p != "の":
            score = 3.5                                               # 「見てて／ください」「多い／そうなんです」「二十歳／くらい」（「貴様の／ような」は切らない）
        elif a.endswith(_ADVERBS) and _HIRA(n):
            score = 2                                                 # 副詞の後ろ（「みんな／つぶれてる」）
        elif b.startswith("なさ"):
            score = 1.5                                               # 「お許し／なさいまし」「お上げ／なさる」
        elif b.startswith(("さい", "ません", "ます", "まし", "たい")):
            score = -2                                                # 言葉の続き（「お許しな／さい」「行き／ます」）
        elif p in _CLOSE:
            score = 3                                                 # 「「じいちゃん」／でしたよね」
        elif b.startswith(("から", "まで", "だけ", "ので", "のに", "しか", "ばかり", "より")) and not _HIRA(p) and not re.match(r"から[せなれずさ]", b):
            score = 2.5                                               # 「三百万円／からですが」「今日／までですよね」（漢字の言葉の後ろの助詞の前。「分／からない」は言葉の中なので除く）
        elif p == "ば" and _HIRA(n) and not b.startswith("かり"):
            score = 2.5                                               # 「見れば／いいんですか」（「ば／かり」は切らない）
        elif (re.match(r"です(?![るれろ])", b) and p != "ん") or (re.match(r"でし(?=[ょたて])", b) and p not in "んま"):   # 「そこま／でしなくて」「奉公ま／でするように」を避ける
            score = 1.5                                               # 「どちらさま／ですか」「ということ／ですか」（「〜ん／です」は下の「ん」で始めない決まりで避ける）
        elif p in "てで" and b.startswith(_AUX_AFTER_TE):
            score = 1                                                 # 「して／いる」は弱い切れ目（ほかに切る所が無いときだけ。「損ばかりして／いる」）
        elif (n in "はがをもへ" and _HIRA(p)) or (n in "てで" and _HIRA(p)):
            score = -2                                                # 助詞の前・「て」「で」の前で切らない（「いくら威張って／も」「抜かし／ておいで」。に・の・と・よ・ね は言葉の頭にもなるので除く：「すれば／よかった」）
        elif p in "てで" and _HIRA(n) and n not in "てで" and not (p == "で" and re.match(r"す|し(?=[ょたて])", b)):   # 「です」「でした」の間は言葉の切れ目ではない（「からで／すが」になった。「そこまで／しなくて」は切ってよい）
            score = 3                                                 # 「〜して／いく」
        elif _HIRA(p) and not _HIRA(n) and n not in _PUNCT + _CLOSE:
            score = -1 if p in "おご" and _HIRA(a[-2]) else 2         # かな → 漢字・カナの境目（多くは言葉の頭）。ただし「お願い」「ご迷惑」の「お・ご」は後ろの言葉の頭なので、その間は言葉の中（「よろしくお／願い」と切ってしまう）
        elif _HIRA(p) and n in "おご" and len(b) > 1 and not _HIRA(b[1]) and b[1] not in _PUNCT + _CLOSE:
            score = 2                                                 # 「よろしく／お願い」「大変／ご迷惑」：お・ご＋漢字の前が言葉の頭
        elif not _HIRA(p) and n in "はがをもへ":
            score = 0.5                                               # 漢字の後ろの助詞の前
        elif not _HIRA(p) and _HIRA(n):
            score = -1                                                # 漢字と送り仮名の間（「混／じって」「決／まって」）は言葉の中
        cost = -3 * score + 0.3 * abs(_w(a) - _w(b)) + (5 if _w(a) > maxc or _w(b) > maxc else 0) + (6 if (n in "んっぁぃぅぇぉゃゅょー" or (n in "すかねよたう" and _w(b) <= 3)) else 0) + (4 if min(_w(a), _w(b)) <= 2 else 0)   # 1〜2 文字だけの片は避ける（前後の片とつながることもあるので _lines より軽く）   # 「〜で／す」「〜ません／か」のように言葉の頭にならない字から始めない
        if best is None or cost < best[0]:
            best = (cost, score, a, b)
    return best


_AUX_AFTER_TE = ("いる", "いた", "いて", "いな", "いま", "いく", "いき", "いっ", "おく", "おい", "おり", "おっ", "ある", "あり", "あっ", "しま", "みる", "みた", "みて", "くる", "きた", "くれ", "もら", "やる", "やっ", "ない")   # て・で の後ろに続く補助動詞（この前では切らない）


def _HIRA(ch):
    return "\u3041" <= ch <= "\u309f" or ch == "ー"


def _lines(chunks, maxc, maxl=2):
    """塊の並びを 1〜maxl 行（maxl は 1 か 2）に（行の間は切れのよい所・左右の長さが近い所・1〜2 文字だけの行を作らない）。入らなければ None。返り値は (行, 悪さ)"""
    text = "".join(chunks)
    if _w(text) <= maxc:
        return [text], 0
    if maxl < 2:                                                     # 1 行だけの作品：入らなければ字幕を分けるほうに任せる
        return None
    best = None
    for k in range(1, len(chunks)):
        a, b = "".join(chunks[:k]), "".join(chunks[k:])
        wa, wb = _w(a), _w(b)
        if wa > maxc or wb > maxc:
            continue
        cost = 0.8 * (5 - _strength(chunks[k - 1])) ** 2 + 0.3 * abs(wa - wb) + (6 if min(wa, wb) <= 2 else 0)   # 弱い所ほど急に悪く。1〜2 文字だけの行は作らない
        if best is None or cost < best[1]:
            best = ([a, b], cost)
    if best is not None and min(_w(x) for x in best[0]) <= 2 and _w(text) <= 2 * maxc:   # 塊の境目では 1〜2 文字の行しか作れない（「飛び降りた事が／ある」）→ 言葉の切れ目で切り直した案と比べる（入らないとき（None）は字幕を分けるほうに任せる）
        bc = _best_cut(text, maxc)
        if bc and bc[1] >= 2 and all(_w(x) <= maxc for x in bc[2:]) and min(_w(x) for x in bc[2:]) > 2:   # はっきり言葉の切れ目（かな→漢字・て形・副詞の後ろ…）のときだけ
            cost = 0.8 * (5 - 1) ** 2 + 0.3 * abs(_w(bc[2]) - _w(bc[3]))
            if cost < best[1]:
                best = ([bc[2], bc[3]], cost)
    return best


def split_cues(text, maxc, maxl=2):
    """1 つのセリフを、意味の切れ目で 1〜maxl 行（1 行 maxc 文字まで）の字幕に分ける（改行も意味が伝わる所で）。
    文の終わり（。？！）では必ず区切る。文の中は、どこで字幕を分けるか・どこで改行するかを全部の分け方から選ぶ
    （切れのよい所で分ける・1〜2 文字だけの字幕や行を作らない・左右の長さを近く）。先に詰めてから切ると「クビに／なる」「〜ません／か」になった"""
    sents, cur = [], []
    for c in chunks_ja(text):
        cur.extend(_cut_long(c, maxc))
        if c[-1] in "。？！" or c.endswith(("。」", "？」", "！」")):
            sents.append(cur)
            cur = []
    if cur:
        sents.append(cur)
    cues = []
    for ch in sents:
        n = len(ch)
        best = [(0.0, None)] + [(float("inf"), None)] * n            # best[i]＝ch[:i] を字幕に分けたときのいちばん小さい悪さと、最後の字幕の始まり
        for i in range(1, n + 1):
            for j in range(i - 1, -1, -1):
                r = _lines(ch[j:i], maxc, maxl)
                if r is None:
                    break
                cost = best[j][0] + 2 + r[1]                          # 字幕 1 つにつき 2（細かく分けすぎない）
                if i < n:
                    cost += 1.2 * (5 - _strength(ch[i - 1])) ** 2     # 字幕の切れ目は切れのよい所に（同じ画面で読める改行より重く見る。弱い所ほど急に悪く）
                w = _w("".join(ch[j:i]))
                if w <= 3 and n > 1:
                    cost += 8 if w <= 2 else 3                        # 「今」「交番で」だけの字幕を作らない
                if cost < best[i][0]:
                    best[i] = (cost, j)
        out, i = [], n
        while i > 0:
            j = best[i][1]
            out.append(_lines(ch[j:i], maxc, maxl)[0])
            i = j
        cues.extend(reversed(out))
    return cues


def disp_line(line):
    """字幕の 1 行の見せ方（日本の映像の字幕の作法）：「。」は消し、「、」「。」は全角の空白に、行の頭と終わりの空白は取る。
    行の終わりに「、」「。」が残ると、字が文字の枠の左半分に描かれるので行が左に寄って見えた。「！」「？」「…」はそのまま"""
    t = re.sub(r"[、。，．]+", "　", line or "")
    return re.sub(r"[ 　]{2,}", "　", t).strip(" 　")


def layout(cues, maxc, maxl=2):
    """[(start, end, text)] を、意味の切れ目で 1〜maxl 行の字幕に分ける（行の間は改行）。分けたときは文字数の割合で時間も分けて順に出す。
    行は disp_line で句読点を整える（句読点だけの行は出さない）"""
    rows = []
    for a, b, t in cues:
        groups = split_cues(t, maxc, maxl)
        total = sum(len(x) for g in groups for x in g) or 1
        t0 = a
        for g in groups:
            d = (b - a) * sum(len(x) for x in g) / total
            text = "\n".join(x for x in (disp_line(l) for l in g) if x)
            if text:
                rows.append((t0, t0 + d, text))
            t0 += d
    return rows


def _intro_fx(fx, a, b, x, y, fs, h, lag, blur):
    """人物の紹介の字 1 つの出入り（焼き込みの ASS）→ [(start, end, 位置の指定(dy), 字の層の効果, 影の層の効果)]。dy＝影の層は下へずらす分。
    fade＝じわっと出て消える、chars＝lag 秒遅れて少し上から現れ、まとめて消える、slide＝上からすべり込んで止まり、下へ少し抜けて消える、blur＝ぼけた字にピントが合い、ぼけて消える。
    画面の再生の重ね描き（index.html の nameFx）と同じ時間と動き"""
    d = max(1, round((b - a) * 1000))
    at = lambda dy: f"\\pos({x:.0f},{y + dy:.0f})"
    if fx == "chars":
        t1 = max(0, min(round(lag * 1000), d - 800))
        up = fs * 0.3
        eff = f"\\fade(255,0,255,{t1},{t1 + 300},{d - 350},{d})"
        return [(a, b, lambda dy: f"\\move({x:.0f},{y + dy - up:.0f},{x:.0f},{y + dy:.0f},{t1},{t1 + 300})", eff, eff)]
    if fx == "slide":
        m = a + max(0.5, b - a - 0.35)                                  # 抜け始め（最後の 0.35 秒）
        din, dout = h * 0.03, h * 0.015
        return [(a, m, lambda dy: f"\\move({x:.0f},{y + dy - din:.0f},{x:.0f},{y + dy:.0f},0,450)", "\\fad(300,0)", "\\fad(300,0)"),
                (m, b, lambda dy: f"\\move({x:.0f},{y + dy:.0f},{x:.0f},{y + dy + dout:.0f},0,350)", "\\fad(0,350)", "\\fad(0,350)")]
    if fx == "blur":
        bb = fs * 0.3
        return [(a, b, at, f"\\blur{bb:.1f}\\t(0,450,\\blur0)\\t({d - 400},{d},\\blur{bb:.1f})\\fad(250,400)",
                 f"\\blur{bb + blur:.1f}\\t(0,450,\\blur{blur})\\t({d - 400},{d},\\blur{bb + blur:.1f})\\fad(250,400)")]
    return [(a, b, at, "\\fad(250,350)", "\\fad(250,350)")]


def write_ass(srt: Path, ass: Path, w: int, h: int, vert: bool, cards=(), st=None, names=()):
    """焼き込み用の ASS を動画の実寸（w×h）で書く。SRT を ffmpeg に直接渡すと基準が 384×288 になり、縦動画で余白が効かず左右にはみ出た。
    st＝作品の字幕の見た目（sub_style。無ければ既定）。文字は幅の st["size"]%（縦。既定 11%）／高さの 9.5% を同じ割合で（横）・字間は詰めない、左右の余白は幅の 15% ずつ（その中に入る文字数で改行を入れる）、
    位置は字幕の塊の中心を高さの st["pos"]%（既定 74%）に。
    作品の行数（st["lines"]）を超える字幕は分け直し、文字数の割合で時間も分けて順に出す（大きな字でも画面を覆わない）。
    cards＝時間の文字 [(start, end, text)]：字幕と同じ字で、画面の中央（高さの CARD_Y）に出す。names＝人物の紹介 [(start, end, 名前, ひと言)]（左上に縦書き。_name_cols）"""
    st = st or sub_style({})
    size = round(w * st["size"] / 100) if vert else round(h * 0.095 * st["size"] / 11)   # 既定 11%。横は既定で高さの 9.5%
    ml = mr = round(w * st.get("margin", SUB_MARGIN))                # 左右の余白（横 15%＝配信アプリのグッドボタンなどと重ならないように。縦は 7%）
    drop, spread, blur = round(size * 0.08), round(size * 0.09), round(size * 0.15)   # 影は真下にぼかして広げる（ずらしてくっきりではなく。画面の再生の影（index.html の video::cue）の見た目に合わせた。実物の 1 コマで並べて決めた）
    line = f"\\bord{max(1, round(size * SUB_OUTLINE))}\\3c&H333333&"   # 字の層の縁取り：濃いグレー
    shade = lambda x, y, extra="": f"{{\\an5\\pos({x:.0f},{y + drop})\\1c&H000000&\\3c&H000000&\\1a&H70&\\3a&H70&\\bord{spread}\\blur{blur}{extra}}}"   # 影だけの層：黒い字を縁取りで太らせてぼかす。濃さは約 6 割（&H70。画面の再生に合わせた）（字の中を透明にすると、字の形の穴が下にくっきり出た）
    cx, cy = w / 2, round(h * st["pos"] / 100)
    maxc = min(st["maxc"], _fit(w, size, st.get("margin", SUB_MARGIN)))                            # 左右の余白の内側に収まる文字数（字間は初期状態＝詰めない）。st["maxc"] を超えない＝画面の再生と同じ所で改行（字を小さくしたとき 9 文字に並べ直していた）
    head = ("[Script Info]\nScriptType: v4.00+\n" f"PlayResX: {w}\nPlayResY: {h}\n" "WrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Default,{SUB_FONT},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,{ml},{mr},0,1\n"   # 縁取り・影は無し（影は下の層で敷く）
            f"Style: Name,{FONT_NAME},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,{ml},{mr},0,1\n\n"   # 人物の紹介（明朝のまま）
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    maxl = st.get("lines", 2)
    rows = [(a, b, t) if all(_w(x) <= maxc for x in t.split("\n")) and t.count("\n") < maxl else (a, b, t.replace("\n", ""))
            for a, b, t in _parse_srt(srt)]                           # SRT はすでに意味の切れ目で 1〜maxl 行（画面の再生と同じ改行）。そのまま使い、動画が細くて入らない字幕だけ分け直す
    rows = [r for a, b, t in rows for r in ([(a, b, t)] if "\n" in t or _w(t) <= maxc else layout([(a, b, t)], maxc, maxl))]   # （全部を分け直していて、画面は「一年前／柴崎さんに線を」、焼き込みは「一年前柴崎／さんに線を」と改行が違った）
    body = ""
    for a, b, t in rows:                                             # 影の層（0）の上に字の層（1）。改行は ASS の \\N
        t = t.replace(chr(10), chr(92) + 'N')
        body += f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{shade(cx, cy)}{t}\n"
        body += f"Dialogue: 1,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{{\\an5\\pos({cx:.0f},{cy}){line}}}{t}\n"
    for a, b, t in cards or ():                                      # 時間の文字（中央・ふわっと出て消える）。影は 2、字は 3
        y = round(h * CARD_Y)
        body += f"Dialogue: 2,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{shade(cx, y, chr(92) + 'fad(300,300)')}{t}\n"
        body += f"Dialogue: 3,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{{\\an5\\pos({cx:.0f},{y})\\fad(300,300){line}}}{t}\n"
    fx = st.get("intro_fx") or INTRO_FX[0]
    nsz = round(_name_px(st, w, h)) if vert else size                 # 人物の紹介の字の大きさの基準（縦は 11% のまま）
    ndrop, nspread, nblur = round(nsz * 0.08), round(nsz * 0.09), round(nsz * 0.15)   # 人物の紹介の影（字幕の影と同じ割合を、人物の紹介の大きさで）
    paint = f"\\1c&H000000&\\3c&H000000&\\1a&H70&\\3a&H70&\\bord{nspread}\\blur{nblur}"   # 影の層の色と広がり（shade と同じ）
    for a, b, m, s2 in names or ():                                  # 人物の紹介：左上に縦書き。名前の列の左にひと言の列を小さく。1 字ずつ置く（\\N の改行だと字の間が字の 1.4 倍に空いた）。出方・消え方は作品で選ぶ（_intro_fx）。影は 2、字は 3
        cols = _name_cols(w, h, nsz, m, s2)
        total = sum(len(c[3]) for c in cols) + 2 * (len(cols) - 1)      # 一字ずつ：名前とひと言の間は 2 字分あける
        step, seq = min(0.07, 0.9 / max(1, total)), 0                    # 字の間の遅れ（長くても 0.9 秒で出そろう）
        for i, (x, top, fs, chars, _raw) in enumerate(cols):
            seq += 2 if i else 0
            for k, ch in enumerate(chars):
                lag, seq = seq * step, seq + 1
                if not ch.strip():
                    continue
                y, f = round(top + fs * NAME_STEP * (k + 0.5)), round(fs)
                for s0, e0, pos, eff_t, eff_s in _intro_fx(fx, a, b, x, y, fs, h, lag, nblur):
                    body += f"Dialogue: 2,{_ass_time(s0)},{_ass_time(e0)},Name,,0,0,0,,{{\\an5{pos(ndrop)}{paint}\\fs{f}{eff_s}}}{ch}\n"
                    body += f"Dialogue: 3,{_ass_time(s0)},{_ass_time(e0)},Name,,0,0,0,,{{\\an5{pos(0)}\\fs{f}{eff_t}}}{ch}\n"
    ass.write_text(head + body, encoding="utf-8")


def _burn(slug, n):
    try:
        pj = P.load(slug)
        r = next((x for x in rounds(pj) if x["n"] == n), None)
        if not r or not r.get("srt"):
            raise RuntimeError("字幕がまだありません")
        src = make_bgm(slug, n)                                           # BGM があれば BGM を入れた動画に焼き込む
        st = sub_style(pj)
        if r.get("style_key") != style_key(st):                           # 見た目を変えたあと、まだ並べ直していない回：今の見た目で並べ直してから焼く
            r = restyle(slug, n) or r
        srt = P.PROJECTS_DIR / slug / r["srt"]
        out = P.PROJECTS_DIR / slug / sub_rel(pj, r)
        tmp = out.with_name(out.stem + ".tmp.mp4")
        vs = next((s for s in FF.probe(src).get("streams", []) if s.get("codec_type") == "video"), {})
        w, h = int(vs.get("width") or 0), int(vs.get("height") or 0)
        if not (w and h):
            raise RuntimeError("動画の大きさが分かりません")
        ass = srt.with_suffix(".ass")
        write_ass(srt, ass, w, h, h > w, r.get("time_cards") or [], st, r.get("name_cards") or [])
        vf = f"subtitles={FF.escape_drawtext(str(ass))}:fontsdir={FF.escape_drawtext(FONT_DIR)}"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-c:a", "copy", "-movflags", "+faststart", str(tmp)], check=True, timeout=1800)
        tmp.replace(out)
        rel = str(out.relative_to(P.PROJECTS_DIR / slug))

        def f(p2):
            for x in p2.get("short_rounds") or []:
                if x["n"] == n:
                    x.update(sub_file=rel, sub_error=None, burn_fx=st["intro_fx"])   # 焼いた人物の紹介の出方（変えたら sub_fresh が焼き直しにする）
        P.update_fresh(slug, f)
        print(f"[Shot] {slug}: 第 {n} 回の字幕つき動画ができた", flush=True)
    except Exception as e:
        msg = str(e)[:200]                # except を抜けると e は消えるので、入れ子の関数には文字列で渡す

        def g(p2):
            for x in p2.get("short_rounds") or []:
                if x["n"] == n:
                    x.update(sub_error=msg)
        try:
            P.update_fresh(slug, g)
        except Exception:
            pass
        print(f"[Shot] {slug}: 第 {n} 回の字幕つき動画を作れませんでした（{msg}）", flush=True)
    finally:
        with _lock:
            _finish((slug, n, "burn"))


def view(pj, ep=None):
    """画面用：回の一覧（新しい順）と URL。ep を渡すとその話の回だけ。k＝話の中の番号（画面の「第 k 回」）"""
    slug = pj["slug"]
    base = P.PROJECTS_DIR / slug
    out = []
    mine = rounds(pj, ep)
    ks = {r["n"]: i for i, r in enumerate(mine, 1)}
    intro_ok = bool(((pj.get("settings") or {}).get("framework")))   # フレームワークで作った作品だけ、人物紹介を付け直せる（編集の段があるかはボタンを押したときに確かめる）
    epn = {e["id"]: e.get("n", i) for i, e in enumerate(pj.get("episodes") or [], 1)}
    title = pj.get("title_ja") or slug
    sty = sub_style(pj)
    skey = style_key(sty)
    from . import music as M
    for e in dict.fromkeys(r.get("ep") or _first_ep(pj) for r in mine):   # 作品の BGM のそろいができていて、まだ BGM を決めていない話は、区間ごとに曲を当て始める
        M.auto_assign_if_needed(pj, e)
    M.resume_if_interrupted(pj)                                           # 作る途中で立て直されたそろいは続きから（全自動が終わった作品も）
    for r in reversed(mine):
        f = base / r["file"]
        stem = f"{title}_第{epn.get(r.get('ep') or _first_ep(pj), 1)}話_第{ks.get(r['n'], r['n'])}回"   # 保存するときの名前（名前が無いと全部 file.mp4 になり、字幕つきと見分けられなかった）
        if not r.get("vtt") and f.exists() and not working(slug, r["n"], "sub") and time.time() - _tried.get((slug, r["n"]), 0) > RETRY_SEC:   # 字幕の無い回（作る途中で止まった・失敗した）：開いたら裏で作る
            _tried[(slug, r["n"])] = time.time()
            ensure_subtitles(slug, r["n"])
        fmt_old = r.get("fmt") != FMT and r.get("layout_fmt") != FMT   # 古い作り方の字幕：聞き取りはやり直さず、今の文と時刻を新しい文字数で並べ直す（すぐ終わる。作り直しを待つ間に古い文字数の行が大きな字ではみ出さないように）
        if r.get("vtt") and r.get("srt") and (base / r["srt"]).exists() and not working(slug, r["n"], "sub") and (fmt_old or r.get("style_key") != skey):   # 作品の字幕の見た目を変えた → どの話の回も今の見た目に
            try:
                r = restyle(slug, r["n"], fmt_old) or r
            except Exception as e:
                print(f"[Shot] {slug}: 第 {r['n']} 回の字幕を並べ直せませんでした（{e}）", flush=True)
        if r.get("vtt") and r.get("fmt") != FMT and not working(slug, r["n"], "sub"):   # 古い作り方の字幕は裏で作り直す
            def mark(p2, n=r["n"]):
                for x in p2.get("short_rounds") or []:
                    if x["n"] == n:
                        x["fmt_old"] = True
            try:
                P.update_fresh(slug, mark)
            except Exception:
                pass
            ensure_subtitles(slug, r["n"])                                 # 聞き取りからの作り直し（数分）。終わるまでは並べ直した字幕を見せる
        brel = base_rel(pj, r)                                            # BGM があれば BGM を入れた動画（プレビュー・ダウンロードとも BGM あり）
        bf = base / brel
        b_ok = brel == r["file"] or (bf.exists() and f.exists() and bf.stat().st_mtime >= max(f.stat().st_mtime, SYNC_SINCE))
        if not b_ok and f.exists() and not working(slug, r["n"], "bgm") and (slug, r["n"], _tag(pj, r)) not in _bgm_err:
            bgm(slug, r["n"])                                             # 曲を選んだ・変えた → 裏で入れる（数秒）
        if not b_ok:
            brel = r["file"]                                              # 入れ終わるまでは BGM なしで見せる（保存のボタンは出さない）
        sub_ok = b_ok and sub_fresh(pj, r, brel)                       # 今の元の動画と今の字幕から焼いたものだけ（字幕を作り直したら焼き直す）
        out.append({"n": r["n"], "k": ks.get(r["n"], r["n"]), "ep": r.get("ep") or _first_ep(pj), "at": r.get("at"), "note": r.get("note") or "", "exists": f.exists(),
                    "score": r.get("score"), "accepted": bool(r.get("accepted")),   # 工場の点とその話の合格版の印（最終的に良いと判断した版）
                    "bgm_building": not b_ok and working(slug, r["n"], "bgm"), "bgm_prog": prog(slug, r["n"], "bgm") if not b_ok else None, "bgm_error": _bgm_err.get((slug, r["n"], _tag(pj, r))) if not b_ok else None, "bgm": brel != r["file"],
                    "url": f"/api/file?path={slug}/{brel}" + (f"&v={int((base / brel).stat().st_mtime)}" if (base / brel).exists() else ""),   # 作り直したら URL も変える（同じ URL だと開いたままの画面が前の動画を流し続け、新しい字幕とずれた）
                    "vtt": f"/api/file?path={slug}/{r['vtt']}&v={int((base / r['vtt']).stat().st_mtime)}" if r.get("vtt") and (base / r["vtt"]).exists() else None,   # 作り直したら URL も変える（同じ URL だと開いたままの画面が古い字幕を使い続けた）
                    "cues": r.get("cues"), "sub_how": r.get("sub_how"), "names": name_layout(sty, r.get("name_cards") or []),   # 人物の紹介を画面の再生で重ねて描く位置と時刻
                    "dl_url": dl_url(pj, brel, stem + "_字幕なし.mp4") if b_ok else None,          # 保存は終わりの画面つき（設定で外せる）
                    "sub_url": dl_url(pj, sub_rel(pj, r), stem + "_字幕つき.mp4") if sub_ok else None,
                    "sub_error": r.get("sub_error"), "sub_building": working(slug, r["n"], "burn"), "sub_prog": prog(slug, r["n"], "burn"), "vtt_building": working(slug, r["n"], "sub"),
                    "vtt_prog": _sub_prog.get((slug, r["n"])), "vtt_old": bool(r.get("fmt_old")),   # 作っている途中なら [段, 済んだ数, 全部の数]（始めたばかりは None）・字幕の作り方が変わって裏で作り直している回か
                    "intro_redoing": working(slug, r["n"], "intro"), "intro_at": r.get("intro_at"), "intro_error": r.get("intro_error"), "intro_ok": intro_ok, "reediting": working(slug, r["n"], "reedit"), "reedit_prog": prog(slug, r["n"], "reedit"), "reedit_at": r.get("reedit_at"), "reedit_error": r.get("reedit_error")})   # 編集し直している途中か・最後に編集し直した時刻
    return out
