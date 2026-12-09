"""管理者：監視。状態の監視と警告を 1 か所にまとめる
GET /api/admin/monitor → {at, mode, services: [...], alerts: [...]}
  services：{group, id, name, state, detail}
     group＝video（動画のバックエンド）｜measure（測るサービス）｜image（画像）｜ai（AI のアカウント）
     state＝ok（使える）｜busy（生成中）｜warn（注意）｜down（届かない・エラー）｜off（止めている）｜unset（未設定）｜unknown（確かめ中）
     name・detail は {ja, zh, en} か、そのままの文字（住所など）
  alerts：{level: error|warn, code, args}（文は画面の訳のキー alert.<code>）
読むだけ。直すのは「供給元とモデル」「AI」の画面。
"""
import time

from .. import infra as INF
from .. import models as M
from . import route
from .admin_users import _admin_only

L = lambda ja, zh, en: {"ja": ja, "zh": zh, "en": en}   # noqa: E731


def _video(services, alerts):
    """動画のバックエンド（backends.py に登録されたもの）を 1 つずつ確かめる。疑似のときは送らないので接続は見ない"""
    from .. import backends as BK
    from .. import generation as F
    real = F.MODE == "real"
    for b in BK.modules():
        name = getattr(b, "LABEL_JA", None) or b.__name__.rsplit(".", 1)[-1]
        try:
            ok = not hasattr(b, "configured") or bool(b.configured())
            st = b.status() if (real and ok and hasattr(b, "status")) else {}
        except Exception as e:                                   # 1 つの確認が落ちても、ほかは出す
            ok, st = True, {"reachable": False, "error": str(e)[:160]}
        if not ok:
            state, detail = "unset", ""
        elif st.get("reachable") is False:
            state, detail = "down", st.get("error") or ""
            alerts.append({"level": "error", "code": "machine_down", "args": [name]})
        elif st.get("busy"):
            state, detail = "busy", st.get("url") or ""
        else:
            state, detail = "ok", st.get("base_url") or st.get("url") or b.PREFIX
        services.append({"group": "video", "id": "backend:" + b.PREFIX, "name": name, "state": state, "detail": detail})
    st = INF.provider_state("measure")
    if st["state"] == "ready":                                   # 測るサービス（点に使うので、疑似のときも本物に届くかを見る）
        from .. import measure as MS
        s = MS.status()
        state = "down" if s.get("reachable") is False else "ok"
        if state == "down":
            alerts.append({"level": "warn", "code": "measure_down", "args": [st["label"].get("ja") or "measure"]})
        services.append({"group": "measure", "id": "measure", "name": st["label"], "state": state, "detail": st["endpoint"]["value"]})
    enabled = list(M.ENABLED_VIDEO_MODELS)
    usable = M.usable_video_models()
    if real and not usable:
        alerts.append({"level": "error", "code": "no_video_model", "args": []})
    elif real and enabled and enabled[0] not in usable:
        alerts.append({"level": "warn", "code": "default_model_unavailable", "args": [M.VIDEO_MODELS[enabled[0]].name_ja.split("（")[0]]})


def _image(services, alerts):
    from .admin_infra import _image_state
    from .. import generation as F
    im = _image_state()
    ok = im["ready"] or F.MODE != "real"
    services.append({"group": "image", "id": "image", "name": "OpenAI Images API", "state": "ok" if ok else "unset", "detail": im["model"]})
    if not ok:
        alerts.append({"level": "error", "code": "no_image_engine", "args": []})


def _ai(services, alerts):
    from .. import assist as A
    from .. import llm as LLM
    accs = list(LLM.list_accounts())
    for a in accs:
        services.append({"group": "ai", "id": "ai:" + a["id"], "name": f"{a['provider']} · {a['name']}", "state": "ok" if a.get("enabled") else "off", "detail": a.get("base_url") or ""})
    if A.MODE == "real" and not any(a.get("enabled") for a in accs):
        alerts.append({"level": "error", "code": "no_ai", "args": []})


def snapshot():
    from .. import generation as F
    services, alerts = [], []
    for fn in (_video, _image, _ai):
        try:
            fn(services, alerts)
        except Exception as e:                                       # 1 つの確認が落ちても、ほかは出す
            alerts.append({"level": "warn", "code": "check_failed", "args": [fn.__name__.strip("_"), str(e)[:160]]})
    alerts.sort(key=lambda a: a["level"] != "error")
    return {"at": time.time(), "mode": F.MODE, "services": services, "alerts": alerts}


_CACHE = {"at": 0.0, "val": None}
CACHE_SEC = 20                                                       # 上の帯・総覧・監視が同じ答えを見る（別々に確かめると食い違う）


def cached(max_age=CACHE_SEC):
    """監視の今（20 秒おぼえる）。上の帯・総覧・監視の画面はすべてここを読む（別々に確かめると、時刻がずれて食い違う）"""
    if _CACHE["val"] is None or time.time() - _CACHE["at"] > max_age:
        try:
            _CACHE.update(at=time.time(), val=snapshot())
        except Exception as e:
            from .. import generation as F
            _CACHE.update(at=time.time(), val={"at": time.time(), "mode": F.MODE, "services": [], "alerts": [{"level": "warn", "code": "check_failed", "args": ["monitor", str(e)[:160]]}]})
    return _CACHE["val"]


@route("GET", r"/api/admin/monitor", admin=True)
def get_monitor(h, q):
    if _admin_only(h):
        return
    return h._json(cached(0 if q.get("fresh") else CACHE_SEC))
