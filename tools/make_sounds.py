"""いいね促しの心臓の音と、寄って飛ぶ遷移の「シュッ」を合成する。標準ライブラリだけで作る（外部の音源は使わない）。
出力：motto_studio/endcards/heartbeat.wav（4 秒）・motto_studio/se/swish.wav（0.3 秒）。48 kHz・ステレオ・16 bit。
心臓の鼓動の時刻は likecard.py の BEAT0・BEAT・DUB と同じ（最初の鼓動 0.13 秒、間隔 0.9 秒、ドクンの 2 拍目は 0.28 秒後）。
使い方：python3 tools/make_sounds.py"""
import math
import random
import struct
import wave
from pathlib import Path

SR = 48000
ROOT = Path(__file__).resolve().parent.parent / "Motto Studio"
BEAT0, BEAT, DUB = 0.13, 0.9, 0.28


def write(path, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max(1e-9, max(abs(s) for s in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        frames = bytearray()
        for s in samples:
            v = int(max(-1.0, min(1.0, s / peak * 0.9)) * 32767)
            frames += struct.pack("<hh", v, v)
        w.writeframes(bytes(frames))


def thump(t, freq, decay):
    """低い胴の鳴り：少し下がる音程の正弦波を速く減衰させる"""
    if t < 0:
        return 0.0
    f = freq * (1 + 0.6 * math.exp(-t / 0.02))
    return math.sin(2 * math.pi * f * t) * min(1.0, t / 0.004) * math.exp(-t / decay)


def heartbeat(sec=4.0):
    out = []
    beats = [BEAT0 + i * BEAT for i in range(int(sec / BEAT) + 1)]
    for i in range(int(SR * sec)):
        t = i / SR
        v = 0.0
        for b in beats:
            v += thump(t - b, 55.0, 0.07) + 0.7 * thump(t - b - DUB, 48.0, 0.06)
        out.append(v)
    return out


def swish(sec=0.3, seed=7):
    """風を切る音：ざらざらした音を、響きの山が低い所から高い所へ上がって下がる帯で通す"""
    rnd = random.Random(seed)
    x1 = x2 = y1 = y2 = 0.0
    out = []
    n = int(SR * sec)
    for i in range(n):
        u = i / n
        f = 500.0 + 3500.0 * math.sin(math.pi * u) ** 2
        q = 2.0
        w0 = 2 * math.pi * f / SR
        al = math.sin(w0) / (2 * q)
        b0, b2, a0, a1, a2 = al, -al, 1 + al, -2 * math.cos(w0), 1 - al
        x = rnd.uniform(-1, 1)
        y = (b0 * x + b2 * x2 - a1 * y1 - a2 * y2) / a0
        x2, x1, y2, y1 = x1, x, y1, y
        out.append(y * math.sin(math.pi * u) ** 1.5)
    return out


if __name__ == "__main__":
    write(ROOT / "endcards" / "heartbeat.wav", heartbeat())
    write(ROOT / "se" / "swish.wav", swish())
    print("ok")
