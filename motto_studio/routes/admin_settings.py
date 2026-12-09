"""管理者の設定表（motto_studio/config.py）の読み書き
GET  /api/admin/settings[?group=ai]     → {"settings": [...]}
POST /api/admin/settings  {"key", "value"}   value=null で既定（環境変数・default）に戻す
"""
from .. import config as C
from . import route


@route("GET", r"/api/admin/settings", admin=True)
def list_settings(h, q):
    return h._json({"settings": C.listing(q.get("group") or None)})


@route("POST", r"/api/admin/settings", admin=True)
def put_setting(h, q):
    d = h._read_json()
    key = d.get("key")
    if key not in C.DEFS:
        return h._error(f"設定 '{key}' はありません", 404)
    C.put(key, d.get("value"), by=(h.user or {}).get("id"))
    row = next(r for r in C.listing() if r["key"] == key)
    return h._json({"ok": True, "setting": row})
