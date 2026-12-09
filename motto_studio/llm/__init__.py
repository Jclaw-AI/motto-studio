"""AI の呼び出し層。

AI を呼ぶところ（アシストの会話・脚本・仕上げ・確認、審査の各種）を「タスク」に分け、
タスクごとに 送り先（provider）・アカウント・モデル・考える量・出力の上限 を管理者が決められるようにする。

送り先（どちらも API。base_url を替えれば互換の別の送り先にも向けられる。空なら APIRouter）：
  openai      … OpenAI 互換の Chat Completions（公式 SDK openai）
  anthropic   … Anthropic 互換の Messages（公式 SDK anthropic）

アカウントは管理画面の「AI」で登録する。環境変数 OPENAI_API_KEY（OPENAI_BASE_URL）・ANTHROPIC_API_KEY（ANTHROPIC_BASE_URL）
があれば、それも「環境変数」のアカウントとして使える（登録は要らない）。

ルートの決まり方：settings（scope="ai_route"）の そのタスク → 同じ族（"judge.compare" なら "judge"）→ 既定。
既定は openai ＋ 設定表 ai.*.model の値（環境変数 MOTTO_ASSIST_MODEL・MOTTO_REVIEW_MODEL などでも替えられる。config.py）。
環境変数 MOTTO_AI_PROVIDER=anthropic で既定の送り先を Anthropic 互換にできる。

呼び出しは complete()（道具なしの 1 回）と agent.run_turn()（道具を使う会話。アシスト用）。どちらも使用量（usage 表）に task="ai.<タスク>" で記録する。
"""
import json
import os
import secrets

from .. import config as C
from .. import db as DB
from .. import project as P
from .. import secrets_box as SB

PROVIDERS = {
    "openai": {"label": {"ja": "OpenAI 互換 API", "en": "OpenAI-compatible API"}, "needs_key": True},
    "anthropic": {"label": {"ja": "Anthropic 互換 API", "en": "Anthropic-compatible API"}, "needs_key": True},
}
SUBSCRIPTION = set()                                                    # 定額の送り先は無い（どれも API の従量）
# base_url が空のときの送り先。OpenAI の SDK は /v1 まで、Anthropic の SDK は /v1/messages を自分で足す
DEFAULT_BASE = {"openai": "https://apirouter.jp/v1", "anthropic": "https://apirouter.jp"}
ENV_KEYS = {"openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL"), "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL")}
ENV_PREFIX = "env:"
EFFORTS = ["", "low", "medium", "high", "xhigh", "max"]

# タスク。agent=True は道具（ファイルの読み書き・Motto Studio のコマンド）を使う会話。default_cfg は既定のモデルを読む設定表のキー
TASKS = {
    "assist.chat":   {"agent": True, "default_cfg": ("ai.assist.model", "ai.assist.effort"),
                      "label": {"ja": "アシスト：会話（人の依頼・企画）", "en": "Assistant: chat (requests, planning)"}},
    "assist.script": {"agent": True, "default_cfg": ("ai.script.model", "ai.script.effort"),
                      "label": {"ja": "脚本づくり：大筋・小説・原作の読み解き", "en": "Script writing: outline, novel, reading the source"}},
    "assist.prep":   {"agent": True, "default_cfg": ("ai.script.model", "ai.prep.effort"),
                      "label": {"ja": "脚本づくり：場面を組む・ビートに分ける", "en": "Script writing: scenes and beats"}},
    "assist.prompt": {"agent": True, "default_cfg": ("ai.prompt.model", "ai.assist.effort"),
                      "label": {"ja": "脚本づくり：生成プロンプトを書く", "en": "Script writing: generation prompts"}},
    "assist.review": {"agent": True, "default_cfg": ("ai.review.model", "ai.assist.effort"),
                      "label": {"ja": "アシスト：版の確認・直し", "en": "Assistant: version check / fixes"}},
    "image.fix":     {"agent": False, "default_cfg": ("ai.prompt.model", "ai.assist.effort"),   # 素材の画像が断られたとき、原因を考えて文を直す（images.rethink）
                      "label": {"ja": "素材の画像：断られた文の直し", "en": "Asset images: revise a refused prompt"}},
    "judge":         {"agent": False, "default_cfg": ("ai.judge.model", None),
                      "label": {"ja": "脚本の審査（下の項目の既定）", "en": "Script review (default for the items below)"}},
}
for _k, _ja, _en in [
        ("compare", "2 案を比べる", "Compare two drafts"), ("critique", "批評", "Critique"),
        ("predict", "先の予想", "Predict what happens"), ("outline", "大筋の確かめ", "Outline check"),
        ("understand", "伝わるかのテスト", "Comprehension test"), ("roles", "人物の役割", "Character roles"),
        ("ideas", "大筋の案出し", "Outline ideas"), ("novelty", "ありがちでないか", "Novelty"),
        ("digest", "作品の要約", "Story digest"), ("similar", "似た話を探す", "Find similar stories"),
        ("novel_check", "小説の組み直しの確認", "Novel restructure check"), ("hole", "筋の穴", "Plot holes"),
        ("triage", "原作選び：ドラマ向きかの簡易審査・あらすじ", "Screening: adaptation triage & synopsis")]:
    TASKS[f"judge.{_k}"] = {"agent": False, "family": "judge", "default_cfg": ("ai.judge.model", None),
                            "label": {"ja": _ja if _k == "triage" else f"審査：{_ja}", "en": _en if _k == "triage" else f"Review: {_en}"}}

# 1M トークンあたりの USD（入力, 出力）。Claude は 2026-11 の公式の表。ほかは管理画面で足す（settings scope="ai_price"）
PRICES = {
    "claude-fable-5-2": (8.0, 40.0), "claude-fable-5-1": (10.0, 50.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-sonnet-5": (2.0, 10.0), "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50), "claude-haiku-4-5": (1.0, 5.0),
    # OpenAI の公式の単価表（Standard・272K まで。developers.openai.com/api/docs/pricing）
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.1-sol": (2.0, 10.0), "gpt-6.1-terra": (1.0, 5.0), "gpt-6-sol": (2.0, 10.0), "gpt-6-astra": (10.0, 50.0), "gpt-6-luna": (0.10, 0.50),
    "gpt-5.6-sol": (4.0, 20.0), "gpt-5.6-terra": (2.0, 12.0), "gpt-5.6-luna": (0.20, 1.20), "gpt-5.5": (5.0, 30.0),
    "gpt-5.4": (2.5, 15.0), "gpt-5.4-mini": (0.75, 4.50), "gpt-5.2": (1.75, 14.0),
}
SCOPE_ROUTE, SCOPE_PRICE = "ai_route", "ai_price"


class AIError(RuntimeError):
    pass


# --- アカウント ---------------------------------------------------------

def _acc_row(r, reveal=False):
    if r is None:
        return None
    d = {k: r[k] for k in ("id", "provider", "name", "base_url", "note", "created_at", "created_by")}
    d["enabled"] = bool(r["enabled"])
    d["has_key"] = bool(r["secret"])
    if r["secret"]:
        try:
            plain = SB.open_(r["secret"])
            d["key_hint"] = SB.hint(plain)
            if reveal:
                d["key"] = plain
        except ValueError:
            d["key_hint"] = "（読めません）"
    return d


def _env_account(provider, reveal=False):
    """環境変数か .env のキーを、登録しなくても使えるアカウントとして見せる（.env に書くだけで動かせるように）"""
    kname, bname = ENV_KEYS[provider]
    from .. import infra as INF
    key = INF.env_value(kname)
    if not key:
        return None
    d = {"id": ENV_PREFIX + provider, "provider": provider, "name": f"環境変数（{kname}）",
         "base_url": INF.env_value(bname) or None, "note": "", "created_at": "", "created_by": None,
         "enabled": True, "has_key": True, "key_hint": SB.hint(key), "env": True}
    if reveal:
        d["key"] = key
    return d


def list_accounts():
    rows = [_acc_row(r) for r in DB.q("SELECT * FROM ai_accounts ORDER BY provider, created_at")]
    return rows + [a for a in (_env_account(p) for p in PROVIDERS) if a]


def get_account(aid, reveal=False):
    if str(aid or "").startswith(ENV_PREFIX):
        prov = aid[len(ENV_PREFIX):]
        return _env_account(prov, reveal) if prov in PROVIDERS else None
    return _acc_row(DB.q1("SELECT * FROM ai_accounts WHERE id=?", (aid,)), reveal)


def base_url_of(acc):
    """そのアカウントの送り先（空なら APIRouter）"""
    return (acc.get("base_url") or DEFAULT_BASE.get(acc.get("provider"), "")).rstrip("/") or None


def account_for(provider, task=None, account=None):
    """鍵の要る送り先（anthropic・openai）で、このサーバーが使うアカウントの id（無ければ None）。
    フレームワークの段は送り先の名前だけを書き、どの鍵を使うかはサーバーが決める（アカウントの id はサーバーごとに違うので、段に書いた id はほかのサーバーに無い）。
    順番：① 渡された id がこのサーバーにあって同じ送り先ならそれ ② その割り当て（task）に管理画面の ② で選んであるアカウントが同じ送り先ならそれ ③ その送り先の、キーの入った有効なアカウントのうち一番古い物"""
    if account:
        a = get_account(account)
        if a and a["provider"] == provider:
            return account
    ok = [a for a in list_accounts() if a["provider"] == provider and a["enabled"] and a["has_key"]]
    if task and task in TASKS:
        r = route(task)
        if r.get("provider") == provider and any(a["id"] == r.get("account") for a in ok):
            return r["account"]
    return ok[0]["id"] if ok else None


def save_account(provider, name, key=None, base_url=None, note="", enabled=True, aid=None, by=None):
    """アカウントを作る（aid=None）／変える。key=None は変えない、key="" は消す"""
    if provider not in PROVIDERS:
        raise ValueError("送り先は openai か anthropic です")
    if str(aid or "").startswith(ENV_PREFIX):
        raise ValueError("環境変数のアカウントは画面からは変えられません（環境変数を変えてください）")
    name = (name or "").strip()[:60] or provider
    base_url = (base_url or "").strip() or None
    if base_url and not base_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise ValueError("base_url は https:// で始めてください（試験用の localhost だけは http 可）")
    if aid is None:
        if not key:
            raise ValueError("API キーを入れてください")
        aid = f"{provider}_{secrets.token_hex(3)}"
        DB.ex("INSERT INTO ai_accounts(id,provider,name,secret,base_url,enabled,note,created_at,created_by) VALUES(?,?,?,?,?,?,?,?,?)",
              (aid, provider, name, SB.seal(key.strip()), base_url, 1 if enabled else 0, (note or "")[:200], P.now_iso(), by))
    else:
        r = DB.q1("SELECT * FROM ai_accounts WHERE id=?", (aid,))
        if r is None:
            raise KeyError(f"アカウント '{aid}' がありません")
        sec = r["secret"] if key is None else SB.seal(key.strip())
        DB.ex("UPDATE ai_accounts SET name=?, secret=?, base_url=?, enabled=?, note=? WHERE id=?",
              (name, sec, base_url, 1 if enabled else 0, (note or "")[:200], aid))
    return get_account(aid)


def delete_account(aid):
    if str(aid or "").startswith(ENV_PREFIX):
        raise ValueError("環境変数のアカウントは画面からは消せません（環境変数を外してください）")
    used = [t for t, r in all_routes().items() if r.get("account") == aid]
    if used:
        raise ValueError("このアカウントを使っているタスクがあります: " + "、".join(used))
    if DB.ex("DELETE FROM ai_accounts WHERE id=?", (aid,)).rowcount == 0:
        raise KeyError(f"アカウント '{aid}' がありません")


# --- 値段 -----------------------------------------------------------------

def price_of(model):
    r = DB.q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE_PRICE, model or ""))
    if r:
        v = json.loads(r["value"])
        return float(v[0]), float(v[1])
    return PRICES.get(model or "", (0.0, 0.0))


def set_price(model, inp, out, by=None):
    model = (model or "").strip()
    if not model:
        raise ValueError("モデル名を入れてください")
    if inp is None and out is None:
        DB.ex("DELETE FROM settings WHERE scope=? AND key=?", (SCOPE_PRICE, model))
        return
    inp, out = float(inp or 0), float(out or 0)
    if inp < 0 or out < 0:
        raise ValueError("値段は 0 以上です")
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
          (SCOPE_PRICE, model, json.dumps([inp, out]), P.now_iso(), by))


def prices():
    out = {m: {"input": p[0], "output": p[1], "source": "default"} for m, p in PRICES.items()}
    for r in DB.q("SELECT key, value FROM settings WHERE scope=?", (SCOPE_PRICE,)):
        v = json.loads(r["value"])
        out[r["key"]] = {"input": v[0], "output": v[1], "source": "db"}
    return out


def cost_usd(model, input_tokens, output_tokens, cache_read=0, cache_write=0):
    """トークンから USD。キャッシュの読みは入力の 0.1 倍、書きは 1.25 倍で数える"""
    pi, po = price_of(model)
    return round((input_tokens * pi + cache_read * pi * 0.1 + cache_write * pi * 1.25 + output_tokens * po) / 1_000_000, 6)


# --- ルート ---------------------------------------------------------------

def family(task):
    return TASKS.get(task, {}).get("family") or task.split(".")[0]


def _stored_route(task):
    r = DB.q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE_ROUTE, task))
    return json.loads(r["value"]) if r else None


def all_routes():
    return {r["key"]: json.loads(r["value"]) for r in DB.q("SELECT key, value FROM settings WHERE scope=?", (SCOPE_ROUTE,))}


def _default(task):
    t = TASKS.get(task) or TASKS.get(family(task)) or TASKS["assist.chat"]
    mk, ek = t["default_cfg"]
    model = C.get(mk) or (C.get("ai.assist.model") if mk == "ai.judge.model" else "")
    provider = os.environ.get("MOTTO_AI_PROVIDER", "").strip() or "openai"
    if provider not in PROVIDERS:
        provider = "openai"
    return {"provider": provider, "account": account_for(provider), "model": model, "effort": (C.get(ek) if ek else "medium"), "max_tokens": None}


def route(task):
    """タスクの送り先 {provider, account, model, effort, max_tokens, source}。source：task｜family｜default"""
    r = _stored_route(task)
    src = "task"
    if r is None and family(task) != task:
        r, src = _stored_route(family(task)), "family"
    if r is None:
        return dict(_default(task), source="default", effort_set=False)
    out = dict(_default(task))
    out.update({k: v for k, v in r.items() if v not in (None, "")})
    if r.get("provider") and r["provider"] != out.get("provider") and not r.get("model"):
        out["model"] = ""                                              # 送り先を替えたのに、前の送り先のモデル名を引き継がない
    if out.get("provider") != _default(task)["provider"] and not r.get("account"):
        out["account"] = account_for(out["provider"])
    out["source"] = src
    out["effort_set"] = bool(r.get("effort"))                         # 管理者が考える量を決めたか（OpenAI はそのときだけ送る）
    return out


def set_route(task, provider=None, account=None, model=None, effort=None, max_tokens=None, by=None):
    """タスクのルートを保存。provider=None で消して既定（族 → 既定）に戻す"""
    if task not in TASKS:
        raise KeyError(f"タスク '{task}' はありません")
    if provider is None:
        DB.ex("DELETE FROM settings WHERE scope=? AND key=?", (SCOPE_ROUTE, task))
        return route(task)
    if provider not in PROVIDERS:
        raise ValueError(f"送り先 '{provider}' はありません")
    if effort not in (None, *EFFORTS):
        raise ValueError(f"考える量は {', '.join(e for e in EFFORTS if e)} のどれかです")
    if PROVIDERS[provider]["needs_key"]:
        a = get_account(account) if account else None
        if not a or a["provider"] != provider:
            raise ValueError("この送り先のアカウントを選んでください")
        if not (model or "").strip():
            raise ValueError("モデル名を入れてください")
    else:
        account = None
    mt = None
    if max_tokens not in (None, ""):
        mt = int(max_tokens)
        if not 256 <= mt <= 128000:
            raise ValueError("出力の上限は 256〜128000 です")
    v = {"provider": provider, "account": account, "model": (model or "").strip() or None, "effort": effort or None, "max_tokens": mt}
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
          (SCOPE_ROUTE, task, json.dumps(v), P.now_iso(), by))
    return route(task)


def set_all_routes(provider, account=None, model=None, by=None):
    """全部のタスクを同じ送り先・モデルにする（一括切り替え）。
    考える量・出力の上限は各タスクの今の値のまま。判定役の細かいタスク（judge.xxx）は個別の設定を消して判定役（judge）に従わせる"""
    if provider not in PROVIDERS:
        raise ValueError(f"送り先 '{provider}' はありません")
    for task in TASKS:
        if family(task) != task and family(task) in TASKS:                  # judge.xxx → judge に従う（assist.xxx の族「assist」はタスクではないので各自に入れる）
            set_route(task, None)
            continue
        cur = _stored_route(task) or {}
        set_route(task, provider, account, model, effort=cur.get("effort"), max_tokens=cur.get("max_tokens"), by=by)
    return all_routes()


def routes_listing(lang="ja"):
    return [{"task": k, "agent": t["agent"], "family": t.get("family"), "label": t["label"], "route": route(k), "stored": _stored_route(k)} for k, t in TASKS.items()]


# --- 呼び出し -------------------------------------------------------------

class Result:
    def __init__(self, text, provider, model, input_tokens=0, output_tokens=0, usd=0.0, raw=None):
        self.text, self.provider, self.model = text, provider, model
        self.input_tokens, self.output_tokens, self.usd, self.raw = input_tokens, output_tokens, usd, raw


def _record(task, res, slug=None, mode="real", meta=None):
    from .. import auth as AUTH
    from .. import usage as U
    if slug and not (meta or {}).get("ep"):                            # どの話の仕事か（費用の集計の話ごとの明細）
        try:
            from .. import assist as A
            ep = A.current_ep(slug)
            if ep:
                meta = dict(meta or {}, ep=ep)
        except Exception:
            pass
    U.record("ai." + task, res.usd, user=AUTH.current_id(), project=slug, provider=res.provider, model=res.model,
             input_tokens=res.input_tokens, output_tokens=res.output_tokens, meta=meta, mode=mode)


def provider_impl(name):
    from . import providers
    if name not in PROVIDERS:
        raise AIError(f"送り先 '{name}' は使えません（openai か anthropic）")
    return {"anthropic": providers.AnthropicAPI, "openai": providers.OpenAIAPI}[name]


def complete(task, prompt, system=None, slug=None, timeout=600, record=True, images=None, override=None):
    """道具なしで 1 回聞いて Result を返す（判定役など）。使用量を記録する。API の送り先は呼ぶ前に上限を確かめる。
    images＝付ける画像のパス（フレームワークの審査の段）。override＝{provider, model, effort}：この呼び出しだけ割り当てを替える（段で送り先とモデルを決めたとき）"""
    r = route(task)
    if override and override.get("provider") and override["provider"] not in PROVIDERS:   # 古い設定の本機ログインの送り先：既定の API の送り先で同じモデル名を使う
        override = dict(override, provider=r["provider"], account=r.get("account"))
    if override and override.get("provider"):
        acc = override.get("account")
        if (PROVIDERS.get(override["provider"]) or {}).get("needs_key"):   # 鍵の要る送り先：どのアカウントかはこのサーバーが決める（段には送り先の名前だけ）
            acc = account_for(override["provider"], task, acc)
        r = dict(r, provider=override["provider"], account=acc, model=override.get("model") or "", effort=override.get("effort") or r.get("effort"), source="override")
    impl = provider_impl(r["provider"])(r)
    from .. import auth as AUTH
    from .. import usage as U
    U.check(AUTH.current_id(), gens=0)
    res = impl.complete(prompt, system=system, timeout=timeout, images=images) if images else impl.complete(prompt, system=system, timeout=timeout)
    if record:
        _record(task, res, slug)
    return res
