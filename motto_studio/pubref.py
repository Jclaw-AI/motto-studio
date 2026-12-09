"""参照画像の期限つき公開 URL（参照画像を公開 URL でしか受け取らない送り先のため）。
URL は /pubref/<作品からの相対パスを base64>/<期限の UNIX 秒>/<署名>.jpg。署名は秘密の鍵で HMAC。期限（既定 2 時間）を過ぎるか 1 文字でも変えると 404。
返すのは projects/ の中の画像だけで、長辺 1600px の JPEG。ログインの外で配る（リバースプロキシで /pubref/* だけ通す）。
公開する入口の住所は管理画面か環境変数の MOTTO_PUBLIC_URL（例 https://studio.example.com）"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from . import project as P

TTL_SECONDS = 2 * 3600
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
AUDIO_EXT = (".wav", ".mp3", ".m4a", ".ogg", ".flac")       # 声の見本（そのままのファイルを配る）


def _secret_path():
    from . import auth as AUTH
    return AUTH.AUTH_DIR / ".pubref_secret"


def _secret():
    p = _secret_path()
    if not p.exists():                                                    # 初回に作る（本人だけ読める）
        p.write_text(secrets.token_hex(32), encoding="utf-8")
        os.chmod(p, 0o600)
    return p.read_text(encoding="utf-8").strip().encode()


def public_base():
    from . import infra as INF
    return (INF.get("MOTTO_PUBLIC_URL") or "").rstrip("/")


def _sign(rel, exp):
    return hmac.new(_secret(), f"{rel}|{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def make_url(path, ttl=TTL_SECONDS):
    """projects/ の中の画像の、期限つき公開 URL"""
    base = public_base()
    if not base:
        raise RuntimeError("公開の住所（MOTTO_PUBLIC_URL）が設定されていません。管理画面か .env に MOTTO_PUBLIC_URL=https://… を書いてください")
    rel = str(Path(path).resolve().relative_to(P.PROJECTS_DIR.resolve()))
    exp = int(time.time()) + int(ttl)
    enc = base64.urlsafe_b64encode(rel.encode()).decode().rstrip("=")
    ext = Path(rel).suffix.lower() if Path(rel).suffix.lower() in AUDIO_EXT else ".jpg"   # 画像は縮小 JPEG、音声はそのまま
    return f"{base}/pubref/{enc}/{exp}/{_sign(rel, exp)}{ext}"


def payload(f):
    """配る中身と種類：画像は長辺 1600px の JPEG、音声はそのまま"""
    import mimetypes
    if f.suffix.lower() in AUDIO_EXT:
        return f.read_bytes(), (mimetypes.guess_type(str(f))[0] or "audio/mpeg")
    return _jpeg_bytes(f), "image/jpeg"


def _jpeg_bytes(f, side=1600):
    """画像を長辺 side px 以下の JPEG にする"""
    import io
    from PIL import Image
    with Image.open(f) as im:
        im = im.convert("RGB")
        im.thumbnail((side, side))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90)
        return buf.getvalue()


def resolve(enc, exp, sig):
    """URL の部品から、配ってよい画像のパスを返す（だめなら None）"""
    try:
        exp = int(exp)
        rel = base64.urlsafe_b64decode(enc + "=" * (-len(enc) % 4)).decode()
    except Exception:
        return None
    if exp < time.time() or not hmac.compare_digest(_sign(rel, exp), sig):
        return None
    base = P.PROJECTS_DIR.resolve()
    f = (base / rel).resolve()
    if base not in f.parents or f.suffix.lower() not in IMAGE_EXT + AUDIO_EXT or not f.is_file():
        return None
    return f
