"""管理者：生成リソースの制御面（②モデルの割り当て。決まりは motto_studio/resources.py の先頭）
GET  /api/admin/resources[?fw=フレームワーク] → {kinds, functions, providers: {kind: [...]}, efforts, frameworks, fw}
POST /api/admin/resources {function, provider?, model?, items?, extra?}   provider＝null（llm）で既定に戻す
"""
from .. import resources as RS
from . import route
from .admin_users import _admin_only


@route("GET", r"/api/admin/resources", admin=True)
def get_resources(h, q):
    if _admin_only(h):
        return
    return h._json(RS.listing(fw=q.get("fw") or None))


@route("POST", r"/api/admin/resources", admin=True)
def post_resources(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    try:
        RS.assign(str(d.get("function") or ""), d.get("provider"), d.get("model"), items=d.get("items"), extra=d.get("extra"), by=(h.user or {}).get("id"))
    except KeyError as e:
        return h._error(str(e.args[0]), 404)
    except ValueError as e:
        return h._error(str(e), 400)
    from .. import infra as INF
    INF.apply_runtime()                                              # 読み込み済みの値（選べる動画モデルなど）を入れ替える
    return h._json(RS.listing(fw=d.get("fw") or None))               # 表示で選んでいるフレームワークのまま描き直す
