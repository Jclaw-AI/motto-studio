"""価格表。費用はすべてここの単価で数える（生成のときの記録・見積・上限・費用の集計が同じ値を使う）。
  言語モデル  … 100 万 tokens あたりの入力・出力（llm.PRICES ＋ 管理画面の値）
  画像モデル  … 1 枚あたり
  動画モデル  … 1 秒あたり（解像度ごと）
既定の単価は 0（使う API の料金表を見て、管理画面の価格表に入れる）。変えた値は settings（scope "price"）に残す。
送り先が実際の額を返すものは、記録では実額を優先する（generation.log_cost）。"""
import json

from . import db as DB
from . import project as P

SCOPE = "price"


def _stored(key):
    r = DB.q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE, key))
    if not r:
        return None
    try:
        return json.loads(r["value"])
    except ValueError:
        return None


def _put(key, value, by=None):
    if value is None:
        DB.ex("DELETE FROM settings WHERE scope=? AND key=?", (SCOPE, key))
        return
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET "
          "value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by", (SCOPE, key, json.dumps(value), P.now_iso(), by))


def _num(v, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name}は数で入れてください") from None
    if x < 0 or x > 1000:
        raise ValueError(f"{name}は 0〜1000 の数です")
    return round(x, 6)


# ---------------------------------------------------------------- 画像

def _image_defaults():
    """画像のキー → (名前, 既定の 1 枚の額, 種類)"""
    from . import config as C
    from . import openai_image as OI
    legacy = float(C.get("image.openai_usd") or 0)                   # 設定の「1 枚の目安」（選んでいるモデルの既定に使う）
    out = {}
    for m in dict.fromkeys(list(OI.MODELS) + [OI.model()]):
        out["openai:" + m] = (m, legacy if m == OI.model() else 0.0, "openai")
    return out


def image_key(endpoint):
    """生成の記録の endpoint → 価格表のキー"""
    return str(endpoint or "")


def image_usd(key, default=None):
    """1 枚の額（管理画面の値 → 既定）"""
    key = image_key(key)
    v = _stored("image:" + key)
    if v is not None:
        return float(v)
    if default is not None:
        return float(default)
    return _image_defaults().get(key, ("", 0.0, ""))[1]


# ---------------------------------------------------------------- 動画

def video_per_sec(model, resolution):
    """1 秒の額（解像度ごと。管理画面の値 → 既定）。解像度が表に無ければ最初の値"""
    v = _stored("video:" + model.key) or {}
    table = dict(model.price_per_sec, **{k: float(x) for k, x in v.items()})
    if not table:
        return 0.0
    return float(table.get(resolution, next(iter(table.values()))))


# ---------------------------------------------------------------- 一覧と保存（管理画面）

def catalog():
    """管理画面の価格表：{llm: [...], image: [...], video: [...]}"""
    from . import llm as L
    from . import models as M
    from . import infra as INF
    uses = {}                                                          # モデル → それを使っている仕事と送り先（使用中・単価の基準の印。いまどの単価で数えているかを見せる）
    for task in L.TASKS:
        r = L.route(task)
        if r.get("model"):
            uses.setdefault(r["model"], []).append({"task": task, "provider": r.get("provider")})
    llm = [{"key": k, "input": v["input"], "output": v["output"], "changed": v["source"] == "db",
            "basis": ("derived" if _stored("src:llm:" + k) else "manual") if v["source"] == "db" else "default",
            "derived_month": (_stored("src:llm:" + k) or {}).get("month") if v["source"] == "db" else None,
            "in_use": [u["task"] for u in uses.get(k, [])],
            "billing": "api" if k in uses else None,
            "default": list(L.PRICES.get(k, (None, None)))} for k, v in sorted(L.prices().items())]
    image = []
    cur = set(current_image_keys())
    for k, (name, dflt, kind) in _image_defaults().items():
        st = _stored("image:" + k)
        image.append({"key": k, "name": name, "kind": kind, "usd": float(st) if st is not None else dflt, "default": dflt, "changed": st is not None,
                      "basis": ("derived" if _stored("src:image:" + k) else "manual") if st is not None else "default",
                      "derived_month": (_stored("src:image:" + k) or {}).get("month") if st is not None else None, "in_use": k in cur})
    video = []
    enabled = list(M.ENABLED_VIDEO_MODELS)
    for k, m in M.VIDEO_MODELS.items():
        st = _stored("video:" + k) or {}
        src = _stored("src:video:" + k) or _stored("video_src:" + k)      # 月の照合（実際の費用）から出した値か（{month}）
        pid = INF.provider_of(k)
        video.append({"key": k, "name": m.name_ja, "own": False, "provider": pid,
                      "per_sec": {r: float(st.get(r, m.price_per_sec.get(r, 0.0))) for r in (m.price_per_sec or {r: 0 for r in m.resolutions})},
                      "default": dict(m.price_per_sec), "changed": bool(st),
                      "basis": ("derived" if src else "manual") if st else "default", "derived_month": (src or {}).get("month") if st else None,
                      "in_use": k in enabled, "is_default": bool(enabled) and enabled[0] == k})
    return {"llm": llm, "image": image, "video": video}


def current_image_keys():
    """いま画像を作るときに使う価格表のキー"""
    from . import openai_image as OI
    return ["openai:" + OI.model()]


def set_price(kind, key, value, by=None, src_month=None):
    """価格を変える。value＝None で既定に戻す。src_month＝月の照合（その月の実際）から出した値なら その月（価格表に「◯月の実際から」と出す。手で直すと消える）。
    llm：{input, output}（100 万 tokens あたり）／image：数（1 枚）／video：{解像度: 数}（1 秒）"""
    _put("src:" + str(kind) + ":" + str(key), {"month": src_month} if src_month and value is not None else None, by)
    _put("video_src:" + str(key), None, by) if kind == "video" else None
    if kind == "llm":
        from . import llm as L
        if value is None:
            return L.set_price(key, None, None, by=by)
        return L.set_price(key, _num(value.get("input"), "入力の単価"), _num(value.get("output"), "出力の単価"), by=by)
    if kind == "image":
        if key not in _image_defaults():
            raise KeyError("その画像モデルはありません")
        return _put("image:" + key, None if value is None else _num(value, "1 枚の額"), by)
    if kind == "video":
        from . import models as M
        m = M.VIDEO_MODELS.get(key)
        if m is None:
            raise KeyError("その動画モデルはありません")
        if value is None:
            return _put("video:" + key, None, by)
        res = set(m.price_per_sec) | set(m.resolutions)
        bad = [r for r in value if r not in res]
        if bad:
            raise ValueError(f"このモデルに無い解像度です：{'、'.join(bad)}")
        return _put("video:" + key, {r: _num(x, "1 秒の額") for r, x in value.items()}, by)
    raise KeyError("種類は llm・image・video のどれかです")


def llm_equiv_usd(model, usage):
    """1 回の使用量を、価格表の単価で直した額。単価が無いモデルは None"""
    from . import llm as L
    pi, po = L.price_of(model)
    if not (pi or po):
        return None
    u = usage or {}
    return L.cost_usd(model, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                      int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0))


def own_video_cost(endpoint, seconds):
    """自前の送り先の 1 本の額（価格表の 1 秒の単価 × 秒数）。価格表で決めるので、ここでは追加の額なし"""
    return None
