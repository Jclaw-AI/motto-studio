"""発行先（できた話をどこへ出すか）の登録表。

工場や「公開」ボタンは、ここに登録された発行先へ話を渡すだけにする（特定のサービスに縛らないため）。
1 つの発行先は次を持つ（モジュールでもクラスでもよい）：

  ID（または PREFIX） … 発行先の名前（工場の設定 publisher に入れる値）
  label_ja            … 画面に出す名前
  configured(project) -> bool          … この作品を出せる設定がそろっているか
  publish(project, episodes, report) -> dict
        episodes は [{n: 話の番号, round: 回の番号, ep: 話の id, title, file: 動画の絶対パス, rel: 作品からの相対パス,
                      subtitled: 字幕つき動画の絶対パス（無ければ None）, url: 取りに来られる URL（MOTTO_PUBLIC_URL があるとき）}]
        report(text) で進み具合を残せる。終われば {} などを返す。受け付けただけで裏で続くなら {"status": "running"} を返し、
        status(slug) で終わりを知らせる。失敗は例外（PublishError など）で知らせる
  任意：status(slug) -> {status: running|done|failed, error}、publishable(project) -> [(話の番号, 回の番号)]

出し終えた話は作品の project["publish"]["eps"]（話の番号 → {n: 回, at, target}）に残す。どの話を出したかは
この記録で決める（進み具合はメモリだけなので、再起動のあとでも続きから出せるように）。

組み込み：local（既定。作品フォルダの publish/ に書き出す）と webhook（環境変数 MOTTO_PUBLISH_WEBHOOK へ POST）。
自前の発行先は環境変数 MOTTO_PUBLISHERS にモジュール名か .py ファイルのパスをカンマ区切りで書く（backends.py と同じ読み方）。
"""
import importlib
import importlib.util
import json
import os
import shutil
import threading
import time
from pathlib import Path

from . import project as P

DEFAULT = "local"
ASYNC_WAIT_SEC = 2 * 3600                                            # 裏で続く発行先の終わりを待つ上限
ASYNC_POLL_SEC = 5


class PublishError(Exception):
    pass


JOBS = {}                                                            # slug → {status, done, total, error, at, by, target, ep}（このプロセスで出した分だけ）
_lock = threading.Lock()                                             # 登録表
_jobs_lock = threading.Lock()                                        # 同じ作品を 2 つ同時に出さない（登録表とは別：中で targets() を呼ぶため）
_loaded = None


def _id(t):
    return str(getattr(t, "ID", None) or getattr(t, "PREFIX", None) or "")


# --- 話を選ぶ ---------------------------------------------------------------------------

def _epno(ep, idx):
    try:
        return int(ep.get("n") or idx)
    except (TypeError, ValueError):
        return idx


def sent(pj):
    """出し終えた話の記録（話の番号の文字列 → {n, at, target}）"""
    return dict(((pj or {}).get("publish") or {}).get("eps") or {})


def _latest_rounds(pj):
    """話ごとに、動画が残っているいちばん新しい回：[(話の番号, 回, 話)]"""
    from . import shot as SH
    base = P.PROJECTS_DIR / pj["slug"]
    out = []
    for idx, ep in enumerate(pj.get("episodes") or [], 1):
        rs = [r for r in SH.rounds(pj, ep["id"]) if r.get("file") and (base / r["file"]).exists()]
        if rs:
            out.append((_epno(ep, idx), max(rs, key=lambda r: r["n"]), ep))
    return out


def publishable(pj, target=None):
    """まだ出していない話：[(話の番号, 回の番号)]。同じ回をもう出した話は入れない（作り直して新しい回ができた話は入れる）"""
    t = get(target) if target is not None else None
    if t is not None and hasattr(t, "publishable"):
        return list(t.publishable(pj))
    done = sent(pj)
    return [(epno, r["n"]) for epno, r, _ep in _latest_rounds(pj) if (done.get(str(epno)) or {}).get("n") != r["n"]]


def episodes_for(pj, todo, origin=None):
    """発行先に渡す話の中身（publish の episodes）"""
    from . import shot as SH
    base = P.PROJECTS_DIR / pj["slug"]
    want = dict(todo)
    origin = (origin if origin is not None else _public_url()).rstrip("/")
    out = []
    for epno, r, ep in _latest_rounds(pj):
        if want.get(epno) != r["n"]:
            continue
        rel = SH.base_rel(pj, r) if (base / SH.base_rel(pj, r)).exists() else r["file"]
        srel = SH.sub_rel(pj, r)
        sub = base / srel if (base / srel).exists() and SH.sub_fresh(pj, r, rel) else None
        out.append({"n": epno, "round": r["n"], "ep": ep["id"], "title": str(ep.get("title_ja") or f"第{epno}話"),
                    "file": str(base / rel), "rel": rel, "subtitled": str(sub) if sub else None,
                    "url": f"{origin}/api/file?path={pj['slug']}/{rel}" if origin else None})
    return out


def _public_url():
    try:
        from . import infra as INF
        return INF.get("MOTTO_PUBLIC_URL") or ""
    except Exception:
        return ""


def summary(pj):
    """作品の発行の記録（画面・API 用）"""
    rec = (pj or {}).get("publish") or {}
    eps = rec.get("eps") or {}
    return {"target": rec.get("target"), "published_episodes": sorted(eps.keys(), key=lambda x: int(x) if str(x).isdigit() else 0),
            "unpublished_ready": len(publishable(pj)) if pj else 0, "job": JOBS.get((pj or {}).get("slug"))}


def _remember(slug, tid, done):
    def f(p2):
        m = p2.setdefault("publish", {})
        m["target"] = tid
        eps = m.setdefault("eps", {})
        for e in done:
            eps[str(e["n"])] = {"n": e["round"], "at": P.now_iso(), "target": tid}
    P.update_fresh(slug, f)


# --- 組み込みの発行先 -------------------------------------------------------------------

def _meta(pj):
    return {"slug": pj["slug"], "title": pj.get("title_ja") or "", "synopsis": pj.get("synopsis_ja") or pj.get("logline_ja") or "",
            "aspect_ratio": (pj.get("settings") or {}).get("aspect_ratio"), "episodes_total": len(pj.get("episodes") or [])}


class Local:
    """作品フォルダの publish/ に、話ごとの完成動画と目録（index.json）を書き出す。設定は要らない（既定）"""
    ID = "local"
    label_ja = "ローカルに書き出す（publish フォルダ）"

    @staticmethod
    def configured(project):
        return True

    @staticmethod
    def dest(slug):
        return P.PROJECTS_DIR / slug / "publish"

    @classmethod
    def publish(cls, project, episodes, report):
        out = cls.dest(project["slug"])
        out.mkdir(parents=True, exist_ok=True)
        idx_f = out / "index.json"
        try:
            idx = json.loads(idx_f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            idx = {}
        idx.update(_meta(project))
        eps = {str(e["n"]): e for e in idx.get("episodes") or []}
        for e in episodes:
            report(f"第 {e['n']} 話を書き出しています")
            name = f"ep{e['n']:03d}.mp4"
            shutil.copy2(e["file"], out / name)
            sub_name = None
            if e.get("subtitled"):
                sub_name = f"ep{e['n']:03d}_sub.mp4"
                shutil.copy2(e["subtitled"], out / sub_name)
            eps[str(e["n"])] = {"n": e["n"], "title": e["title"], "round": e["round"], "file": name, "subtitled": sub_name, "at": P.now_iso()}
        idx["episodes"] = sorted(eps.values(), key=lambda x: x["n"])
        idx_f.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"dir": str(out)}

    @staticmethod
    def status(slug):
        return JOBS.get(slug) or {}


class Webhook:
    """できた話の情報（題名・あらすじ・話・動画のパスと URL）を MOTTO_PUBLISH_WEBHOOK へ POST する。
    署名は X-Motto-Signature（鍵は MOTTO_PUBLISH_WEBHOOK_SECRET）。受け手が 2xx を返したら出し終えた扱い"""
    ID = "webhook"
    label_ja = "Webhook に送る（MOTTO_PUBLISH_WEBHOOK）"

    @staticmethod
    def url():
        return os.environ.get("MOTTO_PUBLISH_WEBHOOK", "").strip()

    @classmethod
    def configured(cls, project):
        return bool(cls.url())

    @classmethod
    def publish(cls, project, episodes, report):
        from . import webhook as WH
        if not cls.url():
            raise PublishError("MOTTO_PUBLISH_WEBHOOK が設定されていません")
        report(f"Webhook に {len(episodes)} 話を送っています")
        payload = dict(_meta(project), event="publish", episodes=episodes)
        try:
            code = WH.post(cls.url(), payload, secret=os.environ.get("MOTTO_PUBLISH_WEBHOOK_SECRET", ""), timeout=30)
        except Exception as e:
            raise PublishError(f"Webhook に送れませんでした：{type(e).__name__}: {str(e)[:200]}") from None
        return {"http_status": code}

    @staticmethod
    def status(slug):
        return JOBS.get(slug) or {}


BUILTIN = (Local, Webhook)


# --- 登録 -------------------------------------------------------------------------------

def _load_path(path):
    p = Path(path).expanduser().resolve()
    spec = importlib.util.spec_from_file_location(f"motto_publisher_plugin_{p.stem}", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"発行先を読めません: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load(name):
    name = name.strip()
    if name.endswith(".py") or os.sep in name:
        return _load_path(name)
    return importlib.import_module(name)


def targets():
    """登録されている発行先（組み込み → MOTTO_PUBLISHERS の順。同じ ID はあとの方を使う）"""
    global _loaded
    with _lock:
        if _loaded is None:
            mods = list(BUILTIN)
            for n in [n for n in os.environ.get("MOTTO_PUBLISHERS", "").split(",") if n.strip()]:
                try:
                    m = _load(n)
                except Exception as e:                                  # 1 つ読めなくても、ほかは使えるようにする
                    print(f"[publishers] {n} を読めませんでした：{e}", flush=True)
                    continue
                if not _id(m) or not hasattr(m, "publish") or not hasattr(m, "configured"):
                    print(f"[publishers] {n} は ID・configured・publish がそろっていないので使いません", flush=True)
                    continue
                mods = [x for x in mods if _id(x) != _id(m)] + [m]
            _loaded = mods
        return list(_loaded)


def reset():
    """登録をやり直す（試験用）"""
    global _loaded
    with _lock:
        _loaded = None


def register(target):
    """コードから発行先を足す（試験やアプリへの組み込み用）。同じ ID は置き換える"""
    targets()
    with _lock:
        _loaded[:] = [x for x in _loaded if _id(x) != _id(target)] + [target]


def get(tid):
    """ID の発行先（None・空なら既定）。無ければ None"""
    tid = str(tid or DEFAULT)
    return next((t for t in targets() if _id(t) == tid), None)


def ids():
    return [_id(t) for t in targets()]


def label(tid):
    t = get(tid)
    return str(getattr(t, "label_ja", "") or _id(t)) if t else str(tid)


def configured(tid, pj):
    t = get(tid)
    try:
        return bool(t and t.configured(pj))
    except Exception:
        return False


def listing(pj=None):
    """画面用：選べる発行先（設定がそろっているか）"""
    return [{"id": _id(t), "label": str(getattr(t, "label_ja", "") or _id(t)), "default": _id(t) == DEFAULT,
             "configured": configured(_id(t), pj) if pj is not None else _safe_configured(t)} for t in targets()]


def _safe_configured(t):
    try:
        return bool(t.configured(None))
    except Exception:
        return False


# --- 出す -------------------------------------------------------------------------------

def status(slug):
    """このプロセスでの出し具合（無ければ {}）：{status: running|done|failed, done, total, error, at, target, ep}"""
    return dict(JOBS.get(slug) or {})


def _wait_async(t, slug, st):
    """裏で続く発行先の終わりを待つ"""
    until = time.time() + ASYNC_WAIT_SEC
    while time.time() < until:
        s = (t.status(slug) if hasattr(t, "status") else {}) or {}
        if s.get("status") == "failed":
            raise PublishError(s.get("error") or "発行先で失敗しました")
        if s.get("status") == "done":
            return
        time.sleep(ASYNC_POLL_SEC)
    raise PublishError("発行先が時間内に終わりませんでした")


def start(slug, target=None, user=None, only=None, wait=False):
    """まだ出していない話を target へ出す（裏の糸で）。only＝話の番号の集まり（その話だけ）。
    出し終えた話は project["publish"]["eps"] に残る。返り値は進み具合（status と同じ形）。wait=True なら終わるまで待つ"""
    t = get(target)
    if t is None:
        raise PublishError(f"発行先「{target}」が見つかりません")
    tid = _id(t)
    pj = P.load(slug)
    if not configured(tid, pj):
        raise PublishError(f"発行先「{label(tid)}」の設定がそろっていません")
    with _jobs_lock:
        if (JOBS.get(slug) or {}).get("status") == "running":
            raise PublishError("この作品はいま発行しています。終わってからもう一度押してください")
        todo = publishable(pj, tid)
        if only is not None:
            todo = [(e, n) for e, n in todo if e in only]
        if not todo:
            raise PublishError("新しく出す話がありません（できている話は、もう出してあります）")
        st = JOBS[slug] = {"status": "running", "done": 0, "total": len(todo), "error": None, "at": time.time(),
                           "by": (user or {}).get("name"), "target": tid, "ep": None, "log": []}

    def report(text):
        st["log"] = (st["log"] + [str(text)[:200]])[-20:]

    def run():
        try:
            eps = episodes_for(pj, todo)
            if not eps:
                raise PublishError("出す動画のファイルが見つかりません")
            st["ep"] = [e["n"] for e in eps]
            res = t.publish(pj, eps, report) or {}
            if isinstance(res, dict) and res.get("status") == "running":
                _wait_async(t, slug, st)
            _remember(slug, tid, eps)
            st.update(status="done", done=len(eps), result=res if isinstance(res, dict) else None)
        except Exception as e:
            st.update(status="failed", error=str(e)[:600])
        st["at"] = time.time()
    th = threading.Thread(target=run, daemon=True, name=f"publish-{slug}")
    th.start()
    if wait:
        th.join()
    return dict(st)
