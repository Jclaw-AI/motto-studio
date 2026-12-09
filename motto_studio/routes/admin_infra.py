"""管理者：供給元とモデル。生成サービス（供給元）の住所とキー・選べる動画モデル・画像を作る先・バックエンドの一覧
GET  /api/admin/infra   → {groups, values, switches, providers, catalog, video_models, image, backends}
POST /api/admin/infra   {"op": ...}
  value_set   {key, value}     秘密は暗号化して保存。value="" は「空」として保存（.env の値を打ち消す）
  value_reset {key}            管理画面の値を消して環境変数・.env に戻す
  video_models_set {keys: [...]}   並び順の先頭が新しい作品の既定
  video_default {key}          このモデルを選べるようにして、新しい作品の既定にする
  provider_save  {id, url?, key?, test?}   生成サービス（接続先＋キー）を保存。test=true なら続けて届くか確かめる
  provider_clear {id}          管理画面で保存した住所・キーを消す
  provider_add / provider_remove {id}
  provider_test  {id}          届くか確かめる
  image_set   {engine: auto|openai, account?, model?}   画像を作る先（OpenAI 互換の Images API）
変えたら infra.apply_runtime() でサーバーの中の値を入れ替える。
"""
import re

from .. import infra as INF
from .. import models as M
from . import route
from .admin_users import _admin_only


def _video_models(provs):
    from .. import pricing as PR
    enabled = list(M.ENABLED_VIDEO_MODELS)
    out = []
    for m in M.VIDEO_MODELS.values():
        pid = INF.provider_of(m.key)
        p = provs.get(pid)
        needs = [] if not p or p["state"] == "ready" else [{"kind": "provider", "key": p["id"], "label": p["label"], "state": p["state"]}]
        price = min(PR.video_per_sec(m, r) for r in (m.price_per_sec or {m.resolutions[0]: 0})) if (m.price_per_sec or m.resolutions) else None
        out.append({"key": m.key, "name": re.sub(r"\s*[（(].*?[）)]", "", m.name_ja).strip() or m.name_ja, "endpoint": m.endpoint,
                    "enabled": m.key in enabled, "fixed": False, "order": enabled.index(m.key) if m.key in enabled else None,
                    "experimental": m.experimental, "provider": pid, "needs": needs, "ready": not needs, "note": m.note_ja,
                    "max_refs": m.max_refs, "seconds": [m.fixed_seconds or m.min_seconds, m.fixed_seconds or m.max_seconds], "usd_per_sec": price})
    out.sort(key=lambda x: (x["order"] is None, x["order"] if x["order"] is not None else 0, x["key"]))
    return out


def _backends():
    from .. import backends as BK
    try:
        return BK.listing()
    except Exception as e:                                       # 自前のバックエンドが壊れていても画面は出す
        return [{"error": str(e)[:200]}]


def _state():
    listing = INF.listing()
    added = INF.providers_added()
    allp = INF.all_providers()
    provs = {pid: dict(INF.provider_state(pid), added=pid in added) for pid in allp}
    catalog = [{"id": pid, "kind": p["kind"], "label": p["label"], "note": p.get("note"), "added": pid in added} for pid, p in allp.items()]
    catalog.append({"id": "openai_image", "kind": "image", "label": {"ja": "OpenAI Images"}, "note": None, "added": True})
    return dict(listing, image=_image_state(), video_models=_video_models(provs),
                providers=[p for p in provs.values() if p["added"]], catalog=catalog, backends=_backends())


def _image_state():
    """画像を作る先（画面用）：{engine, account, model, usd, accounts, models, ready, using}"""
    from .. import config as C
    from .. import llm as L
    from .. import openai_image as OI
    from .. import pricing as PR
    DEFAULT_URL = "https://api.openai.com/v1"                    # base_url が空の口座は openai ライブラリの既定
    accs = [{"id": a["id"], "name": a["name"], "endpoint": a.get("base_url") or DEFAULT_URL, "endpoint_default": not a.get("base_url"), "key_hint": a.get("key_hint")}
            for a in L.list_accounts() if a["provider"] == "openai" and a.get("enabled")]
    eng = C.get("image.engine")
    eng = "openai" if eng == "openai" else "auto"                # 昔の値（今は無い送り先）は「自動」として扱う
    ok = OI.image_ok()
    return {"engine": eng, "account": C.get("image.openai_account"), "model": OI.model(), "usd": PR.image_usd("openai:" + OI.model()),
            "accounts": accs, "models": list(OI.MODELS), "legacy": [], "ready": ok,
            "providers": [{"id": "openai", "label": "OpenAI Images", "ready": bool(accs), "models": [{"id": m, "name": m} for m in OI.MODELS],
                           "model": OI.model(), "free": False}],
            "using": ("OpenAI " + OI.model()) if ok else ""}


def _image_set(d, by):
    from .. import config as C
    from .. import openai_image as OI
    eng = d.get("engine")
    if eng not in ("auto", "openai"):
        raise ValueError("画像を作る先は auto か openai です")
    if eng == "openai":
        if d.get("model") not in OI.MODELS:
            raise ValueError("その画像モデルは選べません")
        if not any(a["id"] == d.get("account") for a in _image_state()["accounts"]):
            raise ValueError("OpenAI のアカウントを選んでください（管理画面の「AI」で先に登録します）")
        C.put("image.openai_account", d["account"], by=by)
        C.put("image.openai_model", d["model"], by=by)
    C.put("image.engine", eng, by=by)


@route("GET", r"/api/admin/infra", admin=True)
def get_infra(h, q):
    if _admin_only(h):
        return
    return h._json(_state())


@route("POST", r"/api/admin/infra", admin=True)
def post_infra(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    op, by = d.get("op"), (h.user or {}).get("id")
    if op == "value_set":
        if d.get("key") not in INF.VALUES:
            return h._error("その項目はありません", 404)
        INF.put(d["key"], d.get("value") if d.get("value") is not None else "", by=by)
    elif op == "value_reset":
        if d.get("key") not in INF.VALUES:
            return h._error("その項目はありません", 404)
        INF.put(d["key"], None)
    elif op == "video_models_set":
        INF.set_video_models(d.get("keys"), by=by)
    elif op == "video_default":
        k = d.get("key")
        INF.set_video_models([k] + [x for x in M.ENABLED_VIDEO_MODELS if x != k], by=by)
    elif op in ("provider_add", "provider_remove"):
        pid = d.get("id")
        if pid == "openai_image":                                # 画像は AI のアカウントを使うので、外すときは「自動」に戻すだけ
            if op == "provider_remove":
                from .. import config as C
                C.put("image.engine", "auto", by=by)
        elif pid not in INF.all_providers():
            return h._error("その供給元はありません", 404)
        elif op == "provider_add":
            INF.provider_add(pid, by=by)
        else:
            INF.provider_remove(pid, by=by)
    elif op in ("provider_save", "provider_clear", "provider_test"):
        pid = d.get("id")
        if pid not in INF.all_providers():
            return h._error("その生成サービスはありません", 404)
        if op == "provider_save":
            INF.provider_save(pid, d, by=by)
        elif op == "provider_clear":
            INF.provider_clear(pid, by=by)
        INF.apply_runtime()
        if op == "provider_test" or d.get("test"):
            return h._json(dict(ok=True, test=dict(INF.provider_test(pid), id=pid), **_state()))
    elif op == "image_set":
        _image_set(d, by)
    else:
        return h._error("不明な操作です")
    INF.apply_runtime()
    return h._json(dict(ok=True, **_state()))
