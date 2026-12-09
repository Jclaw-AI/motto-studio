"""総覧の「指標」：近 7 日の産量・失敗の理由・時間帯。
できた数は使用量（usage の gen.video）、失敗は生成できなかった記録（failures.py の kind "failed"）から数える。
画面は GET /api/overview/metrics（管理者）。全作品の記録を読むので 60 秒おぼえる"""
import datetime
import json
import re
import time

from . import failures as FL
from . import project as P

CACHE_SEC = 60
_cache = {"at": 0.0, "val": None}


def reason_key(err):
    """失敗の文 → まとめる見出し（「：」「（」より前、40 文字まで）"""
    s = re.sub(r"^shot\d+-\w+(\.mp4)?\s*[—:：\-]*\s*", "", str(err or "").strip())   # 理由の前にショットの名前だけ付く返事がある
    s = re.split(r"[：:（(]", s, maxsplit=1)[0].strip()
    return (s or "不明")[:40]


def compute(now=None, video_rows=None, failed_rows=None, titles=None):
    """video_rows＝使用量の gen.video の [(at 文字列, provider)]。failed_rows＝失敗の記録（無ければ読む）。titles＝slug → 題"""
    now = now or time.time()
    t0 = datetime.datetime.fromtimestamp(now)
    dates = [(t0 - datetime.timedelta(days=6 - i)).strftime("%Y-%m-%d") for i in range(7)]
    today = dates[-1]
    days = {d: {"d": d[5:], "ok": 0, "ng": 0} for d in dates}
    heat = {d: [0] * 24 for d in dates}
    for at, _prov in video_rows or []:
        d = str(at)[:10]
        if d in days:
            days[d]["ok"] += 1
            try:
                heat[d][int(str(at)[11:13])] += 1
            except ValueError:
                pass
    if failed_rows is None:
        failed_rows = [r for r in FL.read(8) if r.get("kind") == "failed"]
    reasons, by_where = {}, {}
    titles = dict(titles or {})
    for r in failed_rows:
        d = str(r.get("at") or "")[:10]
        if d not in days:
            continue
        days[d]["ng"] += 1
        k = reason_key(r.get("error"))
        x = reasons.setdefault(k, {"text": k, "n": 0, "slugs": {}})
        x["n"] += 1
        slug = r.get("slug") or "?"
        x["slugs"][slug] = x["slugs"].get(slug, 0) + 1
        if r.get("title"):
            titles.setdefault(slug, r["title"])
        w = str(r.get("machine") or r.get("model") or "?")
        by_where[w] = by_where.get(w, 0) + 1

    def title(slug):
        if slug not in titles:
            try:
                pj = json.loads((P.PROJECTS_DIR / slug / "project.json").read_text(encoding="utf-8"))
                titles[slug] = pj.get("title_ja") or pj.get("title") or slug
            except (OSError, ValueError):
                titles[slug] = slug
        return titles[slug]
    top = sorted(reasons.values(), key=lambda r: -r["n"])[:8]
    for r in top:
        r["slugs"] = [{"slug": s, "title": title(s), "n": n} for s, n in sorted(r["slugs"].items(), key=lambda x: -x[1])[:6]]
    return {"days": [days[d] for d in dates], "heat": [{"d": d[5:], "n": heat[d]} for d in dates], "reasons": top,
            "by_where": by_where, "today": {"ok": days[today]["ok"], "ng": days[today]["ng"]}}


def cached(loader):
    """loader() → compute の引数（dict）。60 秒おぼえる"""
    if _cache["val"] is None or time.time() - _cache["at"] > CACHE_SEC:
        _cache.update(at=time.time(), val=compute(**loader()))
    return _cache["val"]
