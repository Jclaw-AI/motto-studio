"""場面の変わり目の遷移（Shot で 1 本につなぐ動画。シーンが変わる所に、脚本に基づいて遷移を自動で入れる）。
入れる所は脚本の場面（scenes[]）から決める：場所（location_id）が変わる、または時間が飛ぶ（見出しの時間帯・昼夜・時代・「翌朝」「数日後」など）。
同じ場所で CONTINUOUS（そのまま続く）の境目には入れない。
前後のビートを重ねず、境目の前半＝前のビートの終わり・後半＝次のビートの頭を加工する。
全体の長さ・各ビートの始まりの時刻は変わらない（「ここを直す」の時刻表と字幕がずれない）。
遷移の種類（使い分けは編集の一般的な文法：フェードは区切り・時間の経過、ディゾルブはつながり・時間の経過、ズームとフラッシュは瞬間を強める）：
回想の出入り＝白へ溶ける（フェードで回想に入ると回想らしく見える）／
月・年単位で飛ぶ・前の場面より前へさかのぼる（「三週間前」）＝黒へ溶ける（黒は本当の区切りだけに使う。多用すると話が途切れ途切れに見える）／
場所が変わるだけ＝何も入れずに切る／場所が変わり時間も飛ぶ＝一瞬の暗転（横ワイプは軽い印象になる。
横にシュッと流すつなぎはホイップパンで、喜劇・アクション向き。ドラマの場所の変わり目は切るのが基本で、参考の縦型ドラマ 2 本も切る＋場所・時間が飛ぶ所に 0.1〜0.6 秒の暗転だった）／
同じ場所で時間がたつ＝重ねて溶かす／
場面の「入り：寄る」＝寄って飛ぶ（決めの場面へ）／「入り：光る」＝白く光る（衝撃の場面へ）。入り：は制作段階が場面に書く（scenes[].enter）。
回想の場面のビートは、光を柔らかくにじませ、画面の周りをごく薄く白くぼかす（色合いは変えない。縁は四角でなめらかに、ごく薄く）。
回想の見え方は生成した動画をあとからこの編集で付ける前提（生成プロンプトでは頼まない）。
時間が飛ぶ場面の頭に画面の中央に出す文字（「十五年前」など）は time_cards が場面の見出しから作り、字幕と同じ仕組み（shot.py）で後から重ねる"""
import math
import re
from pathlib import Path

from . import ffmpeg_utils as FF

DUR = 0.3                                                           # 寄って飛ぶ遷移の全体の長さ（秒）。半分ずつ前後のビートに
SFX = Path(__file__).with_name("se") / "swish.wav"                 # 寄って飛ぶ所の効果音（tools/make_sounds.py で合成）
TRANS_FPS = 480                                                     # 遷移の中だけ細かい時刻で動かして重ね、本物の動きのブラーを作る（240 では縞が見えた）
EXPOSURE = 1 / 20                                                   # ブラーの長さ（シャッター 1/20 秒）
_EASE = "if(lt(U,0.5),4*U*U*U,1-pow(-2*U+2,3)/2)"                   # 真ん中でいちばん速い（ゆっくり → 一気に → ゆっくり）
FADE = 0.5                                                          # 回想の出入りの白のフェードの片側の秒（前の終わり 0.5 秒で白へ、次の頭 0.5 秒で白から）
BLACK = 0.4                                                         # 月・年単位で飛ぶ所の黒のフェードの片側の秒
DIP = 0.15                                                          # 場所が変わり時間も飛ぶ所の一瞬の暗転の片側の秒（参考の縦型ドラマは 0.1〜0.6 秒。月・年の黒より短くして区別する）
DISSOLVE = 0.4                                                      # 同じ場所で時間がたつ所の重ねて溶かすの片側の秒
FLASH = (0.1, 0.2)                                                  # 白く光る：前の終わりで白へ・次の頭で白から の秒（一瞬で光り、少しゆっくり戻る）
MEMORY = {"inset": 0.02, "blur": 0.04, "haze": 0, "radius": 0.12,      # 回想の白い縁：縁の内側の四角の余白・ぼかし（幅に対する割合）・全体の白っぽさ（0〜255）・角の丸み（ごく薄く）
          "edge": 0.6,                                                          # 白い縁のいちばん白い所の濃さ（1＝真っ白。目立ちすぎないよう 0.6）
          "glow": 0.025, "glow_mix": 0.35}                                    # 柔らかい光：ぼかした画（ぼかしは幅に対する割合）を「スクリーン」で重ねる割合
ZOOM_MAX = 1.8                                                      # 寄って飛ぶ：境目でいちばん寄ったときの倍率
ENTER = {"寄る": "決めの場面へ", "光る": "衝撃の場面へ"}            # 場面の「入り：」→ 理由（制作段階が書く）
KIND = {"回想に入る": "white", "回想から戻る": "white", "月・年が飛ぶ": "black", "時をさかのぼる": "black", "場所と時間が変わる": "dip",
        "同じ場所で時間がたつ": "dissolve", "決めの場面へ": "zoom", "衝撃の場面へ": "flash"}   # 理由 → 遷移の種類
KINDS_JA = {"cut": "切る（何も入れない）", "dip": "一瞬の暗転", "black": "黒へ溶ける", "white": "白へ溶ける", "dissolve": "重ねて溶かす",
            "zoom": "寄って飛ぶ（シュッという音つき）", "flash": "白く光る"}   # 遷移の道具の一覧（フレームワークの編集表が選ぶ。cut＝入れない）
for _k, _ja in KINDS_JA.items():
    if _k != "cut":
        KIND["編集表：" + _ja] = _k                                    # 編集表が選んだ遷移の理由 → 種類
EDIT_WHY = {k: (None if k == "cut" else "編集表：" + ja) for k, ja in KINDS_JA.items()}
BIG_JUMP = re.compile(r"年|か?月[後前のは]|[一二三四五六七八九十0-9０-９]月|正月|[春夏秋冬]|MONTHS?\b|YEARS?\b")   # 月・年単位で飛ぶ言葉（季節・月の名前も。実際の作品の見出しの時間の言葉で確かめた）
BACK = re.compile(r"(?<![直以午])前|AGO\b|EARLIER")                          # 前の場面より前へ戻る言葉（「三週間前」。場所が同じだと、さかのぼる所が横のワイプになって合わなかった）
SAME_TIME = {"", "CONTINUOUS", "SAME", "SAME TIME", "MOMENTS LATER", "CONT'D"}   # 時間が続いている見出し
SOON_JA = re.compile(r"^(すぐ|直後|同じ日|その日|その晩|その夜|その朝|その夕方|そのまま|続き|同時|少しして|間もなく|数分後|直前)")   # 時間が飛んだとは言わない言葉（時間の文字を出さない）
JUMP = re.compile(r"LATER|NEXT|YEARS?\b|DAYS?\b|WEEKS?\b|MONTHS?\b|FLASHBACK|PRESENT|AGO|翌|後|前|回想")   # 時間が飛んだと分かる言葉


def _scene_of(ep, cut):
    """ビートの場面（shot_ref「s1#0」の場面）。無ければ None"""
    ref = cut.get("shot_ref") or ""
    if "#" not in ref:
        return None
    sid = ref.rsplit("#", 1)[0]
    for si, sc in enumerate(ep.get("scenes") or []):
        if (sc.get("id") or f"s{si + 1}") == sid:
            return sc
    return None


def _when(sc):
    """場面の時間帯（見出しの「 - 」の後ろ）"""
    slug = (sc.get("slug_en") or sc.get("setting") or "").upper()   # 新しい流れは英語の見出しが無く、脚本段階の setting に「 - 翌日」などを書く
    return slug.rsplit(" - ", 1)[1].strip() if " - " in slug else ""


def _daynight(sc):
    m = re.search(r"\b(DAY|NIGHT|DAWN|DUSK|EVENING|MORNING|AFTERNOON|NOON|MIDDAY|MIDNIGHT|SUNRISE|SUNSET|LATE NIGHT|EARLY MORNING)\b", (sc.get("setting") or "").upper())   # AFTERNOON などもすべて並べる（足りないと昼→午後の場面転換に遷移が入らない）
    return m.group(1) if m else ""


def _era(sc):
    loc = sc.get("location") or ""
    return loc.split("・", 1)[0] if "・" in loc else ""             # 「現代・実家の庭先」の「現代」（過去の場面との行き来）


def _edit(sc):
    """フレームワークの編集表がこの場面に決めたこと {transition, card, flashback}（書いた物だけ。framework.apply_edit）。
    書いてある所は、場面の見出しから決める今の自動より優先する"""
    return (sc or {}).get("edit") or {}


def _flash(sc):
    """回想の場面か（編集表が決めていればそれ。無ければ見出しの時間帯に「回想」か FLASHBACK）"""
    if "flashback" in _edit(sc):
        return bool(_edit(sc)["flashback"])
    t = (sc.get("slug_en") or "") + " " + (sc.get("setting") or "")
    return "回想" in t or "FLASHBACK" in t.upper()


def memory_flags(ep, cuts):
    """cuts（つなぐ順のビート）ごとに、回想の場面のビートか"""
    out = []
    for c in cuts:
        sc = _scene_of(ep, c)
        out.append(bool(sc is not None and _flash(sc)))
    return out


def memory_mask(w, hgt, dest):
    """回想の白い縁の画（白一色で、透けぐあいだけが場所で変わる PNG）。縁ほど白い"""
    from PIL import Image, ImageDraw, ImageFilter
    m = Image.new("L", (w, hgt), 255)
    i = MEMORY["inset"] * w
    ImageDraw.Draw(m).rounded_rectangle([i, i, w - i, hgt - i], radius=MEMORY["radius"] * w, fill=0)
    m = m.filter(ImageFilter.GaussianBlur(MEMORY["blur"] * w))
    hz = MEMORY["haze"]
    m = m.point(lambda v: int((hz + v * (255 - hz) / 255) * MEMORY["edge"]))   # 縁の白さを edge の割合に抑える
    img = Image.new("RGBA", (w, hgt), (255, 255, 255, 255))
    img.putalpha(m)
    img.save(dest)
    return dest


def time_card(sc):
    """時間が飛ぶ場面の頭に中央に出す文字（編集表が決めていればそれ。無ければ見出しの「 - 」の後ろ。「（回想）」は外す）。無ければ None"""
    if "card" in _edit(sc):
        return (_edit(sc)["card"] or "").strip() or None
    raw = sc.get("setting") or ""
    if " - " not in raw:
        return None
    t = re.sub(r"[（(]?\s*回想\s*[)）]?|FLASHBACK", "", raw.rsplit(" - ", 1)[1], flags=re.I).strip(" ・　")
    if SOON_JA.search(t):
        return None                                                    # 同じ日の内・すぐ後は「時間が飛ぶ所」ではないので出さない（出すと「すぐ後」「その日」が画面の中央に出てしまう）
    return t if t and t.upper() not in SAME_TIME else None


def time_cards(ep, cuts):
    """cuts（つなぐ順のビート）ごとに、そのビートの頭に出す時間の文字（場面の最初のビートだけ。無ければ None）"""
    out, prev = [], None
    for c in cuts:
        sc = _scene_of(ep, c)
        out.append(time_card(sc) if sc is not None and sc is not prev else None)
        prev = sc if sc is not None else prev
    return out


def plan(ep, cuts):
    """cuts（つなぐ順のビート）の各境目に遷移を入れるか。返り値：長さ len(cuts) の理由のリスト（入れない所は None、先頭は必ず None。理由 → 種類は KIND）"""
    out, prev, cur_time = [], None, ""
    for c in cuts:
        sc = _scene_of(ep, c)
        why = None
        if prev is not None and sc is not None and sc is not prev:   # 場面の境目だけを見る（同じ場面の中のビートには入れない）
            t = _when(sc)
            moved = (sc.get("location_id") or sc.get("location")) != (prev.get("location_id") or prev.get("location"))
            dn, pdn = _daynight(sc), _daynight(prev)
            timed = (_era(sc) != _era(prev) or (dn and pdn and dn != pdn)
                     or (t not in SAME_TIME and (JUMP.search(t) or (cur_time and t != cur_time))))
            if "transition" in _edit(sc):
                why = EDIT_WHY.get(_edit(sc)["transition"])             # 編集表が選んだ遷移（cut は入れない）
            elif _flash(sc) != _flash(prev):
                why = "回想に入る" if _flash(sc) else "回想から戻る"   # 白のフェード
            elif (sc.get("enter") or "").strip() in ENTER:
                why = ENTER[sc["enter"].strip()]                        # 制作段階が書いた入り（寄る・光る）
            elif t not in SAME_TIME and not SOON_JA.search(t) and BACK.search(t):
                why = "時をさかのぼる"                                    # 黒へ溶ける
            elif _era(sc) != _era(prev) or (t not in SAME_TIME and not SOON_JA.search(t) and BIG_JUMP.search(t)):
                why = "月・年が飛ぶ"
            elif moved:
                why = "場所と時間が変わる" if timed else None            # 場所が変わるだけなら切る
            elif timed:
                why = "同じ場所で時間がたつ"
        if sc is not None and sc is not prev and _when(sc) not in SAME_TIME:
            cur_time = _when(sc)
        out.append(why)
        prev = sc if sc is not None else prev
    return out


def _peak(path):
    """効果音のいちばん大きい時刻（秒）。山がちょうど切り替わりに来るように、その分だけ早く鳴らす"""
    import subprocess
    sr = 8000
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"], capture_output=True).stdout
    best, at = 0, 0
    for i in range(0, len(raw) - 1, 2):
        v = abs(int.from_bytes(raw[i:i + 2], "little", signed=True))
        if v > best:
            best, at = v, i // 2
    return at / sr


def _info(p):
    v, _a = FF.streams(p)
    fr = (v or {}).get("r_frame_rate") or "24/1"
    a, _, b = fr.partition("/")
    fps = float(a) / float(b or 1) if float(a or 0) else 24.0
    return float((v or {}).get("duration") or FF.duration(p)), int(v.get("width") or 720), int(v.get("height") or 1280), fps


def _seg_dissolve(label_in, img_idx, h, incoming, out_label, w, hgt, fps):
    """重ねて溶かす の片側。相手のコマ（前の最後・次の最初）を重ね、境目でちょうど半分ずつになるようにする（前後を重ねないので長さは変わらない）"""
    k = f"(0.5*(1-T/{h:.4f}))" if incoming else f"(0.5*T/{h:.4f})"      # 相手のコマの割合：流れ出る側 0→0.5、流れ込む側 0.5→0
    return [f"[{label_in}]fps={fps:g},scale={w}:{hgt},setsar=1,format=yuv420p[mv_{out_label}]",
            f"[{img_idx}:v]fps={fps:g},trim=0:{h:.4f},setpts=PTS-STARTPTS,scale={w}:{hgt},setsar=1,format=yuv420p[im_{out_label}]",
            f"[mv_{out_label}][im_{out_label}]blend=all_expr='A*(1-{k})+B*{k}':shortest=1[{out_label}]"]


def _seg_zoom(label_in, h, incoming, out_label, w, hgt, fps):
    """寄って飛ぶ の片側。流れ出る側は画の中心へ一気に寄り、流れ込む側は寄った所から戻る。1 秒 480 コマで動かして tmix で重ね、本物の動きのブラーにする"""
    u = f"(0.5+t/(2*{h:.4f}))" if incoming else f"(t/(2*{h:.4f}))"
    e = _EASE.replace("U", u)
    z = f"(1+{ZOOM_MAX - 1:.3f}*2*(1-({e})))" if incoming else f"(1+{ZOOM_MAX - 1:.3f}*2*({e}))"   # 境目でいちばん寄る（ZOOM_MAX）
    n = max(2, int(round(EXPOSURE * TRANS_FPS)))
    return [f"[{label_in}]fps={TRANS_FPS},setpts=PTS-STARTPTS,format=yuv420p,"
            f"scale=w='trunc({w}*{z}/2)*2':h='trunc({hgt}*{z}/2)*2':eval=frame,crop={w}:{hgt},setsar=1,tmix=frames={n},fps={fps:g}[{out_label}]"]


def _frame(src, dest, last):
    if last:
        FF.run(["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-0.3", "-i", str(src), "-update", "1", "-q:v", "1", str(dest)])
    else:
        FF.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-frames:v", "1", str(dest)])
    return dest


def _part(src, dest, length, w, hgt, fps, head=None, tail=None, fade_in=None, fade_out=None, memory=None):
    """ビート src の頭（head）と終わり（tail）に遷移を付けた映像だけを dest に書く（長さは変えない）。
    head/tail = (種類 dissolve・zoom, 片側の秒数, 相手のコマの PNG)。fade_in/fade_out＝(秒, 色)：頭を色から・終わりを色へ溶かす（回想の白・月や年が飛ぶ黒・一瞬の暗転・光る白）。memory＝回想の白い縁の PNG（ビート全体に重ねる）。
    頭・中・終わりは同じファイルを別の入力として読む（split で分けると極端に遅い）"""
    hh = head[1] if head else 0.0
    th = tail[1] if tail else 0.0
    inputs, f, segs = [], [], []

    def add_video(ss, dur):
        inputs.extend((["-ss", f"{ss:.4f}"] if ss > 0 else []) + ["-t", f"{dur:.4f}", "-i", str(src)])
        return len([x for x in inputs if x == "-i"]) - 1

    def add_image(img, dur):
        inputs.extend(["-loop", "1", "-framerate", str(TRANS_FPS), "-t", f"{dur + 0.05:.4f}", "-i", str(img)])
        return len([x for x in inputs if x == "-i"]) - 1

    def side(spec, ss, dur, incoming, lab):
        kind, _h, img = spec
        v = add_video(ss, dur)
        f.append(f"[{v}:v]setpts=PTS-STARTPTS[{lab}0]")
        if kind == "zoom":
            f.extend(_seg_zoom(f"{lab}0", dur, incoming, lab, w, hgt, fps))
        else:
            f.extend(_seg_dissolve(f"{lab}0", add_image(img, dur), dur, incoming, lab, w, hgt, fps))
        segs.append(f"[{lab}]")

    if head:
        side(head, 0, hh, True, "hd")
    mv = add_video(hh, length - hh - th)
    f.append(f"[{mv}:v]setpts=PTS-STARTPTS[md]")
    segs.append("[md]")
    if tail:
        side(tail, length - th, th, False, "tl")
    fades = ([f"fade=t=in:st=0:d={fade_in[0]:.4f}:color={fade_in[1]}"] if fade_in else []) + \
            ([f"fade=t=out:st={length - fade_out[0]:.4f}:d={fade_out[0]:.4f}:color={fade_out[1]}"] if fade_out else [])
    chain = "".join(segs) + f"concat=n={len(segs)}:v=1:a=0"
    if memory:                                                       # 回想：柔らかい光・白い縁を重ねてから色のフェード（入りと戻りの白へ溶けるのは縁ごと）
        inputs.extend(["-loop", "1", "-t", f"{length + 0.1:.4f}", "-i", str(memory)])
        mi = len([x for x in inputs if x == "-i"]) - 1
        f.append(chain + "[cc]")
        m = MEMORY
        f.append(f"[cc]format=gbrp,split[ma][mb];"                    # 色合いは変えない（彩度・コントラストを下げると回想らしさより色の違和感が勝つ）
                 f"[mb]gblur=sigma={m['glow'] * w:.2f}[mg];[ma][mg]blend=all_mode=screen:all_opacity={m['glow_mix']},format=yuv420p[ml]")   # 柔らかい光
        chain = f"[ml][{mi}:v]overlay=0:0:shortest=1,format=yuv420p"
    f.append(chain + ("," + ",".join(fades) if fades else "") + "[v]")
    FF.run(["ffmpeg", "-y", "-loglevel", "error"] + inputs + ["-filter_complex", ";".join(f), "-map", "[v]", "-t", f"{length:.4f}",
                                                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(dest)])
    return dest


def join(parts, marks, out, td: Path, memory=None):
    """parts（形式のそろった動画。音声あり）を、marks[i] が真の境目（parts[i-1] → parts[i]）に遷移と効果音を入れて out へつなぐ。memory[i] が真のビートは回想の白い縁を重ねる"""
    from concurrent.futures import ThreadPoolExecutor
    infos = [_info(p) for p in parts]
    _d0, w, hgt, fps = infos[0]
    heads, tails, fin, fout, swish = {}, {}, {}, {}, set()
    for i in range(1, len(parts)):
        if not marks[i]:
            continue
        kind = KIND[marks[i]]
        cap = math.floor(min(infos[i - 1][0], infos[i][0]) * 0.45 * fps) / fps   # 片側は短いビートでは 45% まで
        if kind in ("white", "black", "dip", "flash"):                # 色に溶ける：回想の出入り（白）・月や年が飛ぶ（黒）・場所と時間が飛ぶ（一瞬の暗転）・光る（一瞬の白）。効果音なし
            a, b = {"flash": FLASH, "white": (FADE, FADE), "black": (BLACK, BLACK), "dip": (DIP, DIP)}[kind]
            color = "black" if kind in ("black", "dip") else "white"
            fout[i - 1], fin[i] = (min(a, cap), color), (min(b, cap), color)
            continue
        h = math.floor((DISSOLVE if kind == "dissolve" else DUR / 2) * fps + 0.5) / fps   # 片側の秒数（コマ単位）
        h = min(h, cap)
        if h < 2 / fps:
            continue
        tails[i - 1] = (kind, h, _frame(parts[i], td / f"tr_first_{i:03d}.png", False))
        heads[i] = (kind, h, _frame(parts[i - 1], td / f"tr_last_{i:03d}.png", True))
        if kind == "zoom":
            swish.add(i)                                              # 寄って飛ぶ所だけシュッの音
    mem = [bool(x) for x in (memory or [])] + [False] * len(parts)
    mpng = memory_mask(w, hgt, td / "memory_mask.png") if any(mem[:len(parts)]) else None
    vids = list(parts)
    todo = [i for i in range(len(parts)) if i in heads or i in tails or i in fin or i in fout or mem[i]]
    with ThreadPoolExecutor(max_workers=4) as ex:                    # 重ねる計算は 1 本では CPU を使い切らないので 4 本ずつ並行
        futs = {i: ex.submit(_part, parts[i], td / f"tr_part_{i:03d}.mp4", infos[i][0], w, hgt, fps, heads.get(i), tails.get(i), fin.get(i), fout.get(i), mpng if mem[i] else None) for i in todo}
        for i, fu in futs.items():
            vids[i] = fu.result()
    n = len(parts)
    fl, cuts, t = [], [], 0.0
    for k in range(n):                                               # 映像：全部のビートを同じ形にそろえてつなぐ（加工したビートと元のビートを無変換でつなぐと崩れることがある）
        fl.append(f"[{k}:v]scale={w}:{hgt}:force_original_aspect_ratio=decrease,pad={w}:{hgt}:(ow-iw)/2:(oh-ih)/2,fps={fps:g},format=yuv420p,setsar=1,settb=AVTB[v{k}]")
        if k in swish:
            cuts.append(t)
        t += infos[k][0]
    fl.append("".join(f"[v{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0[vout]")
    for k in range(n):                                               # 音：ビート 1 本ずつ、その映像の長さちょうどにそろえてからつなぐ（まとめて扱うと継ぎ目ごとに声が映像からずれた）
        fl.append(f"[{n + k}:a]aresample=48000,apad,atrim=0:{infos[k][0]:.4f},asetpts=PTS-STARTPTS[a{k}]")
    fl.append("".join(f"[a{k}]" for k in range(n)) + f"concat=n={n}:v=0:a=1[ca]")
    if cuts:
        pk = _peak(SFX)
        fl.append(f"[{2 * n}:a]aresample=48000,asplit={len(cuts)}" + "".join(f"[s{k}]" for k in range(len(cuts))))
        for k, a in enumerate(cuts):
            ms = max(0, int((a - pk) * 1000))
            fl.append(f"[s{k}]adelay={ms}|{ms}[w{k}]")
        fl.append("[ca]" + "".join(f"[w{k}]" for k in range(len(cuts))) + f"amix=inputs={len(cuts) + 1}:normalize=0:duration=first:dropout_transition=0[aout]")
    else:                                                            # 音の無い遷移だけ（色に溶ける・重ねて溶かす）
        fl.append("[ca]anull[aout]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for f in list(vids) + list(parts):                               # 映像は加工したビート、音は元のビート
        cmd += ["-i", str(f)]
    cmd += (["-i", str(SFX)] if cuts else []) + ["-filter_complex", ";".join(fl), "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
            "-movflags", "+faststart", str(out)]
    FF.run(cmd)


def join_clips(files, used, keeps, ep, short, out):
    """ビートの動画 files（つなぐ順。used＝それぞれのビート、keeps＝残す秒）を 1 本にして out に書く（server._join_build と、回を「編集し直す」shot.reedit が使う）。
    形式（映像の大きさ・コマ数・音声）が全部同じで切り詰めも無ければ変換せずにつなぐ（数秒）。違うものが混じれば、いちばん多い大きさ・24 コマ・48 kHz にそろえてからつなぐ（音声の無い動画には無音を足す）。
    short（Shot）なら場面の変わり目の遷移と回想の見え方を入れる"""
    import collections
    import os
    import tempfile
    cuts = [c or {} for c in used]
    marks = plan(ep, cuts) if short else [None] * len(files)          # 場面の変わり目（場所・時間）に遷移
    mem = memory_flags(ep, cuts) if short else []                     # 回想のビートの見え方
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        td = Path(td)

        def sig(f):
            v, a = FF.streams(f)
            return (v and (v.get("codec_name"), v.get("width"), v.get("height"), v.get("r_frame_rate"), v.get("pix_fmt")),
                    a and (a.get("codec_name"), a.get("sample_rate"), a.get("channels")))
        sigs = [sig(f) for f in files]
        same = all(x == sigs[0] for x in sigs) and sigs[0][1] is not None
        durs = [float(FF.duration(f) or 0) for f in files]
        cut_tail = any(k < d - 0.01 for k, d in zip(keeps, durs))
        parts = files
        if not same or cut_tail:                                      # そろえる：大きさ・コマ数・音声（無ければ無音を足す）
            sizes = collections.Counter((int(x[0][1] or 0), int(x[0][2] or 0)) for x in sigs if x[0])   # いちばん多い大きさにそろえる（同数なら大きい方）
            w, h = max(sizes.items(), key=lambda kv: (kv[1], kv[0][0] * kv[0][1]))[0] if sizes else (720, 1280)
            w, h = (w or 720) // 2 * 2, (h or 1280) // 2 * 2
            parts = []
            for i, f in enumerate(files):
                dst = td / f"part_{i:03d}.mp4"
                vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p"
                lim = ["-t", f"{keeps[i]:.3f}"] if keeps[i] < durs[i] - 0.01 else []
                if sigs[i][1] is not None:
                    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), *lim, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                           "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k", str(dst)]
                else:
                    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest", *lim,
                           "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k", str(dst)]
                FF.run(cmd)
                parts.append(dst)
        tmp = td / "joined.mp4"
        if any(marks[1:]) or any(mem):
            join(parts, marks, tmp, td, mem)
        else:
            lst = td / "list.txt"
            lst.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8")
            FF.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0:v", "-map", "0:a", "-c:v", "copy",   # 映像はそのまま
                    "-af", FF.AUDIO_SYNC, "-c:a", "aac", "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart", str(tmp)])   # 音声は継ぎ目の重なりを落として時刻にそろえる
        os.replace(tmp, out)
    return out
