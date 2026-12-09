"""管理者：価格表（言語・画像・動画モデルの単価を 1 か所で）
GET  /api/admin/price → {llm, image, video}
POST /api/admin/price {kind: llm|image|video, key, value}   value＝null で既定に戻す
  llm：{input, output}（100 万 tokens あたり USD）／image：数（1 枚 USD）／video：{解像度: 数}（1 秒 USD）
"""
from .. import pricing as PR
from . import route
from .admin_users import _admin_only


@route("GET", r"/api/admin/price", admin=True)
def get_price(h, q):
    if _admin_only(h):
        return
    return h._json(PR.catalog())


@route("POST", r"/api/admin/price", admin=True)
def post_price(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    try:
        PR.set_price(d.get("kind"), str(d.get("key") or ""), d.get("value"), by=(h.user or {}).get("id"))
    except KeyError as e:
        return h._error(str(e.args[0]), 404)
    except ValueError as e:
        return h._error(str(e), 400)
    return h._json(PR.catalog())
