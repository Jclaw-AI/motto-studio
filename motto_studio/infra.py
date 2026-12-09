"""生成の送り先の登録簿。管理画面から変えられる値（住所・キー）と、選べる動画モデル。

  - 値（VALUES）：動画の送り先（MOTTO_VIDEO_BASE_URL・MOTTO_VIDEO_API_KEY）、測るサービスの住所とキー
  - 供給元（PROVIDERS）：組み込みの動画（OpenAI Videos API の形。既定は APIRouter）と測るサービス。
    環境変数 MOTTO_BACKENDS で足したバックエンド（motto_studio/backends.py）も「plugin:<頭>」として並ぶ
  - 動画モデル：画面で選べるモデル（models.ENABLED_VIDEO_MODELS）

値の決まり方（上が優先）：DB（settings scope="infra"。秘密は secrets_box で暗号化）→ 環境変数 → .env。
テキスト・画像のキーは管理画面の「AI」のアカウント（motto_studio/llm）に持つ。動画も、住所を入れなければ同じアカウントを使う。
"""
import json
import os
import re

from . import project as P

SCOPE = "infra"
ENV_FILE = P.ROOT / ".env"

VALUES = {
    "MOTTO_VIDEO_BASE_URL": {"group": "video", "label": {"ja": "動画の送り先の住所（空＝AI のアカウントの住所。既定は APIRouter）"}},
    "MOTTO_VIDEO_API_KEY":  {"group": "video", "secret": True, "label": {"ja": "動画の送り先のキー（空＝AI のアカウントのキー）"}},
    "MEASURE_URL":          {"group": "measure", "label": {"ja": "測るサービスの住所"}},
    "MEASURE_KEY":          {"group": "measure", "secret": True, "label": {"ja": "測るサービスのキー"}},
    "MOTTO_MUSIC_URL":      {"group": "music", "label": {"ja": "BGM を作るサービスの住所（/v1/music/generations の形。空＝作らない）"}},
    "MOTTO_MUSIC_KEY":      {"group": "music", "secret": True, "label": {"ja": "BGM を作るサービスのキー"}},
    "MOTTO_TTS_MODEL":      {"group": "voice", "label": {"ja": "人物の声の見本を作るモデル（/audio/speech。空＝作らない）"}},
    "MOTTO_PUBLIC_URL":     {"group": "public", "label": {"ja": "このサーバーの公開の住所（参照画像を期限つき URL で渡すとき）"}},
    "MOTTO_PROGRESS_WEBHOOK": {"group": "webhook", "label": {"ja": "進み具合を送る Webhook の住所（空＝送らない）"}},
    "MOTTO_PROGRESS_WEBHOOK_SECRET": {"group": "webhook", "secret": True, "label": {"ja": "Webhook の署名の鍵"}},
}
SWITCHES = {}
GROUPS = {
    "video": {"ja": "動画の送り先"},
    "measure": {"ja": "測るサービス"},
    "music": {"ja": "BGM を作るサービス"},
    "voice": {"ja": "声の見本"},
    "public": {"ja": "公開の住所"},
    "webhook": {"ja": "進み具合の Webhook"},
}


def _db():
    from . import db as DB
    return DB


def _stored(key):
    try:
        r = _db().q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE, key))
    except Exception:                                                   # DB が使えないとき（読み取り専用の場所など）は環境変数に落とす
        return None
    return json.loads(r["value"]) if r else None


def _from_env_file(name):
    if not ENV_FILE.exists():
        return ""
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(rf"\s*{re.escape(name)}\s*[=:]\s*(.*)", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return ""


def env_value(name):
    """環境変数 → .env（DB を見ない）"""
    return os.environ.get(name, "").strip() or _from_env_file(name)


def get(name):
    """値（DB → 環境変数 → .env）。秘密は復号して返す（画面には出さない）"""
    d = _stored(name)
    if d is not None:
        v = d.get("v")
        if d.get("sealed"):
            from . import secrets_box as SB
            try:
                return SB.open_(v) or ""
            except ValueError:
                return ""
        return v if v is not None else ""
    return env_value(name)


def source(name):
    if _stored(name) is not None:
        return "db"
    if os.environ.get(name, "").strip():
        return "env"
    if _from_env_file(name):
        return "env_file"
    return "none"


# --- 生成サービス（provider）------------------------------------------------

PROVIDERS = {
    "video": {"kind": "cloud", "url": "MOTTO_VIDEO_BASE_URL", "key": "MOTTO_VIDEO_API_KEY", "module": "openai_video", "prefix": "openai:", "options": (),
              "optional": True, "console": "https://apirouter.jp/register?utm_source=github&utm_medium=app&utm_campaign=motto-studio",
              "label": {"ja": "動画（OpenAI Videos API の形）"},
              "note": {"ja": "既定は APIRouter。自前の推論サーバーの住所も入れられる"}},
    "measure": {"kind": "measure", "url": "MEASURE_URL", "key": "MEASURE_KEY", "module": "measure", "options": (),
                "label": {"ja": "測るサービス"},
                "note": {"ja": "口の合い方・声・セリフの長さを測って点に入れる（任意）"}},
}
URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~%/-]*)?$")
IMAGE_PROVIDERS = {}
OTHER_PROVIDERS = ()


def _plugins():
    """MOTTO_BACKENDS で足したバックエンド（組み込み以外）"""
    from . import backends as BK
    return [m for m in BK.modules() if m.__name__ not in BK.BUILTIN]


def _models_for(prefix):
    from . import models as M
    return [k for k, m in M.VIDEO_MODELS.items() if m.endpoint.startswith(prefix)]


def all_providers():
    out = dict(PROVIDERS)
    for m in _plugins():
        out["plugin:" + m.PREFIX] = {"kind": "plugin", "module": m.__name__, "prefix": m.PREFIX, "options": (),
                                     "label": {"ja": getattr(m, "LABEL_JA", m.__name__)}, "note": {"ja": "MOTTO_BACKENDS で足したバックエンド"}}
    return out


def providers_added():
    return list(all_providers())


def provider_add(pid, by=None):
    if pid not in all_providers():
        raise KeyError("その供給元はありません")


def provider_remove(pid, by=None):
    """管理画面で保存した住所・キーを消す"""
    if pid not in all_providers():
        raise KeyError("その供給元はありません")
    if pid in PROVIDERS:
        provider_clear(pid, by=by)


def _mock():
    from . import generation as F
    return F.MODE != "real"


def available_video_models():
    """いま実際に使える動画モデル（管理画面で「選べる」にしていて、その送り先がつながっている）。並びは選べる順（先頭が既定）。
    疑似（mock）のときは選べるもの全部（送らないので接続は要らない）"""
    keys = list(enabled_video_models())
    if _mock():
        return keys
    from . import backends as BK
    out = []
    for k in keys:
        b = BK.for_endpoint(_endpoint(k))
        try:
            if b is not None and (not hasattr(b, "configured") or b.configured()):
                out.append(k)
        except Exception:
            continue
    return out


def _endpoint(key):
    from . import models as M
    m = M.VIDEO_MODELS.get(key)
    return m.endpoint if m else ""


def provider_of(model_key):
    ep = _endpoint(model_key)
    return next((pid for pid, p in all_providers().items() if p.get("prefix") and ep.startswith(p["prefix"])), None)


def provider_state(pid):
    """1 つの生成サービスの今の設定（画面用。キーは末尾 4 文字だけ）"""
    from . import secrets_box as SB
    p = all_providers()[pid]
    models = _models_for(p["prefix"]) if p.get("prefix") else []
    if p["kind"] == "plugin":
        import importlib
        mod = importlib.import_module(p["module"])
        ok = not hasattr(mod, "configured") or bool(mod.configured())
        return {"id": pid, "kind": "plugin", "label": p["label"], "note": p.get("note"), "console": None, "models": models, "image_models": [],
                "endpoint": {"value": "", "fixed": True, "is_default": False, "source": "plugin"}, "api_key": {"set": ok, "hint": "", "source": "plugin"},
                "switch": None, "options": [], "multi": False, "instances": [], "missing": [] if ok else ["config"], "state": "ready" if ok else "incomplete"}
    url, key = get(p["url"]), get(p["key"])
    default = ""
    if pid == "video":
        from . import openai_video as OV
        base, akey = OV.target()
        default = "" if url else base
        ready = bool(key or akey or url)
        missing = [] if ready else ["key"]
    else:
        missing = ([] if url else ["url"]) + ([] if key else ["key"])
    return {"id": pid, "kind": p["kind"], "label": p["label"], "note": p.get("note"), "console": p.get("console"), "models": models, "image_models": [],
            "endpoint": {"value": url or default, "fixed": False, "is_default": bool(default), "source": source(p["url"])},
            "api_key": {"set": bool(key), "hint": SB.hint(key) if key else "", "source": source(p["key"])},
            "switch": None, "options": [], "multi": False, "instances": [],
            "missing": missing, "state": "incomplete" if missing else "ready"}


def provider_save(pid, d, by=None):
    """生成サービスの設定を保存：{url?, key?}。key を省く（または空）と変えない。url を空にすると管理画面の値を消す"""
    if pid not in PROVIDERS:
        raise KeyError("その生成サービスはありません")
    p = PROVIDERS[pid]
    if d.get("url") is not None:
        url = str(d["url"]).strip().rstrip("/")
        if url and not URL_RE.match(url):
            raise ValueError("住所は http:// か https:// で始まる URL です（空白・クエリは入れません。例 https://example.com/v1）")
        put(p["url"], url or None, by=by)
    if d.get("key"):
        key = str(d["key"]).strip()
        if re.search(r"\s", key) or len(key) < 8:
            raise ValueError("API キーの形が正しくありません（8 文字以上・空白なし）")
        put(p["key"], key, by=by)


def provider_clear(pid, by=None):
    """管理画面で保存した住所・キーを消す（環境変数・.env の値に戻る）"""
    if pid not in PROVIDERS:
        raise KeyError("その生成サービスはありません")
    p = PROVIDERS[pid]
    for k in (p.get("url"), p.get("key")):
        if k:
            put(k, None)


def provider_test(pid):
    """届くか確かめる：{"ok": True|False|None, "error", "detail"}"""
    if pid not in all_providers():
        raise KeyError("その生成サービスはありません")
    st = provider_state(pid)
    if st["missing"]:
        return {"ok": False, "error": "住所か API キーがまだ入っていません"}
    if pid == "measure":
        from . import measure as MS
        r = MS._fetch_status()
        return {"ok": bool(r.get("reachable")), "error": r.get("error") or ("" if r.get("reachable") else "返事がありません"), "detail": r.get("url", "")}
    if pid == "video":
        from . import openai_video as OV
        return OV.test()
    return {"ok": None, "detail": "設定はあります（使えるかは最初の生成で分かります）"}


def is_secret(name):
    return bool(VALUES.get(name, {}).get("secret"))


def put(name, value, by=None):
    """管理者が値を保存する。value=None は DB の値を消す（環境変数・.env に戻る）。value="" は「空」として保存（.env の値を打ち消す）"""
    if name not in VALUES:
        raise KeyError(f"基盤の項目 '{name}' はありません")
    DB = _db()
    if value is None:
        DB.ex("DELETE FROM settings WHERE scope=? AND key=?", (SCOPE, name))
        return
    value = str(value).strip()
    if name.endswith("_URL") and value and not re.match(r"^https?://", value):
        raise ValueError("住所は http:// か https:// で始めてください")
    if is_secret(name) and value:
        from . import secrets_box as SB
        payload = {"v": SB.seal(value), "sealed": True}
    else:
        payload = {"v": value}
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
          (SCOPE, name, json.dumps(payload), P.now_iso(), by))


def switch(name):
    return get(name) == "1"


def set_switch(name, on, by=None):
    raise KeyError(f"スイッチ '{name}' はありません")


# --- 動画モデル -------------------------------------------------------------

DEFAULT_VIDEO_MODELS = ("seedance20fast", "kling30", "wan27")


def enabled_video_models():
    from . import models as M
    d = _stored("video_models")
    if d and isinstance(d.get("v"), list) and d["v"]:
        keys = [k for k in d["v"] if k in M.VIDEO_MODELS]
        if keys:
            return tuple(keys)
    return tuple(k for k in DEFAULT_VIDEO_MODELS if k in M.VIDEO_MODELS) + tuple(k for k in M.VIDEO_MODELS if k not in DEFAULT_VIDEO_MODELS)


def set_video_models(keys, by=None):
    from . import models as M
    keys = [k for k in (keys or []) if k]
    bad = [k for k in keys if k not in M.VIDEO_MODELS]
    if bad:
        raise ValueError("知らないモデルです: " + ", ".join(bad))
    if not keys:
        raise ValueError("少なくとも 1 つは選べるようにしてください（先頭が新しい作品の既定）")
    _db().ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
             (SCOPE, "video_models", json.dumps({"v": keys}), P.now_iso(), by))


# --- サーバーの中の値の入れ替え -------------------------------------------------

def apply_runtime():
    """管理画面で変えたあと、読み込み済みのモジュールの値を入れ替える"""
    import sys
    if "motto_studio.models" in sys.modules:
        sys.modules["motto_studio.models"].ENABLED_VIDEO_MODELS = enabled_video_models()


def listing():
    """管理画面用（秘密は末尾 4 文字だけ）"""
    from . import secrets_box as SB
    vals = []
    for k, d in VALUES.items():
        v, src = get(k), source(k)
        row = {"key": k, "group": d["group"], "label": d["label"], "secret": bool(d.get("secret")), "source": src, "set": bool(v)}
        row["value"] = (SB.hint(v) if v else "") if d.get("secret") else v
        vals.append(row)
    return {"groups": GROUPS, "values": vals, "switches": []}
