"""試験用の「測るサービス」（docs/measure_api.md の約束どおりに答える。本物の物差しは使わない）。
使い方：python3 tools/fake_measure.py [port]   （既定 8794、キー test-key）
動画の名前で答えを変える：名前に "badlip" があれば口の合い方 0.2、"othervoice" があれば別人の声の埋め込み"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "test-key"
VOICE_A = [1.0, 0.0, 0.0, 0.0]
VOICE_B = [0.0, 1.0, 0.0, 0.0]


def answer(body):
    name = (body.get("video") or {}).get("name") or ""
    lines = body.get("lines") or []
    want = sum(max(0.0, l["end"] - l["start"]) for l in lines)
    out = {"version": "fake-measure-1"}
    if "lipsync" in body.get("metrics", []):
        out["lipsync"] = {"score": 0.2 if "badlip" in name else 0.9, "raw": {"conf": 1.0 if "badlip" in name else 8.0}}
    if "voice" in body.get("metrics", []):
        out["voice"] = {"speakers": [{"speaker": l["speaker"], "embedding": VOICE_B if "othervoice" in name else VOICE_A, "sec": l["end"] - l["start"]} for l in lines[:1]]}
    if "speech" in body.get("metrics", []):
        out["speech"] = {"spoken_sec": round(want * 0.95, 2)}
    return out


class H(BaseHTTPRequestHandler):
    def _j(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _auth(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self._j(401, {"error": "bad key"})
            return False
        return True

    def do_GET(self):
        if self._auth() and self.path == "/health":
            self._j(200, {"ok": True, "metrics": ["lipsync", "voice", "speech"], "version": "fake-measure-1"})

    def do_POST(self):
        if not self._auth():
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/v1/measure":
            self._j(200, answer(body))
        else:
            self._j(404, {"error": "not found"})

    def log_message(self, *a):
        pass


def serve(port=8794):
    s = ThreadingHTTPServer(("127.0.0.1", port), H)
    return s


if __name__ == "__main__":
    srv = serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8794)
    print(f"fake measure on {srv.server_address[1]}", flush=True)
    srv.serve_forever()
