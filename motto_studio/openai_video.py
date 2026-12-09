"""組み込みの動画バックエンド：OpenAI Videos API の形（既定の送り先は APIRouter）。

  POST {base}/videos                 multipart：model, prompt, seconds, size, input_reference（画像ファイル）
  GET  {base}/videos/{id}            → {"id", "status": queued|in_progress|completed|failed, "progress", "error"}
  GET  {base}/videos/{id}/content    → mp4

送り先とキー：環境変数 MOTTO_VIDEO_BASE_URL・MOTTO_VIDEO_API_KEY があればそれ（自前の推論サーバーなど）。
無ければ管理画面「AI」に登録した OpenAI 互換のアカウント（設定 video.openai_account。空なら使える先頭）。
参照画像は先頭の 1 枚（絵コンテ）を input_reference で送る。設定 video.extra_refs を on にすると、残りの画像も
input_reference を繰り返して送る（複数枚を受け取れる送り先だけ）。
"""
import json
import mimetypes
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .generation import GenBlocked, GenFailed, STATUS

PREFIX = "openai:"
RID_PREFIX = "oaiv-"
URL_SCHEME = "openai-video://"
DEFAULT_BASE = "https://apirouter.jp/v1"
SIZES = {
    ("9:16", "480p"): "480x854", ("16:9", "480p"): "854x480",
    ("9:16", "720p"): "720x1280", ("16:9", "720p"): "1280x720",
    ("9:16", "1080p"): "1080x1920", ("16:9", "1080p"): "1920x1080",
    ("1:1", "480p"): "480x480", ("1:1", "720p"): "720x720", ("1:1", "1080p"): "1080x1080",
}
STATUS_ALIASES = {"succeeded": "completed", "success": "completed", "done": "completed", "finished": "completed",
                  "running": "in_progress", "processing": "in_progress", "pending": "queued", "submitted": "queued",
                  "error": "failed", "cancelled": "failed", "canceled": "failed"}


def _cfg(key):
    from . import config as C
    try:
        return C.get(key)
    except KeyError:
        return None


def target():
    """(base_url, key)。キーが無ければ key は空"""
    from . import infra as INF
    base, vkey = INF.get("MOTTO_VIDEO_BASE_URL"), INF.get("MOTTO_VIDEO_API_KEY")
    if base:
        return base.rstrip("/"), vkey
    from . import llm as L
    want = _cfg("video.openai_account") or ""
    aid = L.account_for("openai", account=want or None)
    acc = L.get_account(aid, reveal=True) if aid else None
    if not acc:
        return DEFAULT_BASE, vkey
    return (acc.get("base_url") or DEFAULT_BASE).rstrip("/"), vkey or acc.get("key") or ""


def configured():
    from . import infra as INF
    base, key = target()
    return bool(key) or bool(INF.get("MOTTO_VIDEO_BASE_URL"))


def test():
    """届くか確かめる（GET {base}/models。キーが正しいかも分かる）"""
    base, key = target()
    req = urllib.request.Request(base + "/models", headers=_headers(key))
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return {"ok": r.status < 400, "error": "", "detail": base}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": None, "detail": f"{base}（/models はありませんが、届いています）"}
        return {"ok": False, "error": f"HTTP {e.code}：{_error_text(e)[:200]}", "detail": base}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"ok": False, "error": f"届きません：{e}", "detail": base}


def status():
    base, _ = target()
    return {"configured": configured(), "base_url": base}


def _headers(key, extra=None):
    h = {"User-Agent": "motto-studio/1.0", "Accept": "application/json"}
    if key:
        h["Authorization"] = "Bearer " + key
    h.update(extra or {})
    return h


def _error_text(e):
    body = e.read()[:800].decode("utf-8", "replace")
    try:
        d = json.loads(body)
        err = d.get("error")
        msg = (err.get("message") if isinstance(err, dict) else err) or d.get("message") or body
    except ValueError:
        msg = body
    return str(msg)


def _raise_http(e, what):
    msg = _error_text(e)
    low = msg.lower()
    if e.code in (400, 422) and any(w in low for w in ("moderation", "safety", "policy", "blocked", "sensitive")):
        raise GenBlocked(f"{what}：内容の審査で断られました（{msg[:300]}）") from None
    if e.code in (401, 403):
        raise GenFailed(f"{what}：API キーが無効です（HTTP {e.code}）。管理画面の「AI」のアカウントを確かめてください") from None
    if e.code == 402 or "insufficient" in low or "balance" in low:
        raise GenFailed(f"{what}：残高が足りません（HTTP {e.code}）") from None
    raise GenFailed(f"{what}：{msg[:400]}（HTTP {e.code}）") from None


def _multipart(fields, files):
    boundary = "----motto" + uuid.uuid4().hex
    out = bytearray()
    for k, v in fields:
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k, path in files:
        p = Path(path)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{p.name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode()
        out += p.read_bytes() + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def size_for(aspect, resolution):
    return SIZES.get((aspect or "9:16", resolution or "720p")) or SIZES[("9:16", "720p")]


def submit(endpoint, args):
    base, key = target()
    model = endpoint[len(PREFIX):]
    fields = [("model", model), ("prompt", args.get("prompt") or ""), ("seconds", str(int(args.get("duration") or 8))),
              ("size", size_for(args.get("aspect_ratio"), args.get("resolution")))]
    refs = [r for r in (args.get("reference_images") or []) if r and Path(r).exists()]
    if not _cfg("video.extra_refs"):
        refs = refs[:1]
    body, ctype = _multipart(fields, [("input_reference", r) for r in refs])
    req = urllib.request.Request(base + "/videos", data=body, method="POST", headers=_headers(key, {"Content-Type": ctype}))
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        _raise_http(e, "動画の依頼")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GenFailed(f"動画の送り先に届きません：{e}") from None
    vid = d.get("id")
    if not vid:
        raise GenFailed(f"動画の依頼の返事に id がありません：{str(d)[:300]}")
    return RID_PREFIX + str(vid)


def _get(path, timeout=60):
    base, key = target()
    req = urllib.request.Request(base + path, headers=_headers(key))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        _raise_http(e, "動画の状態")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GenFailed(f"動画の送り先に届きません：{e}") from None


def poll(endpoint, rid):
    vid = str(rid)[len(RID_PREFIX):]
    d = _get(f"/videos/{vid}")
    st = str(d.get("status") or "").lower()
    st = STATUS_ALIASES.get(st, st)
    if st == "completed":
        STATUS[rid] = {"stage": "completed", "position": None}
        return {"video": {"url": URL_SCHEME + vid}, "_request_id": rid}
    if st == "failed":
        err = d.get("error")
        msg = (err.get("message") if isinstance(err, dict) else err) or "動画を作れませんでした"
        low = str(msg).lower()
        if any(w in low for w in ("moderation", "safety", "policy", "sensitive")):
            raise GenBlocked(f"内容の審査で断られました：{msg}")
        raise GenFailed(str(msg)[:500])
    STATUS[rid] = {"stage": "queued" if st == "queued" else "in_progress", "position": None, "progress": d.get("progress")}
    return None


def download(url, dest):
    vid = str(url)[len(URL_SCHEME):]
    base, key = target()
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(f"{base}/videos/{vid}/content", headers=_headers(key, {"Accept": "*/*"}))
    try:
        with urllib.request.urlopen(req, timeout=300) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
    except urllib.error.HTTPError as e:
        _raise_http(e, "動画の受け取り")
    os.replace(part, dest)
    return dest


def cancel(rid):
    """OpenAI Videos API には中止の口が無い（DELETE は完成した動画を消す）。送り先には伝えない"""
    return False
