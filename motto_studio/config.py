"""設定表。コードに固定で書いていた値（AI のモデル・考える量など）を 1 か所に集め、管理者が画面から変えられるようにする。

値の決まり方（上が優先）：
  1. DB の settings（scope="global"）に管理者が保存した値
  2. 環境変数（DEFS の env。MOTTO_*_MODEL などをそのまま使える）
  3. DEFS の default

キーを足すときは DEFS に 1 行足すだけ。画面の説明は ja・zh・en の 3 つを書く。
"""
import json
import os

from . import db as DB
from . import project as P

EFFORTS = ["low", "medium", "high", "xhigh", "max"]

# key: {default, env, type, choices?, group, label{ja,zh,en}}
DEFS = {
    "ai.assist.model":  {"default": "claude-sonnet-5-5", "env": "MOTTO_ASSIST_MODEL", "type": "str", "group": "ai",
                         "label": {"ja": "AI アシスト（会話）のモデル", "en": "AI assistant (chat) model"}},
    "ai.assist.effort": {"default": "medium", "env": None, "type": "str", "choices": EFFORTS, "group": "ai",
                         "label": {"ja": "AI アシスト（会話）の考える量", "en": "AI assistant (chat) effort"}},
    "ai.script.model":  {"default": "claude-opus-5-5", "env": "MOTTO_SCRIPT_MODEL", "type": "str", "group": "ai",
                         "label": {"ja": "脚本段階（大筋・小説）と制作の準備のモデル", "en": "Script stage (outline, novel) and prep model"}},
    "ai.script.effort": {"default": "medium", "env": "MOTTO_SCRIPT_EFFORT", "type": "str", "choices": EFFORTS, "group": "ai",
                         "label": {"ja": "脚本段階の考える量", "en": "Script stage effort"}},
    "ai.prep.effort":   {"default": "medium", "env": "MOTTO_PREP_EFFORT", "type": "str", "choices": EFFORTS, "group": "ai",
                         "label": {"ja": "制作の準備（小説から場面を組む）の考える量", "en": "Production prep (novel to scenes) effort"}},
    "ai.prompt.model":  {"default": "claude-opus-5-5", "env": "MOTTO_PROMPT_MODEL", "type": "str", "group": "ai",
                         "label": {"ja": "生成プロンプトを書く（仕上げ）モデル", "en": "Generation-prompt writing (finish) model"}},
    "ai.review.model":  {"default": "claude-sonnet-5-5", "env": "MOTTO_CHECK_MODEL", "type": "str", "group": "ai",
                         "label": {"ja": "版の確認・直しの依頼のモデル", "en": "Version check / fix request model"}},
    "ai.judge.model":   {"default": "", "env": "MOTTO_REVIEW_MODEL", "type": "str", "group": "ai",
                         "label": {"ja": "脚本の審査のモデル（空＝アシストと同じ）", "en": "Script review model (empty = same as assistant)"}},
    # --- ユーザーと上限 ---
    "auth.signup":      {"default": "invite", "env": None, "type": "str", "choices": ["off", "invite", "open"], "group": "users",
                         "label": {"ja": "新規登録（off＝管理者だけが追加／invite＝招待コードが要る／open＝誰でも）", "en": "Sign-up (off = admins add users / invite = invite code required / open = anyone)"}},
    "workspace.join_default_team": {"default": False, "env": None, "type": "bool", "group": "users",
                         "label": {"ja": "新しいユーザーを「全員」組織に自動で入れる", "en": "Add new users to the \"all\" organization automatically"}},
    "quota.default_usd_month": {"default": -1.0, "env": None, "type": "float", "group": "users",
                         "label": {"ja": "1 人の月の金額の上限（USD。-1＝なし）", "en": "Monthly spend limit per user (USD, -1 = none)"}},
    "quota.default_gen_month": {"default": -1, "env": None, "type": "int", "group": "users",
                         "label": {"ja": "1 人の月の生成回数の上限（-1＝なし）", "en": "Monthly generation limit per user (-1 = none)"}},
    # --- 画像の生成：OpenAI 互換の Images API（既定の送り先は APIRouter） ---
    "image.engine": {"default": "openai", "env": None, "type": "str", "choices": ["auto", "openai"], "group": "image",
                     "label": {"ja": "画像を作る供給元（OpenAI 互換の Images API）", "en": "Image provider (OpenAI-compatible Images API)"}},
    "image.openai_account": {"default": "", "env": None, "type": "str", "group": "image",
                             "label": {"ja": "画像に使う OpenAI 互換のアカウント（空＝使える先頭）", "en": "OpenAI-compatible account for images (blank = first enabled)"}},
    "image.openai_model": {"default": "gpt-image-2", "env": "MOTTO_IMAGE_MODEL", "type": "str", "group": "image",
                           "label": {"ja": "画像モデル（送り先が受け付ける名前）", "en": "Image model (any name the endpoint accepts)"}},
    "image.openai_usd": {"default": 0.0, "env": None, "type": "float", "group": "image",
                         "label": {"ja": "OpenAI の画像 1 枚の目安の金額（USD。費用の集計に載せる額）", "en": "Estimated cost per image (USD, for cost tracking)"}},
    "image.openai_parallel": {"default": 4, "env": None, "type": "int", "group": "image",
                              "label": {"ja": "OpenAI に同時に頼む画像の数（全作品の合計）", "en": "Concurrent OpenAI image requests (all projects)"}},
    "image.retry_fix": {"default": 3, "env": None, "type": "int", "group": "image",
                        "label": {"ja": "素材の画像が断られたとき、原因を考えて文を直して作り直す回数（0＝しない）", "en": "Retries with a revised prompt when an asset image is refused (0 = off)"}},
    # --- 動画の生成：OpenAI Videos API の形（既定の送り先は APIRouter） ---
    "video.openai_account": {"default": "", "env": None, "type": "str", "group": "video",
                             "label": {"ja": "動画に使う OpenAI 互換のアカウント（空＝使える先頭。MOTTO_VIDEO_BASE_URL があればそちら）", "en": "OpenAI-compatible account for video (blank = first enabled; MOTTO_VIDEO_BASE_URL wins)"}},
    "video.parallel": {"default": 4, "env": "MOTTO_VIDEO_PARALLEL", "type": "int", "group": "video",
                       "label": {"ja": "同時に送り先へ出しておく動画の本数（全作品の合計）", "en": "Concurrent video jobs (all projects)"}},
    "video.extra_refs": {"default": False, "env": None, "type": "bool", "group": "video",
                         "label": {"ja": "参照画像を 2 枚目以降も送る（複数枚を受け取れる送り先だけ）", "en": "Send all reference images (only for endpoints that accept several)"}},
    # --- 候補（制作リストの画面で管理者が決める。設定の画面には出さない）---
    "library.daily_candidates": {"default": 0, "env": None, "type": "int", "group": "library",
                                 "label": {"ja": "候補：1 日に推す小説の数（0＝自動の収集をしない）", "en": "Candidates per day (0 = off)"}},
    "library.daily_on": {"default": True, "env": None, "type": "bool", "group": "library",
                         "label": {"ja": "候補：毎日の自動の収集をする（止めても 1 日の数は残す）", "en": "Auto-collect candidates daily (count is kept when off)"}},
    "library.collect_owner": {"default": "", "env": None, "type": "str", "group": "library",
                              "label": {"ja": "候補：収集した小説の持ち主", "en": "Owner of collected novels"}},
    "library.collect_opts": {"default": "{}", "env": None, "type": "str", "group": "library",
                             "label": {"ja": "候補：収集の条件（JSON）", "en": "Collection options (JSON)"}},
    # --- 費用 ---
    "cost.jpy_per_usd": {"default": 150.0, "env": None, "type": "float", "group": "cost",
                         "label": {"ja": "為替：1 USD ＝ 何円", "en": "FX: JPY per 1 USD"}},
    "cost.cny_per_usd": {"default": 7.2, "env": None, "type": "float", "group": "cost",
                         "label": {"ja": "為替：1 USD ＝ 何人民元", "en": "FX: CNY per 1 USD"}},
}

SCOPE_GLOBAL = "global"


def _coerce(key, v):
    d = DEFS[key]
    t = d.get("type", "str")
    if t == "int":
        v = int(v)
    elif t == "float":
        v = float(v)
    elif t == "bool":
        v = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
    else:
        v = "" if v is None else str(v).strip()
    if d.get("choices") and v not in d["choices"]:
        raise ValueError(f"{key}: {v!r} は選べません（{', '.join(map(str, d['choices']))}）")
    return v


def _stored(key):
    try:
        r = DB.q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE_GLOBAL, key))
    except Exception:                                                   # DB が使えないとき（読み取り専用の場所など）は既定に落とす
        return None
    return json.loads(r["value"]) if r else None


def source(key):
    """値の出どころ："db" | "env" | "default\""""
    if key not in DEFS:
        raise KeyError(key)
    if _stored(key) is not None:
        return "db"
    env = DEFS[key].get("env")
    if env and os.environ.get(env):
        return "env"
    return "default"


def get(key):
    if key not in DEFS:
        raise KeyError(f"設定 '{key}' はありません")
    v = _stored(key)
    if v is not None:
        return v
    env = DEFS[key].get("env")
    if env and os.environ.get(env):
        try:
            return _coerce(key, os.environ[env])
        except ValueError:
            pass
    return DEFS[key]["default"]


def put(key, value, by=None):
    """管理者が値を保存する。value=None は保存した値を消して既定（環境変数・default）に戻す"""
    if key not in DEFS:
        raise KeyError(f"設定 '{key}' はありません")
    if value is None:
        DB.ex("DELETE FROM settings WHERE scope=? AND key=?", (SCOPE_GLOBAL, key))
        return get(key)
    v = _coerce(key, value)
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) "
          "ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
          (SCOPE_GLOBAL, key, json.dumps(v, ensure_ascii=False), P.now_iso(), by))
    return v


def listing(group=None):
    """管理画面用：各キーの今の値・出どころ・既定・説明"""
    rows = {r["key"]: r for r in DB.q("SELECT key, updated_at, updated_by FROM settings WHERE scope=?", (SCOPE_GLOBAL,))}
    out = []
    for k, d in DEFS.items():
        if group and d.get("group") != group:
            continue
        r = rows.get(k)
        out.append({"key": k, "value": get(k), "source": source(k), "default": d["default"], "env": d.get("env"),
                    "type": d.get("type", "str"), "choices": d.get("choices"), "group": d.get("group"), "label": d["label"],
                    "updated_at": r["updated_at"] if r else None, "updated_by": r["updated_by"] if r else None})
    return out
