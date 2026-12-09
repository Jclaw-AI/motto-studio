"""MCP の HTTP の口。POST /mcp に JSON-RPC を送る（Streamable HTTP の JSON 応答の形）。
中のツールは、このサーバー自身の /api/v1 を同じトークン（または同じ Cookie）で呼ぶので、権限・範囲は API と同じ"""
from .. import mcp as MCP
from . import route


def _loopback(h):
    from .. import server as S
    host, port = h.server.server_address[:2]
    host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    return f"{'https' if S.TLS_ON else 'http'}://{host}:{port}"


@route("POST", r"/mcp")
def mcp_post(h, q):
    payload = h._read_json()
    from .. import server as S
    proto = (h.headers.get("X-Forwarded-Proto") or ("https" if S.TLS_ON else "http")).split(",")[0].strip()
    host = (h.headers.get("X-Forwarded-Host") or h.headers.get("Host") or "").split(",")[0].strip()
    client = MCP.Client(_loopback(h), insecure_local=True, headers={"Authorization": h.headers.get("Authorization"), "Cookie": h.headers.get("Cookie"),
                                                                 "X-Forwarded-Proto": proto, "X-Forwarded-Host": host})   # 中で呼ぶ API が、外から見た住所でリンクを作れるように
    resp = MCP.handle_payload(payload, client)
    if resp is None:                                                   # 通知だけ
        h.send_response(202)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    return h._json(resp)


@route("GET", r"/mcp")
def mcp_get(h, q):
    return h._json({"error": "MCP は POST で送ってください（JSON-RPC）"}, 405, headers=[("Allow", "POST")])
