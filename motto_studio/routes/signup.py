"""新規登録。ログインの外から使う（server.py の _gate で通している）
GET  /api/signup   → {"mode": "off"|"invite"|"open", "auth": bool}
POST /api/signup   {"id", "name", "password", "invite", "email"} → 登録してそのままログイン（Cookie を返す）
"""
import threading
import time

from .. import auth as AUTH
from . import route

PER_IP_HOUR = 5                       # 同じ接続元から 1 時間に登録できる数（大量登録への備え）
_hits = {}
_lock = threading.Lock()


@route("GET", r"/api/signup")
def info(h, q):
    return h._json({"mode": AUTH.signup_mode(), "auth": AUTH.enabled()})


@route("POST", r"/api/signup")
def signup(h, q):
    d = h._read_json()
    if not AUTH.enabled():
        return h._error("認証なしで動いているので登録は要りません", 400)
    ip, now = h._client_ip(), time.time()
    with _lock:
        lst = [t for t in _hits.get(ip, []) if now - t < 3600]
        if len(lst) >= PER_IP_HOUR:
            return h._error("登録が続いています。しばらくしてからお試しください", 429)
        _hits[ip] = lst + [now]
    try:
        u = AUTH.signup(d.get("id"), d.get("name"), d.get("password"), invite=d.get("invite"), email=d.get("email"))
    except PermissionError as e:
        return h._error(str(e), 403)
    sid = AUTH.login(u["id"], d.get("password"), ip=ip, ua=h.headers.get("User-Agent", ""))
    return h._json({"ok": True, "me": AUTH.user_of(sid)}, headers=[h._cookie_header(sid)])
