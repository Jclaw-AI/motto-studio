"""生成リソースの制御面：機能を足したら割り当てにその名前が出て、供給元とモデルを選ぶだけで使えるようにする。

決まり（ここだけを見れば分かるように）：
  1. 供給元（provider）は「種類（kind）」を 1 つ持ち、その種類のモデルの一覧をぶら下げる。管理画面の ①供給元とモデル で足す。
       llm     ：①で登録した API の口座（OpenAI 互換・Anthropic 互換。既定の送り先は APIRouter）と環境変数のキー
       video   ：infra.PROVIDERS の動画の供給元（OpenAI Videos API の形。既定は APIRouter）と MOTTO_BACKENDS のプラグイン
       image   ：OpenAI 互換の Images API
       measure ：測るサービス
  2. 機能（function）は「種類」を 1 つ持つ。②モデルの割り当て はこの一覧をそのまま描く（画面に機能ごとの決め打ちは書かない）。
       llm の機能 ＝ llm.TASKS（ここに 1 行足せば割り当てに出る）
       それ以外   ＝ 下の FUNCTIONS（ここに 1 行足せば割り当てに出る）
  3. 割り当て ＝ 機能ごとに「供給元 → その供給元のモデル」。モデルの一覧が取れない供給元は手で書く（free）。
     multi の機能（動画）は、選べるモデルを並べ、先頭が新しい作品の既定。
  4. 呼ぶ側は assigned(機能) で {provider, model} を読む（llm は llm.route、画像は images.chosen_engine と同じ値）。
     自前の保存は settings の scope "res_assign"（llm・動画・画像は今までの保存場所をそのまま使う）。
  5. 価格は ③価格（pricing）、費用は ④費用の集計。ここは「どれを使うか」だけ。
"""
import json
import re

from . import db as DB
from . import project as P

SCOPE = "res_assign"

KINDS = {
    "llm": {"ja": "言語モデル", "en": "Language models"},
    "video": {"ja": "動画", "en": "Video"},
    "image": {"ja": "画像", "en": "Images"},
    "measure": {"ja": "測る", "en": "Measurement"},
}

# llm 以外の機能。新しい機能はここに 1 行（id・種類・名前・説明）。multi＝並べて選ぶ（先頭が既定）
FUNCTIONS = [
    {"id": "video.generate", "kind": "video", "multi": True,
     "label": {"ja": "動画の生成（作品で選べるモデル。先頭が既定）", "en": "Video generation (models projects can pick; first is default)"}},
    {"id": "image.generate", "kind": "image",
     "label": {"ja": "画像の生成（人物・舞台・小道具・絵コンテ）", "en": "Image generation (characters, locations, props, storyboards)"}},
    {"id": "measure.objective", "kind": "measure",
     "label": {"ja": "客観の測定（口の合い方・声・セリフの長さ）", "en": "Objective measurement (lip sync, voice, line timing)"}},
]


def _strip(name):
    return re.sub(r"\s*[（(].*?[）)]", "", name or "").strip() or name


# ---------------------------------------------------------------- 供給元（種類ごと）

def providers(kind):
    """その種類の供給元：[{id, label, ready, models: [{id, name}], free}]。①で足したもの・使えるものだけ"""
    if kind == "llm":
        from . import llm as L
        claude = [m for m in L.prices() if m.startswith("claude-")]
        out = []
        for a in L.list_accounts():                                     # モデルの一覧は目安（送り先が受け付ける名前なら何でも書ける＝free）
            if not a.get("enabled"):
                continue
            ms = claude if a["provider"] == "anthropic" else list(L.prices())
            out.append({"id": a["id"], "provider": a["provider"], "label": {k: f"{v} · {a['name']}" for k, v in L.PROVIDERS[a["provider"]]["label"].items()},
                        "endpoint": L.base_url_of(a) or "", "ready": True, "free": True, "models": [{"id": m, "name": m} for m in ms]})
        return out
    if kind == "video":
        from . import infra as INF
        from . import models as M
        added = INF.providers_added()
        out = []
        for pid, p in INF.all_providers().items():
            keys = INF._models_for(p["prefix"]) if p.get("prefix") else []
            if pid not in added or not keys:
                continue
            out.append({"id": pid, "label": p["label"], "ready": True, "free": False,
                        "models": [{"id": k, "name": _strip(M.VIDEO_MODELS[k].name_ja)} for k in keys]})
        return out
    if kind == "image":
        from .routes.admin_infra import _image_state
        return _image_state()["providers"]
    if kind == "measure":
        from . import infra as INF
        from . import measure as MS
        off = {"id": "off", "label": {"ja": "測らない", "en": "Don't measure"}, "ready": True, "free": False, "models": []}
        if "measure" not in INF.providers_added():
            return [off]
        return [off, {"id": "measure", "label": INF.PROVIDERS["measure"]["label"], "ready": bool(MS._cfg()[0] and MS._cfg()[1]), "free": False,
                 "models": [{"id": m, "name": m} for m in MS.METRICS]}]
    return []


# ---------------------------------------------------------------- 割り当て

def _stored(fid):
    r = DB.q1("SELECT value FROM settings WHERE scope=? AND key=?", (SCOPE, fid))
    try:
        return json.loads(r["value"]) if r else None
    except ValueError:
        return None


def _put(fid, value, by=None):
    DB.ex("INSERT INTO settings(scope,key,value,updated_at,updated_by) VALUES(?,?,?,?,?) ON CONFLICT(scope,key) DO UPDATE SET "
          "value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by", (SCOPE, fid, json.dumps(value), P.now_iso(), by))


def functions():
    """②モデルの割り当ての行：[{id, kind, label, multi, family, agent, assigned}]（llm.TASKS ＋ FUNCTIONS の順）"""
    from . import llm as L
    out = []
    for task, t in L.TASKS.items():
        out.append({"id": "llm:" + task, "kind": "llm", "label": t["label"], "multi": False, "family": ("llm:" + t["family"]) if t.get("family") else None,
                    "agent": t["agent"], "assigned": assigned("llm:" + task)})
    for f in FUNCTIONS:
        out.append(dict(f, multi=bool(f.get("multi")), family=None, agent=False, assigned=assigned(f["id"])))
    return out


def assigned(fid):
    """機能の今の割り当て。llm：{provider, account, model, effort, max_tokens, source}／multi：{items: [{provider, model}]}／ほか：{provider, model}"""
    if fid.startswith("llm:"):
        from . import llm as L
        r = L.route(fid[4:])
        return dict(r, provider=r.get("account") or r["provider"], kind_provider=r["provider"])
    if fid == "video.generate":
        from . import infra as INF
        from . import models as M
        added = INF.providers_added()                                # ①で外した・足していない供給元のモデルが残っていたら印を付ける（画面で外すか、①で足す）
        return {"items": [{"provider": INF.provider_of(k), "model": k, "missing": INF.provider_of(k) not in added} for k in M.ENABLED_VIDEO_MODELS]}
    if fid == "image.generate":
        from . import config as C
        eng = C.get("image.engine") or "auto"
        cur = next((p for p in providers("image") if p["id"] == eng), None)
        return {"provider": eng, "model": (cur or {}).get("model") or ""}
    if fid == "measure.objective":
        s = _stored(fid) or {}
        on = s.get("provider") != "off" and len(providers("measure")) > 1
        return {"provider": "measure" if on else "off", "model": ",".join(__import__("motto_studio.measure", fromlist=["METRICS"]).METRICS) if on else ""}
    return _stored(fid) or {"provider": "", "model": ""}


def assign(fid, provider=None, model=None, items=None, extra=None, by=None):
    """割り当てを変える（画面の ② が呼ぶ）。provider＝None で既定に戻す（llm）"""
    extra = extra or {}
    if fid.startswith("llm:"):
        from . import llm as L
        task = fid[4:]
        if provider in (None, ""):
            return L.set_route(task, None)
        acc = L.get_account(provider)
        if not acc:
            raise ValueError("その供給元（口座）はありません。①供給元とモデルで先に登録します")
        return L.set_route(task, acc["provider"], provider, model, extra.get("effort"), extra.get("max_tokens"), by=by)
    if fid == "video.generate":
        from . import infra as INF
        keys = [str(x.get("model") if isinstance(x, dict) else x) for x in (items or [])]
        offered = {m["id"] for p in providers("video") for m in p["models"]}
        bad = [k for k in keys if k not in offered]
        if bad:
            raise ValueError(f"①で足していない供給元のモデルです：{'、'.join(bad)}")
        if not keys:
            raise ValueError("動画のモデルを 1 つ以上選んでください")
        return INF.set_video_models(list(dict.fromkeys(keys)), by=by)
    if fid == "image.generate":
        from .routes.admin_infra import _image_set, _image_state
        d = {"engine": provider or "auto", "model": model}
        if provider == "openai":
            st = _image_state()
            d["account"] = extra.get("account") or st["account"] or (st["accounts"][0]["id"] if st["accounts"] else None)
            d["model"] = model or st["model"]
        return _image_set(d, by)
    if fid == "measure.objective":
        if provider not in ("measure", "off"):
            raise ValueError("測るサービスか「測らない」を選んでください")
        return _put(fid, {"provider": provider}, by)
    if not any(f["id"] == fid for f in FUNCTIONS):
        raise KeyError("その機能はありません")
    if provider and not any(p["id"] == provider for p in providers(next(f["kind"] for f in FUNCTIONS if f["id"] == fid))):
        raise ValueError("①で足していない供給元です")
    return _put(fid, {"provider": provider or "", "model": (model or "").strip()}, by)


FW_ALSO = {"image.generate": "image", "video.generate": "video", "measure.objective": "measure"}   # フレームワークの作品でも段の外で使う割り当て。言語モデルの仕事（直し・書き足し・確認・BGM・素材の文の直し・会話）は全部 FW の段と会話の設定（chat）が受け持つ
FW_OUTSIDE = {"llm:judge.triage": "triage", "llm:judge": "score"}         # 作品の外（原作ライブラリの簡易審査・工場の点数）。フレームワークに関係なく効く


def fw_uses(d, steps=()):
    """②の「表示」でフレームワークを選んだとき、割り当てごとにその作品で使うか → {機能の id: {group: also|outside|unused, why}}。
    steps＝fw_view の段。段がモデルを決めていなければ、その段が読む割り当ても使う（why＝step）。
    段の外の割り当ては FW_ALSO・FW_OUTSIDE だけ。ほかの脚本・審査の割り当ては、フレームワークの無い作品だけが使う（server.py の全自動は framework があると段だけを流す）"""
    out = {}
    for f in functions():
        fid = f["id"]
        via = [s["id"] for s in steps if s["function"] == fid and not s["by_fw"]]
        if via:
            out[fid] = {"group": "also", "why": "step", "steps": via}         # 段がこの割り当てを読む
        elif fid in FW_ALSO:
            out[fid] = {"group": "also", "why": FW_ALSO[fid]}
        elif fid in FW_OUTSIDE:
            out[fid] = {"group": "outside", "why": FW_OUTSIDE[fid]}
        else:
            out[fid] = {"group": "unused", "why": ""}
    return out


def fw_view(did):
    """フレームワークの段ごとの言語モデル（②の「表示」で選んだとき。見るだけ）→ {id, title, engines, steps: [{id, name, stage, variants, function, assigned, by_fw}]}。無ければ None
    段の送り先は framework.step_route（流す所と同じ決まり）。段が送り先とモデルを決めていなければ、その割り当て（function）の今の値"""
    from . import framework as FW
    d = FW.get(did)
    if not d:
        return None
    steps = []
    for st in d.get("steps") or []:
        route, model = FW.step_route(d, st)
        a = assigned("llm:" + route)
        if model and model.get("provider"):                          # llm.complete の override と同じ重ね方（鍵の要る送り先は、このサーバーのアカウントを引く）
            from . import llm as L
            acc = L.account_for(model["provider"], route, model.get("account")) if (L.PROVIDERS.get(model["provider"]) or {}).get("needs_key") else model.get("account")
            a = dict(a, provider=acc or model["provider"], model=model.get("model") or "", effort=model.get("effort") or a.get("effort"), source="fw")
        steps.append({"id": st["id"], "name": st.get("name") or st["id"], "stage": st.get("stage") or "script", "variants": st.get("variants") or [],
                      "function": "llm:" + route, "assigned": a, "by_fw": bool(model and model.get("provider"))})
    ch = (d.get("chat") or {}).get("model") or {}
    if ch.get("provider"):                                            # 画面の会話（段ではないが、FW がモデルを決める）
        steps.append({"id": "chat", "name": "chat", "stage": "chat", "variants": [], "function": "llm:assist.chat",
                      "assigned": dict(assigned("llm:assist.chat"), provider=ch["provider"], model=ch.get("model") or "", effort=ch.get("effort"), source="fw"), "by_fw": True})
    return {"id": did, "title": d.get("title") or did, "engines": d.get("engines") or [], "steps": steps, "uses": fw_uses(d, steps)}


def listing(lang="ja", fw=None):
    """画面用：{kinds, functions, providers: {kind: [...]}, efforts, frameworks: [{id, title}], fw}。fw＝表示で選んだフレームワーク（無ければ None＝いつもの流れ）"""
    from . import framework as FW
    from . import llm as L
    return {"kinds": KINDS, "functions": functions(), "providers": {k: providers(k) for k in KINDS}, "efforts": L.EFFORTS,
            "frameworks": [{"id": f["id"], "title": f["title"]} for f in FW.list_frameworks(include_hidden=True)], "fw": fw_view(fw) if fw else None}
