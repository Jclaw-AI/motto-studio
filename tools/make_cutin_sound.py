"""カットインの効果音「ふぉん！」を作る（「キラーン」より力のある、風を切る音）。
標準ライブラリだけで合成する（生成サービスは使わない）。出力：motto_studio/endcards/cutin_fon.wav（48 kHz・ステレオ・16 bit・1.0 秒）。
音の作り：風を切る音（ざらざらした音を、高い所から低い所へ響きの山が下がる帯で通す）＋胴の鳴り（低く下がる音）＋短い残響。
使い方：python3 tools/make_cutin_sound.py"""
import math
import random
import struct
import wave
from pathlib import Path

SR = 48000                                                           # 標本化の周波数
SEC = 1.0                                                            # 長さ（カットインと同じ 1 秒）
OUT = Path(__file__).resolve().parent.parent / "Motto Studio" / "endcards" / "cutin_fon.wav"


def env(t, attack, decay):
    """attack 秒で立ち上がり、decay 秒の速さで消えていく音量"""
    if t < 0:
        return 0.0
    return min(1.0, t / attack) * math.exp(-max(0.0, t - attack) / decay)


def whoosh(seed):
    """風を切る音：ざらざらした音を、響きの山が 1800 Hz → 350 Hz へ下がる帯（二次の帯域フィルター）で通す"""
    rnd = random.Random(seed)
    x1 = x2 = y1 = y2 = 0.0
    out = []
    for i in range(int(SR * SEC)):
        t = i / SR
        f = 350.0 + (1800.0 - 350.0) * math.exp(-t / 0.12)           # 響きの山が下がる（「ふぉ」→「ん」）
        q = 3.5
        w0 = 2 * math.pi * f / SR
        al = math.sin(w0) / (2 * q)
        b0, b2, a0, a1, a2 = al, -al, 1 + al, -2 * math.cos(w0), 1 - al
        x = rnd.uniform(-1, 1)
        y = (b0 * x + b2 * x2 - a1 * y1 - a2 * y2) / a0
        x2, x1, y2, y1 = x1, x, y1, y
        out.append(y * env(t, 0.025, 0.17))                          # 「ふ」で少しふくらんで、すぐ引く
    return out


def body():
    """胴の鳴り：330 Hz → 150 Hz へ下がる低い音（倍音を少し）。少し歪ませて押し出しを出す"""
    out, ph = [], 0.0
    for i in range(int(SR * SEC)):
        t = i / SR
        f = 150.0 + 180.0 * math.exp(-t / 0.09)
        ph += 2 * math.pi * f / SR
        s = math.sin(ph) + 0.35 * math.sin(2 * ph) + 0.12 * math.sin(3 * ph)
        out.append(math.tanh(1.6 * s) * env(t, 0.008, 0.2))
    return out


def reverb(sig, mix=0.22):
    """短い残響（遅れの違う 4 つの返りを重ねる）"""
    outs = list(sig)
    for d_ms, g in ((29.7, 0.55), (37.1, 0.5), (41.1, 0.45), (43.7, 0.4)):
        d = int(SR * d_ms / 1000)
        buf = [0.0] * len(sig)
        for i in range(len(sig)):
            buf[i] = sig[i] + (g * buf[i - d] if i >= d else 0.0)
        for i in range(len(sig)):
            outs[i] += mix * 0.25 * buf[i]
    return outs


def main():
    b = body()
    chans = []
    for seed in (11, 23):                                            # 左右で別のざらざら（広がり）
        w = whoosh(seed)
        mono = [0.9 * w[i] / 0.08 + 0.55 * b[i] for i in range(len(b))]   # 帯を通した音は小さいので持ち上げる
        mono = reverb(mono)
        n = len(mono)
        chans.append([v * min(1.0, (n - 1 - i) / (0.06 * SR)) for i, v in enumerate(mono)])   # 終わりの 0.06 秒で消す
    peak = max(abs(v) for c in chans for v in c) or 1.0
    g = 10 ** (-3 / 20) / peak                                       # いちばん大きい所を -3 dBFS にそろえる
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUT), "wb") as wv:
        wv.setnchannels(2)
        wv.setsampwidth(2)
        wv.setframerate(SR)
        wv.writeframes(b"".join(struct.pack("<hh", int(l * g * 32767), int(r * g * 32767)) for l, r in zip(*chans)))
    print(OUT)


if __name__ == "__main__":
    main()
