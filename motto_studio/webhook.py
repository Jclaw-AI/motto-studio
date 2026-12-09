"""進み具合の Webhook。

工場の節目（始めた・完成した・公開した・止まった）を、設定した住所へ JSON で POST する。
住所は infra の MOTTO_PROGRESS_WEBHOOK（空なら何も送らない）。受け手が本物か確かめられるように、
本文の HMAC-SHA256 を X-Motto-Signature: sha256=<hex> に付ける（鍵は MOTTO_PROGRESS_WEBHOOK_SECRET）。
送れなくても制作は止めない（ログに残すだけ）。
"""
import hashlib
import hmac
import json
import time
import urllib.request

TIMEOUT_SEC = 5
SIGNATURE_HEADER = "X-Motto-Signature"


def sign(secret, body):
    """本文（bytes）の署名ヘッダーの値。鍵が無ければ None（署名を付けない）"""
    if not secret:
        return None
    return "sha256=" + hmac.new(str(secret).encode(), body, hashlib.sha256).hexdigest()


def post(url, payload, secret=None, timeout=TIMEOUT_SEC):
    """payload を JSON で POST する。失敗は例外のまま返す（呼ぶ側で扱いを決める）。返り値は HTTP の状態コード"""
    body = json.dumps(payload, ensure_ascii=False, default=str).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "motto-studio-webhook"}
    sig = sign(secret, body)
    if sig:
        headers[SIGNATURE_HEADER] = sig
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def push(event, payload):
    """進み具合を 1 件送る。住所が無ければ何もしない。失敗しても例外を投げない（工場の歩みを止めないため）"""
    from . import infra as INF
    try:
        url = (INF.get("MOTTO_PROGRESS_WEBHOOK") or "").strip()
    except Exception:
        return False
    if not url:
        return False
    try:
        secret = INF.get("MOTTO_PROGRESS_WEBHOOK_SECRET") or ""
    except Exception:
        secret = ""
    try:
        post(url, {"event": event, "at": time.time(), **(payload or {})}, secret=secret)
        return True
    except Exception as e:
        print(f"[webhook] {event} を送れませんでした：{type(e).__name__}: {str(e)[:200]}", flush=True)
        return False
