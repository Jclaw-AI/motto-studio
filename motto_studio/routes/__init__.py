"""v2 の API の振り分け。server.py の長い if の連なりを、機能ごとのモジュールに少しずつ移す。

使い方（各モジュール）：
    from . import route

    @route("GET", r"/api/admin/settings", admin=True)
    def list_settings(h, q):          # h＝server.Handler（h.user・h._json・h._error・h._read_json が使える）、q＝クエリ
        return h._json({...})

    @route("POST", r"/api/teams/(?P<tid>[a-z][a-z0-9_]*)/rename")
    def rename(h, q, tid):            # 名前つきグループはキーワード引数で渡る
        ...

server.py の _do_GET・_do_POST はログインの確認（_gate）のあと、まず dispatch() を呼ぶ。ここで受けなかった道は今までどおり server.py の if で処理する。
例外の扱い（ValueError → 400 など）は server.py の _do_GET・_do_POST の try と同じ。
"""
import importlib
import re

from .. import auth as AUTH

_ROUTES = []          # [(method, compiled_regex, fn, admin)]
MODULES = ["admin_users", "admin_settings", "admin_ai", "admin_infra", "admin_monitor", "admin_price", "admin_resources", "admin_frameworks", "account", "library", "signup", "pages", "v1", "mcp_http", "status"]   # 読み込むモジュール（足したらここにも書く）
_loaded = False


def route(method, pattern, admin=False):
    """道を登録する。admin=True は管理者だけ（認証なしで動かしているときは誰でも）"""
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        _ROUTES.append((method.upper(), rx, fn, admin))
        return fn
    return deco


def _load():
    global _loaded
    if not _loaded:
        for m in MODULES:
            importlib.import_module(f"{__name__}.{m}")
        _loaded = True


def is_admin(user):
    return (not AUTH.enabled()) or bool(user and user.get("admin"))


def dispatch(h, method, path, q):
    """受け持つ道なら処理して True。そうでなければ False（server.py の続きに任せる）"""
    _load()
    for meth, rx, fn, admin in _ROUTES:
        if meth != method:
            continue
        m = rx.match(path)
        if not m:
            continue
        if admin and not is_admin(h.user):
            h._error("管理者だけが使えます", 403)
            return True
        fn(h, q, **m.groupdict())
        return True
    return False


def table():
    """登録されている道の一覧（試験・API の一覧用）"""
    _load()
    return [(meth, rx.pattern.strip("^$"), fn.__module__.rsplit(".", 1)[-1] + "." + fn.__name__, admin) for meth, rx, fn, admin in _ROUTES]
