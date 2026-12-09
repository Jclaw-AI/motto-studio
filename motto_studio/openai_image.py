"""OpenAI の Images API で素材の画像を作る（v2）。

使うアカウントは管理画面の「AI」に登録した OpenAI のアカウント（キーは暗号化して保存。motto_studio/llm）。
設定（motto_studio/config.py）：image.engine＝openai のとき使う／image.openai_account＝アカウントの id（空なら使える先頭）／
image.openai_model＝モデル／image.openai_usd＝1 枚の目安の金額（費用の集計に載せる額。OpenAI の請求が正）。
呼び方：generate_image(model, prompt, ref_paths, dest_dir, aspect, report) → ([パス], USD)。
参照画像があれば images.edit（参照つき）、無ければ images.generate。返ってくる画像は b64_json。
"""
import base64
import threading
import time
import uuid
from pathlib import Path

from .generation import GenBlocked, GenFailed

PREFIX = "openai:"                                             # 画像のエンジンの印（"openai:gpt-image-2"）
MODELS = ("gpt-image-2.6-flare", "gpt-image-2", "gpt-image-1.5", "gpt-image-1-mini")   # 選べるモデルの例（管理画面の image.openai_model には、送り先が受け付ける名前なら何でも書ける）
SIZES = {"9:16": "1024x1536", "2:3": "1024x1536", "3:4": "1024x1536", "16:9": "1536x1024", "3:2": "1536x1024", "4:3": "1536x1024", "21:9": "1536x1024", "1:1": "1024x1024"}
MAX_REFS = 6
MAX_CHARS = 30000
_slots = {"n": 0, "sem": None}                                 # 同時に頼む数（設定 image.openai_parallel。変えたら次の依頼から効く）
_slots_lock = threading.Lock()


def _slot():
    n = max(1, int(_cfg("image.openai_parallel") or 4))
    with _slots_lock:
        if _slots["n"] != n:
            _slots.update(n=n, sem=threading.BoundedSemaphore(n))
        return _slots["sem"]


def _cfg(key):
    from . import config as C
    return C.get(key)


def account():
    """使う OpenAI のアカウント（キーつき）。無ければ None"""
    from . import llm as L
    want = _cfg("image.openai_account")
    rows = [a for a in L.list_accounts() if a["provider"] == "openai" and a.get("enabled")]
    row = next((a for a in rows if a["id"] == want), None) or (rows[0] if rows else None)
    return L.get_account(row["id"], reveal=True) if row else None


def model():
    return (_cfg("image.openai_model") or MODELS[0]).strip()


def image_ok():
    """画像を作るアカウントがあるか"""
    return account() is not None


def engine_model():
    """images.py が使う印："openai:<モデル>"（使わないなら None）"""
    return PREFIX + model() if image_ok() else None


def spec(key):
    m = key[len(PREFIX):] if key.startswith(PREFIX) else key
    from . import pricing as PR                                        # 1 枚の額は価格表（前の設定 image.openai_usd は既定として読む）
    return {"name_ja": m, "usd": PR.image_usd("openai:" + m), "args": {}}


def generate_image(key, prompt, ref_paths, dest_dir, aspect="16:9", report=lambda m: None, timeout=480):
    with _slot():
        return _generate(key, prompt, ref_paths, dest_dir, aspect, report, timeout)


def _generate(key, prompt, ref_paths, dest_dir, aspect, report, timeout):
    import openai
    acc = account()
    if not acc:                                                       # 管理画面で OpenAI を選んでいなくても、FW が OpenAI のモデルを決めた作品では使う
        raise GenFailed("画像を作る OpenAI 互換のアカウントがありません（管理画面の「AI」で登録。既定は APIRouter）")
    m = key[len(PREFIX):] if key.startswith(PREFIX) else key
    if len(prompt) > MAX_CHARS:
        raise GenFailed(f"画像の指示文は {MAX_CHARS} 文字までです（今 {len(prompt)} 文字）")
    client = openai.OpenAI(api_key=acc["key"], base_url=acc.get("base_url") or None, max_retries=2, timeout=timeout)
    refs = [Path(p) for p in list(ref_paths or [])[:MAX_REFS] if p and Path(p).exists()]
    report(f"OpenAI（{m}）で作っています…")
    files = []
    try:
        size = SIZES.get(aspect, "1024x1536")
        if refs:
            files = [open(p, "rb") for p in refs]
            res = client.images.edit(model=m, image=files, prompt=prompt, size=size, n=1)
        else:
            res = client.images.generate(model=m, prompt=prompt, size=size, n=1)
    except openai.BadRequestError as e:
        msg = str(getattr(e, "message", "") or e)[:300]
        if any(w in msg.lower() for w in ("moderation", "safety", "content_policy", "policy")):
            raise GenBlocked(f"OpenAI で拒否されました：{msg}") from None
        raise GenFailed(f"OpenAI の画像の生成が失敗しました：{msg}") from None
    except openai.AuthenticationError:
        raise GenFailed("OpenAI のキーが正しくありません（管理画面の「AI」のアカウントを確かめてください）") from None
    except openai.RateLimitError as e:
        raise GenFailed(f"OpenAI の利用の上限に達しました：{str(getattr(e, 'message', '') or e)[:200]}") from None
    except openai.APIError as e:
        raise GenFailed(f"OpenAI に届きません：{str(getattr(e, 'message', '') or e)[:200]}") from None
    finally:
        for f in files:
            f.close()
    data = (res.data or [None])[0]
    b64 = getattr(data, "b64_json", None) if data else None
    url = getattr(data, "url", None) if data else None
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"openai_{uuid.uuid4().hex[:10]}.png"
    if b64:
        out.write_bytes(base64.b64decode(b64))
    elif url:                                                     # 中継によっては画像を住所（url）で返す（b64_json しか読まず「画像がありません」にしていた可能性。未確認）
        out.write_bytes(_fetch_url(url))
    else:
        raise GenFailed(f"{NO_IMAGE}（{_shape(res)}）")          # 返ってきた形を残す（12:29 以降ほぼ全部これで、何が返ったか分からなかった）
    return [out], spec(key)["usd"]


NO_IMAGE = "OpenAI の応答に画像がありません"                  # 文を変えても直らない失敗の印（images.failure_kind が読む）


def _shape(res):
    """画像が無かった応答の形（件数・url の有無・書き換えられた文の頭）。画面と記録に出す短い文"""
    rows = list(getattr(res, "data", None) or [])
    rp = next((getattr(d, "revised_prompt", None) for d in rows if getattr(d, "revised_prompt", None)), "")
    return f"data {len(rows)} 件・url {'あり' if any(getattr(d, 'url', None) for d in rows) else 'なし'}" + (f"・revised_prompt: {rp[:80]}" if rp else "")


def _fetch_url(url, timeout=120):
    import urllib.request
    if url.startswith("data:"):                                   # data:image/png;base64,…
        return base64.b64decode(url.split(",", 1)[1])
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    if len(body) < 1000:
        raise GenFailed(f"{NO_IMAGE}（url の中身が {len(body)} バイト）")
    return body


# --- 不調の記憶：画像の無い応答が続いたら、しばらく OpenAI に送らない ---
DOWN_SEC = 600                                                # 不調とみたあと送らない秒数〔案〕
DOWN_AFTER = 2                                                # 何回続いたら不調とみるか〔案〕
_down = {"until": 0.0, "why": "", "streak": 0}
_down_lock = threading.Lock()


def mark_flaky(why):
    """文を変えても直らない失敗（画像なし・時間切れ）を 1 回数える。続いたら DOWN_SEC 秒は不調"""
    with _down_lock:
        _down["streak"] += 1
        if _down["streak"] >= DOWN_AFTER:
            _down.update(until=time.time() + DOWN_SEC, why=str(why)[:200])


def mark_ok():
    with _down_lock:
        _down.update(streak=0, until=0.0, why="")


def down():
    """不調の間は {"until", "why"}、それ以外は None"""
    with _down_lock:
        return dict(_down) if time.time() < _down["until"] else None
