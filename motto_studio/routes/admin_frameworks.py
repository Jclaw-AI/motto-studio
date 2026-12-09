"""管理者：フレームワーク（FW）を管理画面から足す・隠す・取り出す（決まりは motto_studio/framework.py の「管理画面で足す」）
GET  /api/admin/frameworks → {items: [...], spec, zip_max}
POST /api/admin/frameworks {op: "add", name, title?, note?, zip_b64} → {added: {...}, items}
POST /api/admin/frameworks {op: "hide" | "show", id} → {items}   id は元からある版・足した版・"_standard"（作り始める欄の「標準（今の全自動）」）
GET  /api/admin/frameworks/export?id=<版の id> → zip
"""
import base64
import binascii

from .. import framework as FW
from . import route
from .admin_users import _admin_only


def _view():
    return {"items": FW.admin_list(), "spec": FW.SPEC, "zip_max": FW.ZIP_MAX_BYTES, "standard": FW.STANDARD, "standard_hidden": FW.standard_hidden()}


@route("GET", r"/api/admin/frameworks", admin=True)
def list_fw(h, q):
    if _admin_only(h):
        return
    return h._json(_view())


@route("POST", r"/api/admin/frameworks", admin=True)
def post_fw(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    op = d.get("op")
    try:
        if op == "add":
            try:
                data = base64.b64decode(str(d.get("zip_b64") or ""), validate=True)
            except (binascii.Error, ValueError):
                return h._error("zip のファイルではありません")
            res = FW.add_from_zip(data, str(d.get("name") or "").strip(), user=h.user, note=str(d.get("note") or "").strip()[:200],
                                  title_name=str(d.get("title") or "").strip() or None)
            return h._json(dict(_view(), added=res))
        if op in ("hide", "show"):
            FW.set_hidden(str(d.get("id") or ""), op == "hide")
            return h._json(_view())
    except ValueError as e:
        return h._error(str(e), 400)
    return h._error("不明な操作です", 404)


@route("GET", r"/api/admin/frameworks/export", admin=True)
def export_fw(h, q):
    if _admin_only(h):
        return
    try:
        name, data = FW.export_zip(str(q.get("id") or ""))
    except ValueError as e:
        return h._error(str(e), 404)
    h.send_response(200)
    h.send_header("Content-Type", "application/zip")
    h.send_header("Content-Disposition", f'attachment; filename="{name}"')
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    h.wfile.write(data)
