"""使用量と上限。

- 使用量は DB の usage 表に 1 回 1 行（生成 1 回・AI の呼び出し 1 回）。作品ごとの costs.jsonl にも書く（作品の予算はそちら）
- 上限はユーザーごとの「月の上限」：usd_month（有料の生成の金額。USD）と gen_month（生成の回数。額を返さない送り先の生成も含む）
  値の決まり方：quotas 表のその人の値 → 設定表 quota.default_usd_month / quota.default_gen_month。-1（または空）は上限なし、0 は使えない
- 管理者・認証なしで動かしているときは上限を見ない
- 数えるのは今の mode（real／mock）の行だけ（mock の試験が本物の上限を減らさない・mock でも上限の動きを確かめられる）
"""
import json
import threading
import time

from . import config as C
from . import db as DB
from . import project as P


class QuotaError(RuntimeError):
    """今月の上限に達した"""


def month_start(t=None):
    lt = time.localtime(t if t is not None else time.time())
    return f"{lt.tm_year:04d}-{lt.tm_mon:02d}-01T00:00:00"


def _next_month(ms):
    y, m = int(ms[:4]), int(ms[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}-{m:02d}-01T00:00:00"


# --- 費用の付け先（v2・組織）：作品にかかった費用は、操作した人ではなく作品の持ち主（と、その組織）に付ける ---
_owners = {}                            # slug → (mtime, 持ち主の id, 組織の id)
_bill = threading.local()               # ジョブの中で使う「払う人」（generation.check_quota が読む）


def owner_of(slug):
    """作品の (持ち主の id, 組織の id)。作品が無ければ (None, None)"""
    if not slug:
        return None, None
    path = P.project_path(slug)
    try:
        mt = path.stat().st_mtime
    except OSError:
        return None, None
    c = _owners.get(slug)
    if c and c[0] == mt:
        return c[1], c[2]
    try:
        with open(path, encoding="utf-8") as fh:
            pj = json.load(fh)
        own, org = pj.get("owner"), pj.get("org")
    except Exception:
        own, org = None, None
    _owners[slug] = (mt, own, org)
    return own, org


def payer_of(slug, actor=None):
    """その作品の費用・上限を持つ人の id：作品の持ち主。持ち主が無ければ操作した人"""
    uid = actor.get("id") if isinstance(actor, dict) else actor
    return owner_of(slug)[0] or uid


class bill_to:
    """with bill_to(払う人の id): の中の上限の確認は、その人の上限で行う（ジョブの中で使う）"""
    def __init__(self, uid):
        self.uid, self.prev = uid, None

    def __enter__(self):
        self.prev = getattr(_bill, "uid", None)
        _bill.uid = self.uid
        return self

    def __exit__(self, *a):
        _bill.uid = self.prev


def current_payer(default=None):
    return getattr(_bill, "uid", None) or default


def record(task, usd=0.0, user=None, project=None, provider=None, model=None, input_tokens=0, output_tokens=0, meta=None, mode="real"):
    """使用量を 1 行書く。失敗しても呼び出し元（生成）は止めない。user＝操作した人、payer＝払う人（作品の持ち主）、org＝作品の組織"""
    try:
        own, org = owner_of(project)
        payer = own or user
        if not org and payer:
            try:
                from . import auth as AUTH
                org = AUTH.home_org(payer)
            except Exception:
                org = None
        DB.ex("INSERT INTO usage(at,user,project,task,provider,model,input_tokens,output_tokens,usd,meta,mode,payer,org) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (P.now_iso(), user, project, task, provider, model, int(input_tokens or 0), int(output_tokens or 0), round(float(usd or 0), 6),
               json.dumps(meta or {}, ensure_ascii=False), mode or "real", payer, org))
    except Exception as e:
        print(f"[usage] 記録に失敗しました: {e}", flush=True)


def move_project(old, new):
    """物語（制作リストの id）に付けた使用量を、作品になったら作品へ移す（選題の簡易審査・あらすじの費用をその作品の脚本の費用に）。払う人・組織は作品の持ち主に"""
    try:
        own, org = owner_of(new)
        DB.ex("UPDATE usage SET project=?, payer=COALESCE(?, payer), org=COALESCE(?, org) WHERE project=?", (new, own, org, old))
    except Exception as e:
        print(f"[usage] 付け替えに失敗しました: {e}", flush=True)


# 定価：台帳の usd は実際に払う額（上限に数える）。
# 定額制や自前の送り先は usd が 0 で、定価（API の単価・1 秒の単価×秒数）は meta.equiv_usd にある。費用の統計はこちらで数える（費用の集計と同じ）
LIST_USD = "COALESCE(NULLIF(usd,0), CAST(json_extract(meta,'$.equiv_usd') AS REAL), 0)"


def backfill_equiv(mode="real"):
    """前の記録の動画（額を返さない送り先）に、作品の costs.jsonl の定価（cost_usd）を meta.equiv_usd として書く（request_id で照らす。書いてある行は変えない）。直した行の数"""
    import json as _json
    from . import project as P
    price = {}
    if P.PROJECTS_DIR.exists():
        for d in P.PROJECTS_DIR.iterdir():
            f = d / "costs.jsonl"
            if not f.exists():
                continue
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    r = _json.loads(line)
                except ValueError:
                    continue
                if r.get("request_id") and r.get("cost_usd") and (r.get("mode") or "real") == mode:
                    price[r["request_id"]] = float(r["cost_usd"])
    n = 0
    for r in DB.q("SELECT id, meta FROM usage WHERE task='gen.video' AND mode=? AND usd=0", (mode,)):
        try:
            meta = _json.loads(r["meta"] or "{}") or {}
        except ValueError:
            continue
        if meta.get("equiv_usd") or meta.get("request_id") not in price:
            continue
        meta["equiv_usd"] = round(price[meta["request_id"]], 6)
        DB.ex("UPDATE usage SET meta=? WHERE id=?", (_json.dumps(meta, ensure_ascii=False), r["id"]))
        n += 1
    return n


def totals(user, mode="real", since=None, until=None):
    """その人の期間の合計 {usd, gens, tokens}（gens＝task が gen. で始まる行の数）"""
    since = since or month_start()
    until = until or _next_month(since)
    r = DB.q1("SELECT COALESCE(SUM(usd),0) usd, COALESCE(SUM(CASE WHEN task LIKE 'gen.%' THEN 1 ELSE 0 END),0) gens, "
              "COALESCE(SUM(input_tokens+output_tokens),0) tokens FROM usage WHERE COALESCE(payer,user)=? AND mode=? AND at>=? AND at<?",
              (user, mode, since, until))
    return {"usd": round(r["usd"], 4), "gens": int(r["gens"]), "tokens": int(r["tokens"])}


def _limit(v):
    if v is None or v == "":
        return None
    v = float(v)
    return None if v < 0 else v


def quota_of(user):
    """{usd_month, gen_month, custom}。None は上限なし。custom＝その人だけの値があるか"""
    r = DB.q1("SELECT usd_month, gen_month FROM quotas WHERE user=?", (user,))
    usd = r["usd_month"] if r and r["usd_month"] is not None else C.get("quota.default_usd_month")
    gen = r["gen_month"] if r and r["gen_month"] is not None else C.get("quota.default_gen_month")
    g = _limit(gen)
    return {"usd_month": _limit(usd), "gen_month": None if g is None else int(g),
            "custom": bool(r and (r["usd_month"] is not None or r["gen_month"] is not None))}


def set_quota(user, usd_month=None, gen_month=None, by=None):
    """その人だけの上限。両方 None でその人の値を消す（既定に戻す）。-1＝上限なし"""
    if not DB.q1("SELECT 1 FROM users WHERE id=?", (user,)):
        raise KeyError(f"ユーザー '{user}' がいません")
    if usd_month is None and gen_month is None:
        DB.ex("DELETE FROM quotas WHERE user=?", (user,))
    else:
        DB.ex("INSERT INTO quotas(user,usd_month,gen_month,updated_at,updated_by) VALUES(?,?,?,?,?) "
              "ON CONFLICT(user) DO UPDATE SET usd_month=excluded.usd_month, gen_month=excluded.gen_month, "
              "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
              (user, None if usd_month is None else float(usd_month), None if gen_month is None else int(gen_month), P.now_iso(), by))
    return quota_of(user)


def status(user, mode="real"):
    """画面用：今月の使用量・上限・残り"""
    q, t = quota_of(user), totals(user, mode)
    left = lambda lim, used: None if lim is None else max(0, round(lim - used, 4))   # noqa: E731
    return {"month": month_start()[:7], "used": t, "quota": q,
            "left": {"usd": left(q["usd_month"], t["usd"]), "gens": left(q["gen_month"], t["gens"])}}


def _exempt(uid):
    from . import auth as AUTH
    if not uid or not AUTH.enabled():
        return True
    u = AUTH.get_user(uid)
    return bool(u and u.get("admin"))


def check(user, mode="real", usd=0.0, gens=1):
    """これから使う分（usd・回数）を足して上限を超えるなら QuotaError。user は id か dict"""
    uid = user.get("id") if isinstance(user, dict) else user
    try:
        if _exempt(uid):
            return
        q = quota_of(uid)
        if q["usd_month"] is None and q["gen_month"] is None:
            return
        t = totals(uid, mode)
    except QuotaError:
        raise
    except Exception as e:                                              # DB が読めないときは止めない（記録だけ）
        print(f"[usage] 上限を確かめられませんでした: {e}", flush=True)
        return
    if q["gen_month"] is not None and t["gens"] + gens > q["gen_month"]:
        raise QuotaError(f"今月の生成回数の上限（{q['gen_month']} 回）に達しました。管理者に上限を相談してください")
    if q["usd_month"] is not None and usd >= 0 and t["usd"] + usd > q["usd_month"] + 1e-9:
        raise QuotaError(f"今月の金額の上限（${q['usd_month']:.2f}）に達しました。管理者に上限を相談してください")


def by_user(mode="real", since=None):
    """管理画面用：今月のユーザーごとの合計"""
    since = since or month_start()
    rows = DB.q("SELECT COALESCE(payer,user) user, COALESCE(SUM(usd),0) usd, SUM(CASE WHEN task LIKE 'gen.%' THEN 1 ELSE 0 END) gens, "
                "COALESCE(SUM(input_tokens+output_tokens),0) tokens, COUNT(*) n FROM usage WHERE mode=? AND at>=? AND at<? GROUP BY COALESCE(payer,user)",
                (mode, since, _next_month(since)))
    return {r["user"] or "": {"usd": round(r["usd"], 4), "gens": int(r["gens"] or 0), "tokens": int(r["tokens"]), "count": int(r["n"])} for r in rows}


def by_task(mode="real", since=None, user=None):
    """種類（task）ごとの今月の合計"""
    since = since or month_start()
    args = [mode, since, _next_month(since)]
    where = "mode=? AND at>=? AND at<?"
    if user:
        where += " AND COALESCE(payer, user)=?"                     # 払う人で数える（上限・本人の使用量の合計と同じ数え方。共有の作品は持ち主の分）
        args.append(user)
    rows = DB.q(f"SELECT task, COALESCE(SUM(usd),0) usd, COUNT(*) n, COALESCE(SUM(input_tokens+output_tokens),0) tokens FROM usage WHERE {where} GROUP BY task ORDER BY usd DESC, n DESC", args)
    return [{"task": r["task"], "usd": round(r["usd"], 4), "count": int(r["n"]), "tokens": int(r["tokens"])} for r in rows]


def kind_of(task):
    """使用量の大きな種類：video（動画）・image（画像）・ai（AI アシスト・判定）・other"""
    t = str(task or "")
    return "video" if t == "gen.video" else "image" if t == "gen.image" else "ai" if t.startswith("ai.") else "other"


def report(mode="real", since=None, user=None, project=None, limit=300):
    """管理画面の使用量（v2 の細かい版）：その月の合計・種類ごと・日ごと・ユーザーごと・サービスとモデルごと・作品ごと・明細。
    user・project を渡すとその人・その作品だけに絞る（ユーザーごとの表は project だけで絞り、作品ごとの表は user だけで絞る＝絞り込みの選択肢を残す）"""
    since = since or month_start()
    until = _next_month(since)

    def where(u=True, p=True):
        w, a = "mode=? AND at>=? AND at<?", [mode, since, until]
        if u and user:
            w += " AND COALESCE(payer,user)=?"
            a.append(user)
        if p and project:
            w += " AND project=?"
            a.append(project)
        return w, a
    AGG = f"COALESCE(SUM({LIST_USD}),0) usd, COALESCE(SUM(usd),0) billed, COUNT(*) n, COALESCE(SUM(input_tokens),0) tin, COALESCE(SUM(output_tokens),0) tout, SUM(CASE WHEN task LIKE 'gen.%' THEN 1 ELSE 0 END) gens"
    row = lambda r, **kw: dict(kw, usd=round(r["usd"], 4), billed=round(r["billed"], 4), count=int(r["n"]), gens=int(r["gens"] or 0), tokens_in=int(r["tin"]), tokens_out=int(r["tout"]), tokens=int(r["tin"]) + int(r["tout"]))   # noqa: E731
    w, a = where()
    tot = row(DB.q1(f"SELECT {AGG} FROM usage WHERE {w}", a))
    tot["users"] = int(DB.q1(f"SELECT COUNT(DISTINCT COALESCE(payer,user)) n FROM usage WHERE {w}", a)["n"])
    tot["projects"] = int(DB.q1(f"SELECT COUNT(DISTINCT project) n FROM usage WHERE {w} AND project IS NOT NULL", a)["n"])
    kinds = {}
    for r in DB.q(f"SELECT task, {AGG} FROM usage WHERE {w} GROUP BY task", a):
        k = kinds.setdefault(kind_of(r["task"]), {"kind": kind_of(r["task"]), "usd": 0.0, "count": 0, "tokens": 0})
        k["usd"] = round(k["usd"] + r["usd"], 4)
        k["count"] += int(r["n"])
        k["tokens"] += int(r["tin"]) + int(r["tout"])
    days = {r["d"]: r for r in DB.q(f"SELECT substr(at,1,10) d, {AGG} FROM usage WHERE {w} GROUP BY d", a)}
    import datetime as _dt
    d0, by_day = _dt.date.fromisoformat(since[:10]), []
    d1 = _dt.date.fromisoformat(until[:10])
    while d0 < d1:
        r = days.get(d0.isoformat())
        by_day.append({"day": d0.isoformat(), "usd": round(r["usd"], 4) if r else 0, "count": int(r["n"]) if r else 0})
        d0 += _dt.timedelta(days=1)
    wu, au = where(u=False)
    users = [row(r, user=r["u"] or "") for r in DB.q(f"SELECT COALESCE(payer,user) u, {AGG} FROM usage WHERE {wu} GROUP BY u ORDER BY usd DESC, n DESC", au)]
    orgs = [row(r, org=r["org"] or "") for r in DB.q(f"SELECT org, {AGG} FROM usage WHERE {w} GROUP BY org ORDER BY usd DESC, n DESC", a)]
    wp, ap = where(p=False)
    projects = [row(r, project=r["project"] or "") for r in DB.q(f"SELECT project, {AGG} FROM usage WHERE {wp} GROUP BY project ORDER BY usd DESC, n DESC LIMIT 50", ap)]
    models = [row(r, provider=r["provider"] or "", model=r["model"] or "") for r in DB.q(f"SELECT provider, model, {AGG} FROM usage WHERE {w} GROUP BY provider, model ORDER BY usd DESC, n DESC", a)]
    tasks = [row(r, task=r["task"], kind=kind_of(r["task"])) for r in DB.q(f"SELECT task, {AGG} FROM usage WHERE {w} GROUP BY task ORDER BY usd DESC, n DESC", a)]
    rows = [dict(r) for r in DB.q(f"SELECT at,user,payer,org,project,task,provider,model,{LIST_USD} usd,usd billed,input_tokens,output_tokens FROM usage WHERE {w} ORDER BY id DESC LIMIT ?", a + [int(limit)])]
    return {"month": since[:7], "totals": tot, "orgs": orgs, "kinds": sorted(kinds.values(), key=lambda k: -k["usd"]), "days": by_day,
            "users": users, "projects": projects, "models": models, "tasks": tasks, "rows": rows}


def recent(user=None, limit=50, mode="real"):
    args, where = [mode], "mode=?"
    if user:
        where += " AND COALESCE(payer, user)=?"                     # 払う人で数える（上限・本人の使用量の合計と同じ数え方。共有の作品は持ち主の分）
        args.append(user)
    rows = DB.q(f"SELECT at,user,project,task,provider,model,usd,input_tokens,output_tokens FROM usage WHERE {where} ORDER BY id DESC LIMIT ?", args + [int(limit)])
    return [dict(r) for r in rows]
