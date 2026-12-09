"""全自動の「制作の準備」が終わった所で、その話の行の秒の合計を数え、下限〜上限の外なら全自動を止める（動画を作る前に止める）。
素の依頼で作る手順で使う。
使い方:  .venv/bin/python tools/len_guard.py <slug> <話の id> [上限の秒=172] [下限の秒=156]
  全自動を始めてから裏で動かす。結果は 1 行（「続ける：…」か「止めた：…」）。
  完成した動画は 2 分 30 秒〜3 分（150〜180 秒）に必ず収める。完成の長さは行の秒の合計の 0.98〜1.03 倍だった（実測：146→151 秒・148→148 秒）ので、行の秒は 156〜172 秒にそろえる。"""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from motto_studio import project as P  # noqa: E402

slug, ep_id = sys.argv[1], sys.argv[2]                                   # 作品と話
limit = float(sys.argv[3]) if len(sys.argv) > 3 else 172.0               # 上限の秒（完成が 3 分を切るように）
floor = float(sys.argv[4]) if len(sys.argv) > 4 else 156.0               # 下限の秒（完成が 2 分 30 秒を切らないように）
for _ in range(720):                                                     # 最長 2 時間
    pj = P.load(slug)
    ep = next(e for e in pj["episodes"] if e["id"] == ep_id)
    ap = pj.get("autopilot") or {}
    log = " ".join(x.get("text", "") for x in ap.get("log") or [])
    if f"第 {ep['n']} 話：プロンプトを書くよう" in log:                  # 制作の準備が終わり、仕上げに入った
        total = sum(P.line_seconds(l) for sc in ep.get("scenes") or [] for l in sc["lines"])
        cuts = [c for c in pj["cuts"] if c.get("episode") == ep_id]
        if total > limit or total < floor:
            subprocess.run([sys.executable, "-m", "motto_studio", "autopilot", slug, "--stop"], cwd=str(ROOT))
            print(f"止めた：行の秒の合計 {total:.0f} 秒（{floor:.0f}〜{limit:.0f} の外）・ビート {len(cuts)}")
        else:
            print(f"続ける：行の秒の合計 {total:.0f} 秒（{floor:.0f}〜{limit:.0f} の中）・ビート {len(cuts)}")
        sys.exit(0)
    if ap.get("stage") in ("stopped", "done") and ap.get("log"):
        print("全自動が先に終わった／止まった：", ap.get("stage"), ap.get("reason"))
        sys.exit(0)
    time.sleep(10)
print("2 時間たっても制作の準備が終わらない")
