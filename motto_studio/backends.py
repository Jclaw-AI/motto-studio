"""動画の生産バックエンドの登録表。

生成の送り先は「バックエンド」として差し替えられる。1 つのバックエンドは次を持つモジュール：

  PREFIX       … models.py の endpoint の頭（例 "openai:"）。この頭の endpoint をこのバックエンドが受け持つ
  RID_PREFIX   … submit が返す request_id の頭（poll・cancel の振り分けに使う）
  submit(endpoint, args) -> request_id
  poll(endpoint, request_id) -> 結果の dict（完成）／None（まだ）。失敗は gen.GenFailed／GenBlocked を投げる
                 結果は {"video": {"url": ...}}。url が http(s) 以外なら download を呼ぶ
  任意：download(url, dest)、cancel(request_id) -> bool、status() -> dict、URL_SCHEME（download が受け持つ url の頭）

args の参照画像はローカルのファイルパス（reference_images。先頭が絵コンテ）で渡す。

組み込みは openai_video（OpenAI Videos API の形。既定は APIRouter）。
自前のバックエンドは環境変数 MOTTO_BACKENDS にモジュール名か .py ファイルのパスをカンマ区切りで書く。
"""
import importlib
import importlib.util
import os
import threading
from pathlib import Path

BUILTIN = ("motto_studio.openai_video",)
_lock = threading.Lock()
_loaded = None


def _load_path(path):
    p = Path(path).expanduser().resolve()
    spec = importlib.util.spec_from_file_location(f"motto_backend_plugin_{p.stem}", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"バックエンドを読めません: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load(name):
    name = name.strip()
    if name.endswith(".py") or os.sep in name:
        return _load_path(name)
    return importlib.import_module(name)


def modules():
    """登録されているバックエンド（組み込み → MOTTO_BACKENDS の順）"""
    global _loaded
    with _lock:
        if _loaded is None:
            mods = []
            names = list(BUILTIN) + [n for n in os.environ.get("MOTTO_BACKENDS", "").split(",") if n.strip()]
            for n in names:
                try:
                    m = _load(n)
                except Exception as e:                                  # 1 つ読めなくても、ほかは使えるようにする
                    print(f"[backends] {n} を読めませんでした：{e}", flush=True)
                    continue
                if not getattr(m, "PREFIX", None) or not hasattr(m, "submit") or not hasattr(m, "poll"):
                    print(f"[backends] {n} は PREFIX・submit・poll がそろっていないので使いません", flush=True)
                    continue
                mods.append(m)
            _loaded = mods
        return list(_loaded)


def reset():
    """登録をやり直す（試験用）"""
    global _loaded
    with _lock:
        _loaded = None


def register(module):
    """コードからバックエンドを足す（試験やアプリへの組み込み用）"""
    modules()
    with _lock:
        _loaded.insert(0, module)


def for_endpoint(endpoint):
    return next((m for m in modules() if str(endpoint or "").startswith(m.PREFIX)), None)


def for_request(request_id):
    rid = str(request_id or "")
    return next((m for m in modules() if getattr(m, "RID_PREFIX", None) and rid.startswith(m.RID_PREFIX)), None)


def for_url(url):
    u = str(url or "")
    return next((m for m in modules() if getattr(m, "URL_SCHEME", None) and u.startswith(m.URL_SCHEME)), None)


def prefixes():
    return tuple(m.PREFIX for m in modules())


def listing():
    """管理画面用：バックエンドごとの状態（キーそのものは返さない）"""
    out = []
    for m in modules():
        st = {}
        try:
            st = m.status() if hasattr(m, "status") else {}
        except Exception as e:
            st = {"error": str(e)[:200]}
        out.append({"module": m.__name__, "prefix": m.PREFIX, **st})
    return out
