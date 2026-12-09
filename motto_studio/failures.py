"""生成できなかった記録（以降の改善に役立てるため）。
全作品で 1 つの記録 projects/_gen_failures.jsonl（1 行 1 件）。作品を消しても・ビートを並べ替えても残る。
  kind "failed"  … 動画の生成が失敗した 1 回ごと（video.py。同じ文で台を回した分も 1 回ずつ）。送った文の全文・どこで（送り先）・理由
  kind "gave_up" … 全自動・一括生成がそのビートをあきらめたとき（server._unattended_step）。理由・言い換えの巡
見る：python -m motto_studio failures（summary() を使う）"""
import collections
import fcntl
import json
import re
from datetime import datetime, timedelta

from . import project as P


def _file():
    return P.PROJECTS_DIR / "_gen_failures.jsonl"


def machine_of(entry):
    """どこで作ったか：送り先の endpoint の頭（openai など）"""
    ep = str(entry.get("endpoint") or "")
    return ep.split(":")[0] if ":" in ep else (entry.get("model") or "?")


def reason_of(error):
    """理由の分類（数えるための短い名前。中身は error に全文が残る）"""
    t = str(error or "")
    for name, pat in (("ブロック", r"ブロック|blocked|content[ _]policy|safety"),
                      ("受付のエラー", r"受付でエラー|HTTP 5\d\d"), ("届かない", r"届きません|timed out|Connection|urlopen error|接続"),
                      ("上限", r"limit|上限"), ("時間切れ", r"時間切れ|応答なし|stalled"), ("送る前の検証", r"生成前の検証|送る前に止まり")):
        if re.search(pat, t, re.I):
            return name
    return "その他"


def record(kind, **fields):
    """1 件を書き足す。記録の失敗で生成を止めない"""
    row = {"at": P.now_iso(), "kind": kind} | fields
    try:
        with open(_file(), "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)                                   # 行が長い（送った文の全文）ので、同時に書いても混ざらないように
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[失敗の記録] 書けませんでした：{e}", flush=True)


def record_failed(project, cut, entry, error):
    """動画の生成が 1 回失敗した（video.py から）"""
    acc = None
    record("failed", slug=project.get("slug"), title=project.get("title_ja") or project.get("title"), ep=cut.get("episode"),
           n=cut.get("n"), beat=P.beat_label(project, cut["n"]), model=entry.get("model"), machine=machine_of(entry), account=acc,
           status=entry.get("status"), reason="ブロック" if entry.get("status") == "blocked" else reason_of(error), error=str(error)[:2000], seconds=entry.get("seconds"),
           resolution=entry.get("resolution"), attempts=entry.get("attempts"), entry=entry.get("id"), prompt=entry.get("prompt_sent"))


def read(days=None):
    f = _file()
    if not f.exists():
        return []
    since = (datetime.now() - timedelta(days=days)).isoformat() if days else ""
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("at", "") >= since:
            out.append(r)
    return out


def summary(days=7):
    """直近 days 日の失敗を数える（理由別・送り先別）と、あきらめたビートの一覧"""
    rows = read(days)
    failed = [r for r in rows if r.get("kind") == "failed"]
    where = lambda r: r.get("machine") + (f" {r['account']}" if r.get("account") is not None else "")
    return {"days": days, "failed": len(failed),
            "by_reason": collections.Counter(r.get("reason") for r in failed).most_common(),
            "by_machine": collections.Counter(where(r) for r in failed).most_common(),
            "gave_up": [{k: r.get(k) for k in ("at", "slug", "title", "beat", "reason", "accounts", "rounds", "attempts")}
                        for r in rows if r.get("kind") == "gave_up"]}
