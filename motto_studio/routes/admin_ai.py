"""管理者：AI の送り先
GET  /api/admin/ai   → {providers, efforts, tasks, accounts, prices, sdk}
POST /api/admin/ai   {"op": ...}
  account_save   {id?, provider, name, key?, base_url?, note?, enabled?}   key を省くと変えない
  account_delete {id}
  route_set      {task, provider, account?, model?, effort?, max_tokens?}
  route_reset    {task}
  route_all      {provider, account?, model?}   全部のタスクを同じ送り先・モデルに（一括切り替え）
  price_set      {model, input, output}   input・output とも null で既定に戻す
  test           {task}   そのタスクのルートで短い質問を 1 回送る（API は課金される）
"""
import importlib.util

from .. import llm as L
from . import route
from .admin_users import _admin_only


def _state():
    return {"providers": L.PROVIDERS, "efforts": L.EFFORTS, "tasks": L.routes_listing(), "accounts": L.list_accounts(), "prices": L.prices(),
            "sdk": {"anthropic": importlib.util.find_spec("anthropic") is not None, "openai": importlib.util.find_spec("openai") is not None}}


@route("GET", r"/api/admin/ai", admin=True)
def get_ai(h, q):
    if _admin_only(h):
        return
    return h._json(_state())


@route("POST", r"/api/admin/ai", admin=True)
def post_ai(h, q):
    if _admin_only(h):
        return
    d = h._read_json()
    op, by = d.get("op"), (h.user or {}).get("id")
    if op == "account_save":
        L.save_account(d.get("provider"), d.get("name"), key=d.get("key") if d.get("key") not in (None, "") else None,
                       base_url=d.get("base_url"), note=d.get("note") or "", enabled=d.get("enabled", True) is not False, aid=d.get("id") or None, by=by)
    elif op == "account_delete":
        L.delete_account(d.get("id"))
    elif op == "route_set":
        L.set_route(d.get("task"), d.get("provider"), d.get("account") or None, d.get("model"), d.get("effort") or None, d.get("max_tokens"), by=by)
    elif op == "route_all":
        L.set_all_routes(d.get("provider"), d.get("account") or None, d.get("model"), by=by)
    elif op == "route_reset":
        L.set_route(d.get("task"), None)
    elif op == "price_set":
        L.set_price(d.get("model"), d.get("input"), d.get("output"), by=by)
    elif op == "test":
        task = d.get("task")
        if task not in L.TASKS:
            return h._error("タスクがありません", 404)
        try:
            res = L.complete(task, "Reply with exactly: OK", system="You are a connectivity check. Reply with exactly the word OK.", timeout=120)
        except L.AIError as e:
            return h._json({"ok": False, "error": str(e)})
        return h._json({"ok": True, "text": res.text[:200], "provider": res.provider, "model": res.model,
                        "input_tokens": res.input_tokens, "output_tokens": res.output_tokens, "usd": res.usd})
    else:
        return h._error("不明な操作です")
    return h._json(dict(ok=True, **_state()))
