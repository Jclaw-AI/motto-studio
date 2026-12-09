"""static/pwa/ のアイコン（ホーム画面に置くとき用）を作る：グラデーションの角丸に白いカチンコ風の再生マーク
使い方：python tools/pwa_icons_build.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "static" / "pwa"
C0, C1, C2 = (47, 123, 255), (106, 92, 255), (182, 92, 255)   # --brand-grad と同じ 3 色


def _grad(n):
    im = Image.new("RGB", (n, n))
    px = im.load()
    for y in range(n):
        for x in range(n):
            t = (x + y) / (2 * (n - 1))
            a, b, u = (C0, C1, t / 0.55) if t < 0.55 else (C1, C2, (t - 0.55) / 0.45)
            px[x, y] = tuple(round(a[i] + (b[i] - a[i]) * u) for i in range(3))
    return im


def icon(n, maskable=False):
    s = 4                                                      # 4 倍で描いて縮める（縁をなめらかに）
    N = n * s
    bg = _grad(N // 4).resize((N, N), Image.BICUBIC)
    mask = Image.new("L", (N, N), 0)
    d = ImageDraw.Draw(mask)
    if maskable:
        d.rectangle([0, 0, N, N], fill=255)                    # maskable は端末が切り抜くので全面
    else:
        d.rounded_rectangle([0, 0, N - 1, N - 1], radius=int(N * 0.225), fill=255)
    out = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    out.paste(bg, (0, 0), mask)
    g = ImageDraw.Draw(out)
    k = 0.62 if maskable else 0.78                             # 中の絵の大きさ（maskable は安全域の中に）
    cx, cy, r = N / 2, N / 2, N * k / 2
    w = int(N * 0.045)
    g.rounded_rectangle([cx - r * 0.82, cy - r * 0.62, cx + r * 0.82, cy + r * 0.62], radius=int(r * 0.22), outline=(255, 255, 255, 255), width=w)
    t = r * 0.30
    g.polygon([(cx - t * 0.75, cy - t), (cx - t * 0.75, cy + t), (cx + t * 1.05, cy)], fill=(255, 255, 255, 255))
    return out.resize((n, n), Image.LANCZOS)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, n, m in (("icon-192", 192, False), ("icon-512", 512, False), ("icon-maskable-512", 512, True), ("apple-touch-icon", 180, True)):
        im = icon(n, m)
        if name == "apple-touch-icon":
            im = im.convert("RGB")                             # iOS は透過を黒くするので不透明に
        im.save(OUT / f"{name}.png", optimize=True)
        print(name, n)


if __name__ == "__main__":
    main()
