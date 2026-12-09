"""管理者用：作業の効率（どんなプロジェクトがあり、それぞれどれくらい修正の手間がかかっているか、全体ではどうかを見えるようにする）。
作品ごとに project.json・activity.jsonl・costs.jsonl を読むだけで集計する（書き換えない。P.load は形式を補って保存するので使わない）。
・手間：動画を作った本数・作り直しの倍率（作った本数 ÷ 完成ビート）・確認で「作り直し」・素材画像を作った回数・アシストへの依頼・画面での手作業・作業時間の推定
・作業時間の推定：人の操作（画面・コマンド）の間が WORK_GAP 以内なら続けて作業していたとみなして足す。1 回だけの操作は LONE_MIN 分とみなす
・出来上がり：完成ビート（採用した版がある）・完成した長さ（採用版の長さの合計）
画面（管理者のメニュー「作業の効率」）とコマンド（python -m motto_studio efficiency）は同じ summary() を呼ぶ"""
import json
from datetime import datetime, timedelta

from . import project as P

WORK_GAP = 20 * 60                       # これより間が空いたら別の作業（秒）
LONE_MIN = 2                             # 前後に操作の無い 1 回の操作の分（分）
HUMAN = ("画面", "コマンド")             # 人の操作の出どころ（アシストが書き換えた・生成の完了などは数えない）
WEEKS = 12                               # 週ごとの移り変わりを出す週の数
_cache = {}                              # slug → (ファイルの印, 集計)


def _stamp(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def _ts(s):
    try:
        return datetime.fromisoformat(str(s)[:19]).timestamp()
    except (TypeError, ValueError):
        return None


def _week(ts):
    """その時刻の週の始まり（月曜）の日付"""
    d = datetime.fromtimestamp(ts).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def _work_spans(times):
    """操作の時刻の並び → [(開始, 秒)]（間が WORK_GAP 以内は続けて作業）"""
    out, start, last = [], None, None
    for t in sorted(times):
        if last is not None and t - last <= WORK_GAP:
            last = t
            continue
        if start is not None:
            out.append((start, max(last - start, LONE_MIN * 60)))
        start = last = t
    if start is not None:
        out.append((start, max(last - start, LONE_MIN * 60)))
    return out


def project_stats(d):
    """1 作品の集計（作品のフォルダ d）。作品の表の 1 行と、週ごと・人ごとに足す材料"""
    pj = json.loads((d / "project.json").read_text(encoding="utf-8"))
    acts = _jsonl(d / "activity.jsonl")
    costs = _jsonl(d / "costs.jsonl")
    cuts = pj.get("cuts") or []
    done, finished, versions, retry, weeks, users = 0, 0.0, 0, 0, {}, {}

    def wk(key, field, val):
        weeks.setdefault(key, {"work_min": 0.0, "videos": 0, "finished_sec": 0.0, "usd": 0.0})[field] += val

    def us(uid, name, field, val):
        u = users.setdefault(uid or "?", {"name": name or uid or "（不明）", "work_min": 0.0, "assists": 0, "videos": 0, "finished_sec": 0.0, "projects": set()})
        if name and u["name"] in (uid, "（不明）"):
            u["name"] = name
        u[field] += val
        u["projects"].add(d.name)

    for c in cuts:
        vs = (c.get("video") or {}).get("versions") or []
        versions += len(vs)
        retry += sum(1 for v in vs if isinstance(v.get("verdict"), dict) and v["verdict"].get("result") == "retry")
        v = P.selected_version(c, "video")
        if v:
            done += 1
            sec = float(v.get("duration") or c.get("seconds") or 0)
            finished += sec
            t = _ts(v.get("created_at"))
            if t:
                wk(_week(t), "finished_sec", sec)
            if v.get("by"):
                us(v["by"], None, "finished_sec", sec)
    names = {a.get("user"): a.get("name") for a in acts if a.get("user") and a.get("name")}
    human = {}
    assists = manual = img_gens = 0
    first = last = None
    for a in acts:
        t = _ts(a.get("at"))
        if t is None:
            continue
        first = t if first is None else min(first, t)
        last = t if last is None else max(last, t)
        act, src, uid = a.get("action") or "", a.get("source") or "", a.get("user")
        if act == "動画ができた":
            wk(_week(t), "videos", 1)
            us(uid, names.get(uid), "videos", 1)
        elif act == "素材画像ができた":
            img_gens += 1
        if src in HUMAN:
            human.setdefault(uid, []).append(t)
            if act == "アシストに依頼した":
                assists += 1
                us(uid, names.get(uid), "assists", 1)
            else:
                manual += 1
    work = 0.0
    for uid, ts in human.items():
        for start, sec in _work_spans(ts):
            work += sec / 60
            wk(_week(start), "work_min", sec / 60)
            us(uid, names.get(uid), "work_min", sec / 60)
    usd = 0.0
    for r in costs:
        if r.get("mode") != "real":
            continue
        x = float(r.get("usd_actual") if r.get("usd_actual") is not None else r.get("usd") or 0)
        usd += x
        t = _ts(r.get("ts"))
        if t:
            wk(_week(t), "usd", x)
    st = pj.get("settings") or {}
    row = {"slug": d.name, "title": pj.get("title_ja") or d.name, "state": P.state_of(pj), "owner": pj.get("owner"), "owner_name": names.get(pj.get("owner")) or pj.get("owner"),
           "studio": {"film": "Film", "short": "Shot"}.get(st.get("studio"), "Studio"),   # 作品カードの種類の印と同じ名前 "longform": st.get("format") == "longform",
           "created": datetime.fromtimestamp(first).isoformat(timespec="minutes") if first else None,
           "last": datetime.fromtimestamp(last).isoformat(timespec="minutes") if last else None,
           "beats": len(cuts), "done": done, "finished_sec": round(finished, 1), "videos": versions, "retry": retry,
           "rework": round(versions / done, 2) if done else None, "img_gens": img_gens, "assists": assists, "manual": manual,
           "work_min": round(work, 1), "usd": round(usd, 3),
           "min_per_finished_min": round(work / (finished / 60), 1) if finished >= 6 else None,
           "usd_per_finished_min": round(usd / (finished / 60), 2) if finished >= 6 else None}
    return row, weeks, users


def summary(now=None):
    """全作品の集計：{"projects": [...], "totals": {...}, "weeks": [...], "users": [...]}。ファイルが変わっていない作品は前の集計を使う"""
    rows, weeks, users = [], {}, {}
    if P.PROJECTS_DIR.exists():
        for d in sorted(P.PROJECTS_DIR.iterdir()):
            if d.name.startswith("_") or not (d / "project.json").exists():
                continue
            key = tuple(_stamp(d / n) for n in ("project.json", "activity.jsonl", "costs.jsonl"))
            c = _cache.get(d.name)
            if not c or c[0] != key:
                try:
                    c = (key, project_stats(d))
                except Exception as e:                                   # 壊れた作品は表に理由を出して続ける
                    c = (key, ({"slug": d.name, "title": d.name, "error": str(e)[:200]}, {}, {}))
                _cache[d.name] = c
            row, wks, uss = c[1]
            rows.append(row)
            for k, v in wks.items():
                w = weeks.setdefault(k, {"work_min": 0.0, "videos": 0, "finished_sec": 0.0, "usd": 0.0})
                for f in w:
                    w[f] += v[f]
            for uid, v in uss.items():
                u = users.setdefault(uid, {"id": uid, "name": v["name"], "work_min": 0.0, "assists": 0, "videos": 0, "finished_sec": 0.0, "projects": set()})
                for f in ("work_min", "assists", "videos", "finished_sec"):
                    u[f] += v[f]
                u["projects"] |= v["projects"]
                if u["name"] in (uid, "（不明）") and v["name"]:
                    u["name"] = v["name"]
    ok = [r for r in rows if "error" not in r]
    fin = sum(r["finished_sec"] for r in ok)
    work = sum(r["work_min"] for r in ok)
    vids = sum(r["videos"] for r in ok)
    done = sum(r["done"] for r in ok)
    usd = sum(r["usd"] for r in ok)
    totals = {"projects": len(rows), "beats": sum(r["beats"] for r in ok), "done": done, "finished_sec": round(fin, 1), "videos": vids,
              "retry": sum(r["retry"] for r in ok), "rework": round(vids / done, 2) if done else None, "assists": sum(r["assists"] for r in ok),
              "manual": sum(r["manual"] for r in ok), "img_gens": sum(r["img_gens"] for r in ok), "work_min": round(work, 1), "usd": round(usd, 2),
              "min_per_finished_min": round(work / (fin / 60), 1) if fin >= 6 else None, "usd_per_finished_min": round(usd / (fin / 60), 2) if fin >= 6 else None}
    today = (now or datetime.now()).date()
    start = today - timedelta(days=today.weekday())
    wk_list = []
    for i in range(WEEKS - 1, -1, -1):
        k = (start - timedelta(weeks=i)).isoformat()
        w = weeks.get(k) or {"work_min": 0.0, "videos": 0, "finished_sec": 0.0, "usd": 0.0}
        wk_list.append({"week": k, "work_min": round(w["work_min"], 1), "videos": w["videos"], "finished_sec": round(w["finished_sec"], 1), "usd": round(w["usd"], 2)})
    us_list = sorted(({**u, "projects": len(u["projects"]), "work_min": round(u["work_min"], 1), "finished_sec": round(u["finished_sec"], 1)} for u in users.values()),
                     key=lambda u: -u["work_min"])
    return {"projects": sorted(rows, key=lambda r: r.get("last") or "", reverse=True), "totals": totals, "weeks": wk_list, "users": us_list,
            "notes": {"work_gap_min": WORK_GAP // 60, "lone_min": LONE_MIN}}
