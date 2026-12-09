"""API トークン。外部のツール・スクリプト・MCP が `Authorization: Bearer dra_…` で使う。

- トークンそのものは作ったときに 1 回だけ見せ、DB には SHA-256 だけを置く
- 範囲（scopes）：read＝読むだけ／write＝作品の作成・変更・AI への依頼・生成（上限を消費する）／admin＝管理者の API（管理者だけが付けられる）
- 持ち主が停止・削除されたトークンは使えない。期限（日数）を付けられる
"""
import hashlib
import secrets
import time

from . import db as DB
from . import project as P

PREFIX = "dra_"
SCOPES = ("read", "write", "admin")
MAX_PER_USER = 20


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row(r):
    d = {k: r[k] for k in ("id", "user", "name", "prefix", "created_at", "expires_at", "last_used_at")}
    d["scopes"] = r["scopes"].split(",") if r["scopes"] else []
    d["revoked"] = bool(r["revoked"])
    d["expired"] = bool(r["expires_at"] and r["expires_at"] < P.now_iso())
    return d


def create(user, name, scopes=("read",), days=90):
    """トークンを作る。戻り値 (トークンの文字列＝1 回だけ, 行)"""
    from . import auth as AUTH
    u = AUTH.get_user(user)
    if not u:
        raise KeyError(f"ユーザー '{user}' がいません")
    scopes = [s for s in dict.fromkeys(scopes or ()) if s]
    if not scopes or any(s not in SCOPES for s in scopes):
        raise ValueError("範囲は read・write・admin から選んでください")
    if "admin" in scopes and not u.get("admin"):
        raise PermissionError("admin の範囲は管理者だけが付けられます")
    days = int(days or 0)
    if days < 0 or days > 730:
        raise ValueError("期限は 0〜730 日にしてください（0＝期限なし）")
    n = DB.q1("SELECT COUNT(*) n FROM api_tokens WHERE user=? AND revoked=0", (user,))["n"]
    if n >= MAX_PER_USER:
        raise ValueError(f"トークンは 1 人 {MAX_PER_USER} 個までです。使っていないものを取り消してください")
    token = PREFIX + secrets.token_urlsafe(32)
    tid = secrets.token_hex(6)
    exp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + days * 86400)) if days else None
    DB.ex("INSERT INTO api_tokens(id,user,name,hash,prefix,scopes,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)",
          (tid, user, (name or "").strip()[:60] or "token", _hash(token), token[:8], ",".join(scopes), P.now_iso(), exp))
    return token, _row(DB.q1("SELECT * FROM api_tokens WHERE id=?", (tid,)))


def list_for(user=None):
    if user:
        rows = DB.q("SELECT * FROM api_tokens WHERE user=? ORDER BY created_at DESC", (user,))
    else:
        rows = DB.q("SELECT * FROM api_tokens ORDER BY created_at DESC")
    return [_row(r) for r in rows]


def revoke(tid, user=None):
    """取り消す。user を渡すとその人のトークンだけ（管理者は None で誰のでも）"""
    sql, args = "UPDATE api_tokens SET revoked=1 WHERE id=?", [tid]
    if user:
        sql += " AND user=?"
        args.append(user)
    if DB.ex(sql, args).rowcount == 0:
        raise KeyError("そのトークンはありません")


def verify(token):
    """有効なら (ユーザー（画面用の形）, scopes, トークン id)。無効なら None"""
    from . import auth as AUTH
    if not token or not token.startswith(PREFIX):
        return None
    r = DB.q1("SELECT * FROM api_tokens WHERE hash=?", (_hash(token),))
    if r is None or r["revoked"] or (r["expires_at"] and r["expires_at"] < P.now_iso()):
        return None
    u = AUTH.get_user(r["user"])
    if u is None or u.get("disabled"):
        return None
    scopes = r["scopes"].split(",")
    if "admin" in scopes and not u.get("admin"):                       # 管理者でなくなった人のトークンは admin を失う
        scopes = [s for s in scopes if s != "admin"]
    if not r["last_used_at"] or r["last_used_at"] < time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() - 600)):
        DB.ex("UPDATE api_tokens SET last_used_at=? WHERE id=?", (P.now_iso(), r["id"]))   # 10 分に 1 回だけ書く
    return AUTH.public(u), scopes, r["id"]
