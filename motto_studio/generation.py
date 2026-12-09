"""生成の送り先への窓口：送信・結果の取得・ダウンロード、費用の記録、dry／mock の切り替え。

実際の送り先は「バックエンド」（motto_studio/backends.py）。endpoint の頭（"openai:" など）で振り分ける。
MODE が mock のときはどこにも送らず、疑似の結果を返す（課金なし。試験と画面の確認用）。
"""
import json
import os
import time
import urllib.request
import uuid
from pathlib import Path

from . import backends as BK
from . import project as P

MODE = "real"                      # "real" | "dry"（送らず表示のみ）| "mock"（疑似素材、課金なし）


def _wrap_error(e):
    """送り先の例外を GenBlocked / GenFailed に変換する"""
    if isinstance(e, (GenBlocked, GenFailed)):
        return e
    return (GenBlocked if classify_error(e) == "blocked" else GenFailed)(str(e)[:500])


class GenBlocked(Exception):
    """モデレーション等で再試行しても通らない失敗"""


class DownloadStalled(Exception):
    """完成した動画の受け取りが途中で止まった（作り直さず、次の見張りの周で続きから受け取る）"""


class GenFailed(Exception):
    """一時的な失敗（再試行で通る可能性あり）"""


def set_mode(mode):
    global MODE
    if mode not in ("real", "dry", "mock"):
        raise ValueError(mode)
    MODE = mode


def available():
    """動画を送れるバックエンドが 1 つでもあるか"""
    for m in BK.modules():
        try:
            if not hasattr(m, "configured") or m.configured():
                return True
        except Exception:
            continue
    return False


def key_status():
    """画面用。キーそのものは返さない"""
    return {"configured": available(), "enabled": True, "mode": MODE, "backends": BK.listing(),
            "dev": os.environ.get("MOTTO_DEV", "").strip() == "1"}


def classify_error(exc):
    """例外の文面から、再試行して意味があるか判定する"""
    s = str(exc).lower()
    if "401" in s or "403" in s or "unauthorized" in s or "forbidden" in s or "invalid api key" in s:
        return "fatal_auth"                                # API キーが無効：再試行しても無駄
    if "insufficient" in s or "balance" in s or "exhausted" in s or "locked" in s or "402" in s:
        return "fatal_balance"                             # 残高不足：入金が必要
    if "content_policy" in s or "content policy" in s or "422" in s or "unprocessable" in s or "safety" in s:
        return "blocked"
    return "failed"


def _raise_for(exc):
    """分類に応じた例外にして投げる（致命的なものは日本語の案内付き）"""
    kind = classify_error(exc)
    if kind == "fatal_auth":
        raise GenFailed("API キーが無効です（401/403）。管理画面の「① 供給元とモデル」で送り先のキーを確かめてください。") from exc
    if kind == "fatal_balance":
        raise GenFailed("送り先の残高が不足しています。送り先の管理画面で残高を確かめてください。") from exc
    raise (GenBlocked if kind == "blocked" else GenFailed)(str(exc)[:500]) from exc



# ----------------------------------------------------------------------
# 送信・取得
# ----------------------------------------------------------------------

def _print_payload(endpoint, args):
    shown = {k: (f"<{len(v)} 個>" if isinstance(v, list) else v) for k, v in args.items()}
    print(f"[dry-run] {endpoint}\n{json.dumps(shown, ensure_ascii=False, indent=2, default=str)}")


def _backend(endpoint):
    b = BK.for_endpoint(endpoint)
    if b is None:
        raise GenFailed(f"送り先が登録されていません：{endpoint}（motto_studio/backends.py・環境変数 MOTTO_BACKENDS）")
    return b


def submit(endpoint, args):
    """依頼を送って request_id を返す（動画など時間のかかるもの用）"""
    check_quota()                                                       # 月の上限（超えたら送らない）
    if MODE == "dry":
        _print_payload(endpoint, args)
        return "dry-" + uuid.uuid4().hex[:8]
    if MODE == "mock":
        return "mock-" + uuid.uuid4().hex[:8]
    b = _backend(endpoint)
    try:
        return b.submit(endpoint, args)
    except Exception as e:
        raise _wrap_error(e)


STATUS = {}                        # request_id → {"stage": queued|in_progress|completed, "position": 待ち順}（進捗表示用）


def poll(endpoint, request_id):
    """状態を見て、完了なら結果を返す。未完了なら None。失敗は GenBlocked / GenFailed。段階は STATUS に残す"""
    if MODE in ("dry", "mock") or str(request_id).startswith(("dry-", "mock-")):
        STATUS[request_id] = {"stage": "in_progress", "position": None}
        return {}
    b = BK.for_request(request_id) or _backend(endpoint)
    try:
        return b.poll(endpoint, request_id)
    except Exception as e:
        raise _wrap_error(e)


def cancel(request_id):
    """送り先にも中止を伝える。伝えられたら True"""
    b = BK.for_request(request_id)
    if b is None or not hasattr(b, "cancel"):
        return False
    try:
        return bool(b.cancel(request_id))
    except Exception as e:
        print(f"[中止] {request_id}: 送り先に伝えられませんでした（{e}）", flush=True)
        return False


def run_sync(endpoint, args, timeout=900, report=None, on_stage=None):
    """完了まで待って結果を返す"""
    if MODE in ("dry", "mock"):
        if MODE == "dry":
            _print_payload(endpoint, args)
        return {}
    rid = submit(endpoint, args)
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = poll(endpoint, rid)
        st = STATUS.get(rid) or {}
        if on_stage and st:
            try:
                on_stage(st.get("stage"), st.get("position"))
            except Exception:
                pass
        if res is not None:
            if isinstance(res, dict):
                res.setdefault("_request_id", rid)
            return res
        time.sleep(3)
    raise GenFailed(f"{endpoint}: {timeout} 秒待っても完了しません（request_id {rid}）")


def download(url, dest):
    """結果をファイルに保存する（途中で落ちたら .part が残るだけで本体は壊れない）"""
    b = BK.for_url(url)
    if b is not None:
        return b.download(url, dest)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "motto-studio/1.0"})
    with urllib.request.urlopen(req, timeout=300) as r, open(part, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    os.replace(part, dest)
    return dest


def upload(path):
    """参照画像を送り先に渡す形にする。バックエンドはローカルのパスを受け取るので、そのまま返す（mock は印）"""
    if MODE in ("dry", "mock"):
        return f"mock://{Path(path).name}"
    return str(path)


def ref_url(project, image):
    """素材画像をバックエンドに渡す形（ローカルのパス）"""
    if MODE in ("dry", "mock"):
        return f"mock://{Path(image['path']).name}"
    return str(P.PROJECTS_DIR / project["slug"] / image["path"])


# ----------------------------------------------------------------------
# コスト記録
# ----------------------------------------------------------------------

def spent_by_user():
    """全作品の costs.jsonl を集計して、ユーザーごとの見積合計（USD）と件数を返す（管理者画面用）"""
    out = {}
    if not P.PROJECTS_DIR.exists():
        return out
    for d in P.PROJECTS_DIR.iterdir():
        f = d / "costs.jsonl"
        if not f.exists():
            continue
        try:
            for line in open(f, encoding="utf-8"):
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("mode") not in (None, "real"):
                    continue
                u = rec.get("user") or "(不明)"
                o = out.setdefault(u, {"usd": 0.0, "count": 0})
                o["usd"] = round(o["usd"] + float(rec.get("usd_actual") if rec.get("usd_actual") is not None else rec.get("usd") or 0), 3)
                o["count"] += 1
        except OSError:
            pass
    return out


def log_cost(project, endpoint, usd, kind, cut=None, seconds=None, images=None, request_id=None, usd_actual=None):
    """1 回の生成ごとに costs.jsonl へ 1 行追記する（mock/dry は 0 円で記録）。usd_actual＝送り先が返した実額（応答の usage.cost など）"""
    from . import auth as AUTH
    rec = {"ts": P.now_iso(), "mode": MODE, "endpoint": endpoint, "kind": kind, "cut": cut,
           "seconds": seconds, "images": images, "usd": 0.0 if MODE != "real" else round(float(usd), 4),
           "request_id": request_id, "user": AUTH.current_id()}                                   # 誰の操作か（ユーザーごとの費用集計用）
    if usd_actual is not None and MODE == "real":
        rec["usd_actual"] = round(float(usd_actual), 4)                                           # 集計（spent）は実額を優先する
    if cut is None and project:                                                                    # ビートでない費用（素材の画像・サムネイル）：今作っている話を書く（費用の集計の話ごとの費用）
        try:
            from . import assist as A
            ep = A.current_ep(project.get("slug"))
            if ep:
                rec["ep"] = ep
        except Exception:
            pass
    if kind == "video" and MODE == "real" and not rec["usd"] and usd_actual is None:            # 送り先が額を返さない動画：作ったときの単価 × 秒数を書く（あとで単価を変えても遡らない）
        from . import pricing as PRC
        own = PRC.own_video_cost(endpoint, seconds)
        if own:
            rec.update(own)
    with open(P.paths(project)["costs"], "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    from . import usage as U                                                                       # v2：DB の使用量の台帳にも書く（ユーザーの月の上限に数える）
    U.record("gen." + str(kind or "other"), rec.get("usd_actual", rec["usd"]), user=rec["user"], project=(project or {}).get("slug"),
             provider=str(endpoint or "").split(":", 1)[0] if ":" in str(endpoint or "") else "other", model=endpoint,
             meta={"cut": cut, "seconds": seconds, "images": images, "request_id": request_id, **({"equiv_usd": rec["cost_usd"]} if rec.get("cost_usd") else {})}, mode=MODE)   # 額を返さない送り先の定価（統計用）
    return rec


def check_quota(usd=0.0):
    """v2：今のユーザーの月の上限を確かめる（超えるなら usage.QuotaError）。生成を送る前に呼ぶ"""
    from . import auth as AUTH
    from . import usage as U
    U.check(U.current_payer(AUTH.current_id()), mode=MODE, usd=usd)   # ジョブの中では作品の持ち主（共有先の人が動かしても、持ち主の上限）


def cost_rows(project):
    """costs.jsonl の行（壊れた行は飛ばす）"""
    path = P.paths(project)["costs"]
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except (ValueError, json.JSONDecodeError):
            continue
    return rows


def spent_usd(project):
    """使った金額。送り先が実額を返した行は実額（usd_actual）、未照合は Motto Studio の見積（usd）"""
    return round(sum(float(r.get("usd_actual") if r.get("usd_actual") is not None else r.get("usd", 0)) for r in cost_rows(project)), 2)


def spent_detail(project):
    """見積と実額の内訳（画面の費用バッジ用）"""
    rows = [r for r in cost_rows(project) if r.get("mode") == "real"]
    matched = [r for r in rows if r.get("usd_actual") is not None]
    return {"estimate_usd": round(sum(float(r.get("usd", 0)) for r in rows), 2),
            "actual_usd": round(sum(float(r["usd_actual"]) for r in matched), 2),
            "estimate_of_matched_usd": round(sum(float(r.get("usd", 0)) for r in matched), 2),
            "rows": len(rows), "matched": len(matched),
            "unmatched_no_id": sum(1 for r in rows if not r.get("request_id") and r.get("usd_actual") is None),
            "reconciled_at": max((r.get("reconciled_at") or "" for r in rows), default="") or None}



def wait_and_get(endpoint, request_id, timeout=900, interval=5, report=None):
    """submit したものを完了まで待つ（コマンド用の簡易版）"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        res = poll(endpoint, request_id)
        if res is not None:
            return res
        time.sleep(interval)
    raise GenFailed("時間切れ")

