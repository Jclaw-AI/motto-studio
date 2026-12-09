"""途中でいいねを促すモーショングラフィックス（最後の呼びかけ endcard.py と同じ作り）。
背景＝直前のダイジェスト（白黒・早回し）を ffmpeg で 1 コマずつ取り出し、Pillow で上に描いて ffmpeg に戻す。
流れ（基準 4 秒。心臓の音の鼓動＝0.13 秒から 0.9 秒ごと、ドクとンは 0.28 秒差 に合わせる）：
  0.00〜0.35 画面がわずかに引きながら暗くなり、周りが暗く
  0.05〜0.40 白い線のハートが少し行き過ぎて戻る大きさで出る。以後、鼓動ごとに脈打つ
  0.25〜     文字が 1 文字ずつ下から浮かぶ
  0.75〜1.03 指の印が右下からハートへ近づき、2 回目の鼓動（ドク・ン）に合わせて 2 回タップ
  1 回目     ハートが中心から赤く満ち、波紋
  2 回目     ハートが大きく弾み、小さなハートと光が飛び散る
  以後       鼓動ごとに画面全体がわずかに脈打ち、周りが赤く光る。小さなハートが下から舞い上がる
短い（2.4 秒未満）ときはタップを前に寄せる（鼓動とはずれる）。"""
import math
import random
import subprocess

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_BLACK = "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc"
SS = 2                                                                 # 2 倍で描いて縮める（角を滑らかに）
_fonts = {}


def _plain(s):
    """強調の印 [ ] を外した文"""
    return s.replace("[", "").replace("]", "")


def _wrap(text, font, width):
    """手で入れた改行はそのまま、はみ出す行だけ真ん中あたりで折る"""
    out = []
    for para in str(text or "").split("\n"):
        while para and font.getlength(_plain(para)) > width:
            cut = max(1, len(para) // 2)
            out.append(para[:cut])
            para = para[cut:]
        if para:
            out.append(para)
    return "\n".join(out)


def _font(path, size):
    k = (path, size)
    if k not in _fonts:
        _fonts[k] = ImageFont.truetype(path, size, index=0)
    return _fonts[k]


def _c01(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _p(t, a, b):
    return _c01((t - a) / (b - a)) if b > a else float(t >= a)


def _out3(x):                                                        # ゆっくり止まる
    x = _c01(x)
    return 1 - (1 - x) ** 3


def _inout(x):                                                       # ゆっくり始めてゆっくり止まる
    x = _c01(x)
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def _back(x, s=1.9):                                                 # 少し行き過ぎて戻る
    x = _c01(x)
    return 1 + (s + 1) * (x - 1) ** 3 + s * (x - 1) ** 2


def _text_layer(lines, font, efont, spacing=1.28):
    """複数行の文字の位置（行ごとに中央そろえ）。[ ] で囲んだ所は強調（efont の大きさ・EMPH の色。行をまたいでもよい）。
    返り値 [(文字, x, y, 強調か)] と高さ。大きい字のある行は、字の下の線（ベースライン）をそろえて、そのぶん行を高くする"""
    out, y, emph = [], 0, False
    asc, easc = font.getmetrics()[0], efont.getmetrics()[0]
    for line in lines:
        segs = []
        for ch in line:
            if ch in "[]":
                emph = ch == "["
                continue
            segs.append((ch, emph))
        top = easc - asc if any(e for _, e in segs) else 0
        x = (W - sum((efont if e else font).getlength(ch) for ch, e in segs)) / 2
        for ch, e in segs:
            out.append((ch, x, y + (0 if e else top), e))
            x += (efont if e else font).getlength(ch)
        y += int(font.size * spacing) + top
    return out, y


def _draw_chars(canvas, chars, font, efont, y0, t, start, step, rise, dur, alpha_mul=1.0):
    """文字を 1 文字ずつ下から浮かばせる（影つき。強調の文字は efont・EMPH の色）"""
    if not chars:
        return
    pad = 40
    lay = Image.new("RGBA", (W, int(max(c[2] for c in chars) + efont.size * 1.6) + rise + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    any_drawn = False
    for i, (ch, x, y, e) in enumerate(chars):
        p = _out3(_p(t, start + step * i, start + step * i + dur))
        if p <= 0:
            continue
        any_drawn = True
        d.text((x, pad + y + (1 - p) * rise), ch, font=efont if e else font, fill=(EMPH if e else (255, 255, 255)) + (int(255 * p * alpha_mul),))
    if not any_drawn:
        return
    sh = Image.new("RGBA", lay.size, (0, 0, 0, 0))
    sh.putalpha(lay.getchannel("A").point(lambda v: int(v * 0.55)).filter(ImageFilter.GaussianBlur(7)))
    canvas.alpha_composite(sh, (0, int(y0 - pad + 4)))
    canvas.alpha_composite(lay, (0, int(y0 - pad)))


W, H, FPS, SR = 1080, 1920, 30, 48000                                 # 9:16 縦型（ショート動画の標準）
V_ARGS = ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"]
A_ARGS = ["-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2"]
BEAT0, BEAT, DUB = 0.13, 0.9, 0.28                                     # 心臓の音（se/like/heartbeat.wav）の鼓動の時刻
HEART = 300                                                            # 大きなハートの幅（px）
EMPH, EMPH_SCALE = (255, 214, 10), 1.25                                # 文の [ ] で囲んだ所の色（飛び散る光の黄色と同じ）と大きさ（「2回タップ」などの呼びかけを目立たせる）


def _heart_pts(size, inset=0.0):
    """ハートの輪郭の点（size 四方の中に収まる。inset で内側に縮める）"""
    pts = []
    for i in range(240):
        a = 2 * math.pi * i / 240
        x = 16 * math.sin(a) ** 3
        y = -(13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a))
        pts.append((x, y))
    sc = (size * (1 - inset)) / 34.5
    cx, cy = size / 2, size * 0.53
    return [(cx + x * sc, cy + y * sc) for x, y in pts]


def _heart_mask(size):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).polygon(_heart_pts(size), fill=255)
    return m


def _heart_fill(size, top=(255, 96, 126), bottom=(226, 18, 58)):
    """赤いハート（縦のグラデーション＋左上に光）。2 倍で描いて縮める"""
    s = size * SS
    g = Image.new("RGBA", (s, s))
    d = ImageDraw.Draw(g)
    for y in range(s):
        k = y / (s - 1)
        d.line([(0, y), (s, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3)) + (255,))
    hl = Image.new("L", (s, s), 0)
    ImageDraw.Draw(hl).ellipse([s * 0.18, s * 0.14, s * 0.46, s * 0.38], fill=95)
    white = Image.new("RGBA", (s, s), (255, 255, 255, 0))
    white.putalpha(hl.filter(ImageFilter.GaussianBlur(s * 0.04)))
    g = Image.alpha_composite(g, white)
    g.putalpha(_heart_mask(s))
    return g.resize((size, size), Image.LANCZOS)


def _heart_outline(size, width=15):
    """白い線のハート"""
    s = size * SS
    m = Image.new("L", (s, s), 0)
    pts = _heart_pts(s, inset=width * SS / s)
    ImageDraw.Draw(m).line(pts + [pts[0]], fill=255, width=width * SS, joint="curve")
    im = Image.new("RGBA", (s, s), (255, 255, 255, 0))
    im.putalpha(m)
    return im.resize((size, size), Image.LANCZOS)


def _glow(size, color, blur):
    """ハートの形のにじむ光（余白つき）"""
    pad = blur * 3
    m = Image.new("L", (size + pad * 2, size + pad * 2), 0)
    m.paste(_heart_mask(size), (pad, pad))
    g = Image.new("RGBA", m.size, color + (0,))
    g.putalpha(m.filter(ImageFilter.GaussianBlur(blur)))
    return g


def _vignette(color):
    """周りの色の層（中央は透明）"""
    import numpy as np
    yy, xx = np.mgrid[0:H // 4, 0:W // 4].astype("float32")
    dx = (xx - W / 8) / (W / 8)
    dy = (yy - H / 8) / (H / 8)
    d = np.sqrt(dx * dx + dy * dy)
    a = np.clip((d - 0.5) / 0.8, 0, 1) ** 1.4 * 255
    layer = Image.new("RGBA", (W, H), color + (0,))
    layer.putalpha(Image.fromarray(a.astype("uint8"), "L").resize((W, H), Image.BILINEAR))
    return layer


def _fade(im, a):
    if a >= 0.999:
        return im
    im = im.copy()
    im.putalpha(im.getchannel("A").point(lambda v: int(v * a)))
    return im


def _paste_c(fr, im, cx, cy, scale=1.0, alpha=1.0):
    """中心 (cx, cy) に scale 倍・不透明度 alpha で重ねる"""
    if alpha <= 0.01 or scale <= 0.01:
        return
    if abs(scale - 1) > 0.002:
        im = im.resize((max(2, int(im.width * scale)), max(2, int(im.height * scale))), Image.BILINEAR)
    fr.alpha_composite(_fade(im, alpha), (int(cx - im.width / 2), int(cy - im.height / 2)))


def _pulse(t, beats):
    """鼓動の強さ（0〜1）：ドクで 1、ンで 0.6、すぐに減る"""
    v = 0.0
    for b in beats:
        for at, amp in ((b, 1.0), (b + DUB, 0.6)):
            x = t - at
            if 0 <= x < 0.5:
                v = max(v, amp * min(1.0, x / 0.03) * math.exp(-x * 9))
    return v


def render(dest, bg_cmd, text, seconds=4.0, sound=None, pop=None, log=None):
    """dest に 1080×1920・seconds 秒の動画を書く。bg_cmd＝背景のコマ（rgb24・W×H）を標準出力に出す ffmpeg の命令。
    sound＝重ねる効果音、pop＝タップの音（心臓の音のときは鼓動がタップの音を兼ねるので None）"""
    seconds = max(1.0, min(5.0, float(seconds)))
    n = int(round(seconds * FPS))
    k = min(1.0, seconds / 4.0)
    T = lambda x: x * k
    beats = [BEAT0 + BEAT * i for i in range(8) if BEAT0 + BEAT * i < seconds]
    tap1 = BEAT0 + BEAT if seconds >= 2.4 else seconds * 0.38          # 2 回目の鼓動（ドク・ン）でタップ
    tap2 = tap1 + (DUB if seconds >= 2.4 else seconds * 0.1)

    f1 = _font(FONT_BLACK, 86)
    fe = _font(FONT_BLACK, int(86 * EMPH_SCALE))
    lines = [x for x in _wrap(text, f1, 960).split("\n") if x]
    chars, th = _text_layer(lines, f1, fe)
    block = HEART + 80 + th
    hy = int(H * 0.47 - block / 2 + HEART / 2)                          # ハートの中心
    ty = hy + HEART // 2 + 80                                           # 文字の上端
    hx = W // 2

    outline = _heart_outline(HEART)
    fill = _heart_fill(HEART)
    glow_w = _glow(HEART, (255, 255, 255), 18)
    glow_r = _glow(HEART, (255, 30, 70), 40)
    vig_dark = _vignette((0, 0, 0))
    vig_red = _vignette((200, 0, 40))
    minis = [_heart_fill(sz, *c) for sz, c in ((44, ((255, 96, 126), (226, 18, 58))), (60, ((255, 140, 170), (240, 60, 110))),
                                                (36, ((255, 255, 255), (255, 214, 226))), (52, ((255, 96, 126), (226, 18, 58))))]
    rnd = random.Random(7)
    burst = [(-math.pi / 2 + rnd.uniform(-1.5, 1.5), rnd.uniform(160, 320), rnd.randrange(len(minis)), rnd.uniform(0.6, 1.1), rnd.uniform(-25, 25)) for _ in range(14)]
    floaters = [(rnd.uniform(0.08, 0.92) * W, rnd.uniform(tap2 + 0.05, max(tap2 + 0.1, seconds - 0.4)), rnd.uniform(1.4, 2.2), rnd.randrange(len(minis)),
                 rnd.uniform(0.6, 1.2), rnd.uniform(0, 6.28)) for _ in range(16)]

    src = subprocess.Popen(bg_cmd, stdout=subprocess.PIPE, stderr=open(log, "a") if log else subprocess.DEVNULL)
    out = subprocess.Popen(_ffmpeg_cmd(dest, seconds, sound, pop, (tap1, tap2) if pop else ()), stdin=subprocess.PIPE,
                           stdout=subprocess.DEVNULL, stderr=open(log, "a") if log else subprocess.DEVNULL)
    size = W * H * 3
    last = None
    try:
        for i in range(n):
            t = i / FPS
            raw = src.stdout.read(size)
            if len(raw) == size:
                last = raw
            elif last is None:
                raise RuntimeError("背景のダイジェストを読めませんでした")
            bg = Image.frombytes("RGB", (W, H), last)
            pu = _pulse(t, beats) if t >= tap1 else 0.0                  # 画面全体の脈はタップのあとから
            e = _out3(_p(t, 0, T(0.35)))
            z = 1.05 - 0.05 * e + 0.012 * pu                            # わずかに引いて落ち着き、鼓動で少し寄る
            cw, ch = W / z, H / z
            fr = bg.resize((W, H), Image.BILINEAR, box=((W - cw) / 2, (H - ch) / 2, (W + cw) / 2, (H + ch) / 2))
            fr = Image.blend(fr, Image.new("RGB", (W, H), (0, 0, 0)), 0.38 * e).convert("RGBA")
            fr.alpha_composite(_fade(vig_dark, 0.85 * e))
            liked = _p(t, tap1, tap1 + 0.18)
            if t >= tap1:
                fr.alpha_composite(_fade(vig_red, 0.25 + 0.55 * pu))
            # 下から舞い上がる小さなハート
            for x0, st, life, mi, sc, ph in floaters:
                q = (t - st) / life
                if 0 < q < 1:
                    x = x0 + 40 * math.sin(ph + q * 5)
                    y = H * 0.98 - q * H * 0.62
                    _paste_c(fr, minis[mi], x, y, sc * (0.6 + 0.4 * _out3(q * 4)), 0.85 * _c01(q * 6) * (1 - _p(q, 0.6, 1)))
            # 大きなハート
            ap = _p(t, T(0.05), T(0.40))
            if ap > 0:
                hb = _pulse(t, beats)
                s = (0.4 + 0.6 * _back(ap)) * (1 + 0.09 * hb)
                kick = _p(t, tap2, tap2 + 0.35)                         # 2 回目のタップで大きく弾む
                s *= 1 + 0.22 * math.sin(math.pi * kick) * (1 - kick * 0.3) if 0 < kick < 1 else 1
                press = max(0.0, 1 - min(abs(t - tap1), abs(t - tap2)) / 0.07)
                s *= 1 - 0.06 * press
                a = _c01(ap * 2.5)
                if liked > 0:
                    _paste_c(fr, glow_r, hx, hy, s, a * (0.55 + 0.45 * hb) * liked)
                else:
                    _paste_c(fr, glow_w, hx, hy, s, a * 0.35)
                _paste_c(fr, outline, hx, hy, s, a * (1 - liked))
                if liked > 0:                                           # 中心から赤く満ちる
                    _paste_c(fr, fill, hx, hy, s * (0.25 + 0.75 * _back(liked, 1.4)), a)
            # 波紋
            for tp in (tap1, tap2):
                pr = _p(t, tp, tp + 0.45)
                if 0 < pr < 1:
                    rr = 60 + 260 * _out3(pr)
                    ImageDraw.Draw(fr, "RGBA").ellipse([hx - rr, hy - rr, hx + rr, hy + rr], outline=(255, 255, 255, int(170 * (1 - pr))), width=7)
            # 飛び散るハートと光
            pb = _p(t, tap2, tap2 + 0.8)
            if 0 < pb < 1:
                for ang, dist, mi, sc, rot in burst:
                    d = dist * _out3(pb)
                    x, y = hx + math.cos(ang) * d, hy + math.sin(ang) * d * 0.85 - 60 * pb
                    im = minis[mi].rotate(rot, resample=Image.BICUBIC, expand=True)
                    _paste_c(fr, im, x, y, sc * (0.5 + 0.5 * _out3(pb * 3)), 1 - _p(pb, 0.55, 1))
                dr = ImageDraw.Draw(fr, "RGBA")
                for j in range(12):
                    ang = j * math.pi / 6 + 0.26
                    d = 120 + 150 * _out3(pb)
                    x, y = hx + math.cos(ang) * d, hy + math.sin(ang) * d
                    r = 8 * (1 - pb) + 2
                    col = (255, 214, 10) if j % 2 else (255, 255, 255)
                    dr.ellipse([x - r, y - r, x + r, y + r], fill=col + (int(240 * (1 - pb)),))
            # 文字
            _draw_chars(fr, chars, f1, fe, ty, t, T(0.25), T(0.03), 30, T(0.34))
            # 指の印（2 回タップ）
            _draw_finger(fr, t, tap1, tap2, hx + HEART * 0.16, hy + HEART * 0.12, T)
            out.stdin.write(fr.convert("RGB").tobytes())
    finally:
        out.stdin.close()
        rc = out.wait()
        src.kill()
        src.wait()
    if rc != 0:
        raise RuntimeError("いいね促しの動画を作れませんでした（ffmpeg）")
    return dest


def _draw_finger(fr, t, tap1, tap2, tx, ty, T):
    """右下から近づいて 2 回タップする白い丸（押すと少し小さく、離れると消える）"""
    start = max(0.0, tap1 - 0.3)
    if not (start <= t <= tap2 + 0.35):
        return
    pm = _inout(_p(t, start, tap1))
    sx, sy = W * 0.82, H * 0.80
    x, y = sx + (tx - sx) * pm, sy + (ty - sy) * pm
    press = max(0.0, 1 - min(abs(t - tap1), abs(t - tap2)) / 0.07)
    lift = 0.0 if t < tap2 else _out3(_p(t, tap2 + 0.1, tap2 + 0.35))
    r = 46 * (1 - 0.25 * press) * (1 - lift)
    fade = _c01(_p(t, start, start + 0.1)) * (1 - lift)
    if r < 1 or fade <= 0:
        return
    d = Image.new("RGBA", (220, 220), (0, 0, 0, 0))
    dd = ImageDraw.Draw(d)
    dd.ellipse([110 - r - 4, 110 - r + 8, 110 + r + 4, 110 + r + 16], fill=(0, 0, 0, int(80 * fade)))
    d = d.filter(ImageFilter.GaussianBlur(6))
    dd = ImageDraw.Draw(d)
    dd.ellipse([110 - r, 110 - r, 110 + r, 110 + r], fill=(255, 255, 255, int(225 * fade)))
    dd.ellipse([110 - r * 0.55, 110 - r * 0.55, 110 + r * 0.55, 110 + r * 0.55], fill=(235, 235, 240, int(255 * fade)))
    fr.alpha_composite(d, (int(x - 110), int(y - 110)))


def _ffmpeg_cmd(dest, seconds, sound, pop, ats):
    """コマ（標準入力の rgb24）＋無音＋効果音＋タップの音（ats の時刻ごと）を 1 本に"""
    cmd = ["ffmpeg", "-hide_banner", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
           "-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"]
    mix, idx, fc = ["[1:a]"], 2, []
    if sound:
        cmd += ["-i", str(sound)]
        fc.append(f"[{idx}:a]aformat=sample_rates={SR}:channel_layouts=stereo,volume=-4dB[s{idx}]")
        mix.append(f"[s{idx}]")
        idx += 1
    for at in ats:
        ms = int(round(at * 1000))
        cmd += ["-i", str(pop)]
        fc.append(f"[{idx}:a]aformat=sample_rates={SR}:channel_layouts=stereo,volume=-8dB,adelay={ms}|{ms}[s{idx}]")
        mix.append(f"[s{idx}]")
        idx += 1
    fc.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0[a]")
    return cmd + ["-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[a]", "-t", f"{seconds:.3f}"] + V_ARGS + A_ARGS + ["-movflags", "+faststart", str(dest)]
