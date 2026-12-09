"""AI 接入層（ルート・アカウント・値段・Claude API／OpenAI API・道具つきの会話）。
本物の API は呼ばない：公式 SDK を、手元の偽のサーバー（base_url）に向ける"""
import json
import pathlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.test_db_auth import fresh_dir

from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import config as C  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import secrets_box as SB  # noqa: E402
from motto_studio import usage as U  # noqa: E402
from motto_studio.llm import agent as AG  # noqa: E402


class FakeAPI:
    """/v1/messages（Anthropic）と /v1/chat/completions（OpenAI）に、積んでおいた返事を順に返す"""
    def __init__(self):
        self.queue, self.requests = [], []
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                api.requests.append({"path": self.path, "body": body, "headers": {k.lower(): v for k, v in self.headers.items()}})
                status, resp = api.queue.pop(0) if api.queue else (500, {"error": {"type": "api_error", "message": "empty queue"}})
                data = json.dumps(resp).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def claude_msg(content, stop="end_turn", model="claude-sonnet-5-5", inp=100, out=20):
    return (200, {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": content, "stop_reason": stop,
                  "stop_sequence": None, "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})


def oa_msg(content=None, tool_calls=None, finish="stop", model="gpt-test", inp=50, out=10):
    m = {"role": "assistant", "content": content}
    if tool_calls:
        m["tool_calls"] = tool_calls
    return (200, {"id": "c1", "object": "chat.completion", "created": 0, "model": model,
                  "choices": [{"index": 0, "message": m, "finish_reason": finish}], "usage": {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out}})


class Base(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        AUTH.add_user("boss", "Boss", "password1", admin=True)
        AUTH.add_user("amy", "Amy", "password1")
        self.api = FakeAPI()
        AUTH.set_current({"id": "amy"})

    def tearDown(self):
        AUTH.set_current(None)
        self.api.close()


class SecretsAndAccounts(Base):
    def test_seal_roundtrip_and_tamper(self):
        s = SB.seal("sk-ant-secret-1234")
        self.assertNotIn("secret", s)
        self.assertEqual(SB.open_(s), "sk-ant-secret-1234")
        bad = s[:-6] + ("A" if s[-6] != "A" else "B") + s[-5:]
        with self.assertRaises(ValueError):
            SB.open_(bad)

    def test_accounts_never_expose_key(self):
        a = L.save_account("anthropic", "main", key="sk-ant-abcdefgh9999")
        self.assertNotIn("key", a)
        self.assertEqual(a["key_hint"], "…9999")
        self.assertEqual(L.get_account(a["id"], reveal=True)["key"], "sk-ant-abcdefgh9999")
        with self.assertRaises(ValueError):
            L.save_account("claude_code", "x", key="k")
        with self.assertRaises(ValueError):
            L.save_account("openai", "x", key="k", base_url="http://evil.example.com")
        L.set_route("judge", "anthropic", a["id"], "claude-sonnet-5-5")
        with self.assertRaises(ValueError):                            # 使っているタスクがある
            L.delete_account(a["id"])


class Routing(Base):
    def test_default_is_openai_with_config_models(self):
        r = L.route("assist.prompt")
        self.assertEqual((r["provider"], r["model"], r["source"]), ("openai", "claude-opus-5-5", "default"))   # 既定は OpenAI 互換（APIRouter）
        C.put("ai.review.model", "claude-haiku-5-5")
        self.assertEqual(L.route("assist.review")["model"], "claude-haiku-5-5")
        self.assertEqual(L.route("judge.compare")["model"], "claude-sonnet-5-5")   # 判定役が空ならアシストと同じ

    def test_family_fallback_and_validation(self):
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("judge", "openai", a["id"], "gpt-test")
        self.assertEqual((L.route("judge.ideas")["provider"], L.route("judge.ideas")["source"]), ("openai", "family"))
        b = L.save_account("anthropic", "an", key="sk-ant-test-0001")
        L.set_route("judge.ideas", "anthropic", b["id"], model="claude-haiku-5-5")
        self.assertEqual((L.route("judge.ideas")["provider"], L.route("judge.ideas")["source"]), ("anthropic", "task"))
        with self.assertRaises(ValueError):
            L.set_route("judge", "openai", None, "gpt-test")           # アカウントが要る
        with self.assertRaises(ValueError):
            L.set_route("judge", "anthropic", a["id"], "claude-x")     # 送り先とアカウントが合わない
        with self.assertRaises(KeyError):
            L.set_route("nope", "openai")
        with self.assertRaises(ValueError):
            L.set_route("judge", "claude_code")                          # 本機のログインの送り先は無い
        L.set_route("judge", None)
        self.assertEqual(L.route("judge.compare")["provider"], "openai")


class SwitchAll(Base):
    def test_switch_all_routes(self):
        a = L.save_account("openai", "oa", key="sk-test-openai-0001")
        L.set_route("assist.review", "openai", a["id"], "gpt-old", effort="low")
        L.set_route("judge.digest", "openai", a["id"], "gpt-cheap")
        L.set_all_routes("openai", a["id"], "gpt-new")
        r = L.route("assist.review")
        self.assertEqual((r["provider"], r["model"], r["effort"]), ("openai", "gpt-new", "low"))   # 考える量はそのまま
        self.assertEqual((L.route("judge.digest")["source"], L.route("judge.digest")["model"]), ("family", "gpt-new"))
        b = L.save_account("anthropic", "an", key="sk-ant-test-0001")
        L.set_all_routes("anthropic", b["id"], "claude-sonnet-5")
        for t in L.TASKS:
            self.assertEqual((L.route(t)["provider"], L.route(t)["model"]), ("anthropic", "claude-sonnet-5"), t)


class Complete(Base):
    def test_anthropic_complete_records_usage(self):
        a = L.save_account("anthropic", "main", key="sk-ant-test-0001", base_url=self.api.base)
        L.set_route("judge", "anthropic", a["id"], "claude-sonnet-5-5", effort="low")
        self.api.queue.append(claude_msg([{"type": "text", "text": "勝ち: A"}], inp=1000, out=200))
        res = L.complete("judge.compare", "比べて", system="審査員", slug="p1")
        self.assertEqual(res.text, "勝ち: A")
        req = self.api.requests[-1]
        self.assertEqual(req["body"]["system"], "審査員")
        self.assertEqual(req["body"]["output_config"], {"effort": "low"})
        self.assertNotIn("fallbacks", req["body"])                      # β 機能は公式の Claude API に送るときだけ（APIRouter などには送らない）
        self.assertIn("sk-ant-test-0001", req["headers"].get("x-api-key", "") + req["headers"].get("authorization", ""))
        self.assertAlmostEqual(res.usd, (1000 * 2 + 200 * 10) / 1e6)
        row = U.recent("amy", 1)[0]
        self.assertEqual((row["task"], row["provider"], row["project"], row["input_tokens"]), ("ai.judge.compare", "anthropic", "p1", 1000))

    def test_anthropic_refusal_and_errors(self):
        a = L.save_account("anthropic", "main", key="sk-ant-test-0001", base_url=self.api.base)
        L.set_route("judge", "anthropic", a["id"], "claude-haiku-5-5")
        self.api.queue.append(claude_msg([], stop="refusal"))
        with self.assertRaises(L.AIError):
            L.complete("judge", "x")
        self.api.queue.append((401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}))
        with self.assertRaises(L.AIError) as cm:
            L.complete("judge", "x")
        self.assertIn("キー", str(cm.exception))
        self.assertNotIn("fallbacks", self.api.requests[-1]["body"])   # Haiku は対象外

    def test_openai_complete_and_effort_only_when_set(self):
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("judge", "openai", a["id"], "gpt-test")
        L.set_price("gpt-test", 1.0, 4.0)
        self.api.queue.append(oa_msg("OK", inp=1000, out=1000))
        res = L.complete("judge", "hi", system="sys")
        self.assertEqual((res.text, res.usd), ("OK", 0.005))
        body = self.api.requests[-1]["body"]
        self.assertEqual(body["messages"][0], {"role": "system", "content": "sys"})
        self.assertNotIn("reasoning_effort", body)
        L.set_route("judge", "openai", a["id"], "gpt-test", effort="xhigh")
        self.api.queue.append(oa_msg("OK"))
        L.complete("judge", "hi")
        self.assertEqual(self.api.requests[-1]["body"]["reasoning_effort"], "high")

    def test_api_calls_respect_quota(self):
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("judge", "openai", a["id"], "gpt-test")
        U.set_quota("amy", usd_month=0.001)
        U.record("ai.judge", 0.002, user="amy")
        with self.assertRaises(U.QuotaError):
            L.complete("judge", "hi")
        self.assertEqual(self.api.requests, [])

    def test_judge_ask_uses_route(self):
        from motto_studio import judge as JG
        a = L.save_account("anthropic", "main", key="sk-ant-test-0001", base_url=self.api.base)
        L.set_route("judge.ideas", "anthropic", a["id"], "claude-haiku-5-5")
        self.api.queue.append(claude_msg([{"type": "text", "text": "案1"}]))
        orig = JG._is_mock
        JG._is_mock = lambda: False
        try:
            self.assertEqual(JG._ask("案を出して", kind="ideas", slug="p1"), "案1")
        finally:
            JG._is_mock = orig
        self.assertEqual(self.api.requests[-1]["body"]["model"], "claude-haiku-5-5")


class FakeRun:
    def __init__(self, slug):
        self.slug, self.requester, self.fresh, self.events = slug, {"id": "amy", "name": "Amy"}, False, []
        self._stop = threading.Event()

    def emit(self, role, text, label=None):
        self.events.append((role, text))


class Agent(Base):
    def setUp(self):
        super().setUp()
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        (P.PROJECTS_DIR / "demo").mkdir()
        (P.PROJECTS_DIR / "demo" / "notes.md").write_text("line one\nline two\n", encoding="utf-8")
        (P.PROJECTS_DIR / "other").mkdir()
        (P.PROJECTS_DIR / "other" / "secret.md").write_text("nope", encoding="utf-8")

    def tearDown(self):
        P.PROJECTS_DIR = self._old
        super().tearDown()

    def test_workspace_is_confined(self):
        ws = AG.Workspace("demo")
        self.assertIn("line two", ws.read_file("notes.md"))
        self.assertIn("line two", ws.read_file("projects/demo/notes.md"))
        for bad in ("../other/secret.md", "/etc/passwd", "../../.env"):
            with self.assertRaises(AG.ToolError):
                ws.read_file(bad)
        with self.assertRaises(AG.ToolError):
            ws.write_file("@skills/x.md", "x")
        with self.assertRaises(AG.ToolError):
            ws.run_motto("serve")
        with self.assertRaises(AG.ToolError):
            ws.run_motto("validate", ["/etc/passwd"])
        with self.assertRaises(AG.ToolError):
            ws.call("write_file", {"path": "a", "content": "b", "mode": "x"})
        self.assertIn("story-craft", ws.read_skill(""))
        ws.write_file("drafts/a.md", "hello")
        self.assertIn("1 か所", ws.edit_file("drafts/a.md", "hello", "bye"))
        self.assertIn("drafts/a.md:1: bye", ws.grep("bye"))

    def test_anthropic_agent_loop_writes_and_keeps_history(self):
        a = L.save_account("anthropic", "main", key="sk-ant-test-0001", base_url=self.api.base)
        L.set_route("assist.chat", "anthropic", a["id"], "claude-sonnet-5-5")
        self.api.queue += [
            claude_msg([{"type": "text", "text": "書きます"}, {"type": "tool_use", "id": "tu_1", "name": "write_file", "input": {"path": "drafts/x.md", "content": "本文"}},
                        {"type": "tool_use", "id": "tu_2", "name": "read_file", "input": {"path": "../other/secret.md"}}], stop="tool_use"),
            claude_msg([{"type": "text", "text": "書き終えました"}]),
        ]
        run = FakeRun("demo")
        AG.run_turn(run, "メモを書いて", "assist.chat", L.route("assist.chat"), "指示書")
        self.assertEqual((P.PROJECTS_DIR / "demo" / "drafts" / "x.md").read_text(encoding="utf-8"), "本文")
        self.assertIn(("assistant", "書き終えました"), run.events)
        self.assertIn(("tool", "書き込み: projects/demo/drafts/x.md"), run.events)
        second = self.api.requests[1]["body"]["messages"]
        results = second[-1]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["tu_1", "tu_2"])   # 結果は 1 つの user にまとめる
        self.assertTrue(results[1]["is_error"])
        self.assertIn("指示書", self.api.requests[0]["body"]["system"])
        hist = json.loads((P.PROJECTS_DIR / "demo" / "assist" / "api_session.json").read_text(encoding="utf-8"))
        self.assertEqual(len(hist["history"]), 4)
        row = U.recent("amy", 1)[0]
        self.assertEqual((row["task"], row["input_tokens"]), ("ai.assist.chat", 200))
        # 次の依頼は続きから
        self.api.queue.append(claude_msg([{"type": "text", "text": "はい"}]))
        AG.run_turn(FakeRun("demo"), "続けて", "assist.chat", L.route("assist.chat"), "指示書")
        self.assertEqual(len(self.api.requests[-1]["body"]["messages"]), 5)

    def test_openai_agent_loop(self):
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("assist.chat", "openai", a["id"], "gpt-test")
        self.api.queue += [
            oa_msg(None, [{"id": "call_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}], finish="tool_calls"),
            oa_msg("一覧を見ました"),
        ]
        run = FakeRun("demo")
        AG.run_turn(run, "ファイルを見て", "assist.chat", L.route("assist.chat"), "sys")
        msgs = self.api.requests[1]["body"]["messages"]
        self.assertEqual(msgs[-1]["role"], "tool")
        self.assertIn("notes.md", msgs[-1]["content"])
        self.assertEqual(run.events[-1], ("assistant", "一覧を見ました"))

    def test_images_reach_the_model_but_not_the_saved_history(self):
        """版の確認は画像（コマ並べ・顔の拡大）を見て決める：道具で開いた画像・確認の依頼に付けた画像を API にも渡す。保存する履歴には画像の中身を残さない"""
        from unittest import mock
        from motto_studio import assist as A
        png = P.PROJECTS_DIR / "demo" / "review" / "cut_01_v1_1.png"
        png.parent.mkdir()
        png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self.assertIsInstance(AG.Workspace("demo").read_file("review/cut_01_v1_1.png"), AG.Image)
        # OpenAI：道具の結果のあとに user で画像
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("assist.chat", "openai", a["id"], "gpt-test")
        self.api.queue += [oa_msg(None, [{"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "review/cut_01_v1_1.png"}'}}], finish="tool_calls"),
                           oa_msg("見ました")]
        AG.run_turn(FakeRun("demo"), "コマを見て", "assist.chat", L.route("assist.chat"), "sys")
        msgs = self.api.requests[1]["body"]["messages"]
        self.assertEqual((msgs[-2]["role"], msgs[-1]["role"]), ("tool", "user"))
        self.assertTrue(msgs[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
        saved = (P.PROJECTS_DIR / "demo" / "assist" / "api_session.json").read_text(encoding="utf-8")
        self.assertNotIn("base64", saved)
        # Anthropic：確認の依頼（fresh）には check-video の画像を最初から付け、道具の結果にも画像を入れる
        b = L.save_account("anthropic", "main", key="sk-ant-test-0001", base_url=self.api.base)
        L.set_route("assist.review", "anthropic", b["id"], "claude-sonnet-5-5")
        self.api.queue += [claude_msg([{"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "review/cut_01_v1_1.png"}}], stop="tool_use"),
                           claude_msg([{"type": "text", "text": "良い"}])]
        run = FakeRun("demo")
        run.fresh = True
        with mock.patch.object(A, "_review_inputs", return_value=("依頼＋報告", [str(png)])):
            AG.run_turn(run, "版 v1 を確認して", "assist.review", L.route("assist.review"), "sys")
        first = self.api.requests[2]["body"]["messages"][0]["content"]
        self.assertEqual([x["type"] for x in first], ["text", "image"])
        tr = self.api.requests[3]["body"]["messages"][-1]["content"][0]
        self.assertIn("もう見えています", tr["content"])                                  # 付けた画像は読み直させない
        self.assertTrue(AG._is_user_text(self.api.requests[3]["body"]["messages"][0]))     # 画像付きの依頼も切れ目になる
        self.assertFalse(AG._is_user_text(msgs[-1]))                                        # 道具で開いた画像の知らせは切れ目にしない

    def test_verdict_ends_turn_and_beat_get_is_preloaded(self):
        """verdict を実行したら結果を返す往復をせずに終わる。依頼の文の beat-get は先に実行して付ける（消費を減らす）"""
        from unittest import mock
        a = L.save_account("openai", "oa", key="sk-test-openai-0001", base_url=self.api.base + "/v1")
        L.set_route("assist.prompt", "openai", a["id"], "gpt-test")
        calls = []
        def fake_run(self, command, args=None):
            calls.append((command, list(args or [])))
            return "ビートの中身" if command == "beat-get" else "記録しました"
        self.api.queue += [oa_msg(None, [{"id": "c1", "type": "function", "function": {"name": "run_motto", "arguments": '{"command": "prompt-fix", "args": ["--cut", "3"]}'}},
                                         {"id": "c2", "type": "function", "function": {"name": "run_motto", "arguments": '{"command": "verdict", "args": ["--cut", "3", "--retry", "x"]}'}}], finish="tool_calls")]
        with mock.patch.object(AG.Workspace, "run_motto", fake_run):
            AG.run_turn(FakeRun("demo"), "python -m motto_studio beat-get demo --cut 3 で読み、直してください", "assist.prompt", L.route("assist.prompt"), "sys")
        self.assertEqual(len(self.api.requests), 1)                                         # verdict のあとに往復しない
        self.assertEqual(calls[0], ("beat-get", ["--cut", "3"]))
        self.assertIn("ビートの中身", self.api.requests[0]["body"]["messages"][-1]["content"])
        self.assertEqual([c[0] for c in calls[1:]], ["prompt-fix", "verdict"])
        hist = json.loads((P.PROJECTS_DIR / "demo" / "assist" / "api_session.json").read_text(encoding="utf-8"))["history"]
        self.assertEqual(hist[-1], {"role": "assistant", "content": "済み"})

    def test_trim_keeps_user_boundary(self):
        h = [{"role": "user", "content": "a" * 100}, {"role": "assistant", "content": "x"},
             {"role": "user", "content": [{"type": "tool_result"}]}, {"role": "user", "content": "b"}, {"role": "assistant", "content": "y"}]
        out = AG.trim(h, limit=60)
        self.assertEqual(out[0], {"role": "user", "content": "b"})


if __name__ == "__main__":
    unittest.main()


class HistorySize(unittest.TestCase):
    """API の会話が積もらない（工場の段の新しい会話で API の履歴を消していなかった）"""

    def test_shrink_old_results_both_formats(self):
        long = "あ" * 5000
        h = [{"role": "user", "content": "依頼"},
             {"role": "tool", "tool_call_id": "1", "content": long},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": long}]},
             {"role": "assistant", "content": long}]
        out = AG._shrink_old(h)
        self.assertLess(len(out[1]["content"]), 600)
        self.assertLess(len(out[2]["content"][0]["content"]), 600)
        self.assertEqual(out[3]["content"], long)                      # 返事は縮めない
        self.assertEqual(h[1]["content"], long)                        # 元は書き換えない

    def test_new_session_clears_api_history(self):
        from motto_studio import assist as A
        import inspect
        body = inspect.getsource(A.send)
        self.assertIn("api_session.json", body.split("run = Run(slug)")[0])


class Attachments(unittest.TestCase):
    """制作の準備・仕上げの新しい会話に、最初に読むものを先に付ける"""

    PJ = {"slug": "demo", "episodes": [{"id": "ep2", "scenes": [
              {"id": "s1", "title": "t", "location_id": "room", "cast_ids": ["kenta:suit"], "prop_ids": ["pen"], "lines": [{"text": "x"}], "story": "長い地の文"}]}],
          "assets": {"characters": [{"id": "kenta", "name_ja": "健太", "images": ["a.png"], "status": "done", "appearance_ja": "黒髪",
                                     "looks": [{"id": "kenta:suit", "images": ["b.png"], "appearance_ja": "スーツ"}]},
                                    {"id": "mika", "name_ja": "美香", "images": []}],
                     "locations": [{"id": "room", "name_ja": "部屋", "anchors": [{"id": "door"}]}],
                     "props": [{"id": "pen", "name_ja": "ペン"}, {"id": "cup", "name_ja": "湯のみ"}]}}

    def test_prep_brief_only_this_episode_without_images(self):
        from motto_studio import assist as A
        b = A._prep_brief(self.PJ, "ep2")
        data = json.loads(b.split("```json\n")[1].split("\n```")[0])
        self.assertEqual([a["id"] for a in data["assets"]["characters"]], ["kenta"])
        self.assertNotIn("images", data["assets"]["characters"][0])
        self.assertNotIn("images", data["assets"]["characters"][0]["looks"][0])
        self.assertEqual(data["assets"]["characters"][0]["looks"][0]["appearance_ja"], "スーツ")
        self.assertEqual([a["id"] for a in data["assets"]["props"]], ["pen"])
        self.assertNotIn("lines", data["scenes"][0])
        self.assertEqual(data["other_asset_ids"]["characters"], ["mika（美香）"])
        self.assertEqual(A._prep_brief(self.PJ, "ep9"), "")

    def test_finish_attaches_beat_get_and_validate(self):
        from motto_studio import assist as A
        calls = []
        old = A._run_motto
        A._run_motto = lambda slug, c, a: (calls.append((c, a)) or (0, f"{c} の出力"))
        try:
            out = A._attachments("demo", "第 2 話を仕上げてください：（新しい会話：この話のビート・脚本の行・演出は python -m motto_studio beat-get demo --ep ep2 で読み、…")
            other = A._attachments("other", "python -m motto_studio beat-get demo --ep ep2 で読み")
            plain = A._attachments("demo", "こんにちは")
        finally:
            A._run_motto = old
        self.assertEqual(calls, [("beat-get", ["--ep", "ep2"]), ("validate", [])])
        self.assertIn("beat-get の出力", out)
        self.assertIn("validate の出力", out)
        self.assertEqual(other, "")
        self.assertEqual(plain, "")
