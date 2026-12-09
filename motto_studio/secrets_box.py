"""API キーなどの秘密を DB に暗号化して置く（標準ライブラリだけ）。

方式：鍵から HMAC-SHA256 のカウンタで鍵ストリームを作って XOR（暗号化）→ 全体に HMAC-SHA256（改ざん検知）。
暗号化用と認証用の鍵は主鍵から別々に導く。形式は "v1:" + base64(nonce16 | 暗号文 | tag32)。
主鍵：環境変数 MOTTO_SECRET_KEY（64 桁の 16 進）。無ければ DB と同じフォルダの .secret_key を初回に作る（0600。Git に入れない）。
主鍵を失うと保存したキーは読めない（もう一度入れ直す）。
"""
import base64
import hashlib
import hmac
import os
import pathlib
import secrets
import threading

PREFIX = "v1:"
_lock = threading.Lock()
_cache = {}


def _key_file():
    from . import db as DB
    return DB.path().parent / ".secret_key"


def master_key():
    env = (os.environ.get("MOTTO_SECRET_KEY") or "").strip()
    if env:
        try:
            k = bytes.fromhex(env)
        except ValueError:
            raise RuntimeError("MOTTO_SECRET_KEY は 64 桁の 16 進にしてください")
        if len(k) != 32:
            raise RuntimeError("MOTTO_SECRET_KEY は 64 桁の 16 進にしてください")
        return k
    f = _key_file()
    with _lock:
        if str(f) in _cache:
            return _cache[str(f)]
        if not f.exists():
            f.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(secrets.token_hex(32))
        k = bytes.fromhex(pathlib.Path(f).read_text().strip())
        _cache[str(f)] = k
        return k


def _subkeys(mk):
    return hmac.new(mk, b"motto-enc", hashlib.sha256).digest(), hmac.new(mk, b"motto-mac", hashlib.sha256).digest()


def _stream(k, nonce, n):
    out, i = bytearray(), 0
    while len(out) < n:
        out += hmac.new(k, nonce + i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def seal(plain):
    if plain is None or plain == "":
        return None
    ek, mk = _subkeys(master_key())
    data = plain.encode("utf-8")
    nonce = secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _stream(ek, nonce, len(data))))
    tag = hmac.new(mk, nonce + ct, hashlib.sha256).digest()
    return PREFIX + base64.b64encode(nonce + ct + tag).decode("ascii")


def open_(sealed):
    if not sealed:
        return None
    if not sealed.startswith(PREFIX):
        raise ValueError("形式が違います")
    raw = base64.b64decode(sealed[len(PREFIX):])
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    ek, mk = _subkeys(master_key())
    if not hmac.compare_digest(tag, hmac.new(mk, nonce + ct, hashlib.sha256).digest()):
        raise ValueError("鍵が違うか、データが壊れています（主鍵 .secret_key を確かめてください）")
    return bytes(a ^ b for a, b in zip(ct, _stream(ek, nonce, len(ct)))).decode("utf-8")


def hint(plain):
    """画面に出す目印（末尾 4 文字だけ）"""
    return ("…" + plain[-4:]) if plain and len(plain) > 8 else "…"
