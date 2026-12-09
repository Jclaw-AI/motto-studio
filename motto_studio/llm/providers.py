"""送り先ごとの実装。どれも同じ形で使う：
  impl = Cls(route)                    route＝llm.route(task) の dict
  impl.complete(prompt, system)        → Result（道具なしの 1 回）
  impl.step(system, history, tools)    → Step（道具つきの 1 往復。agent.py が回す）
履歴（history）は送り先ごとの形のまま持つ（Anthropic の content ブロック／OpenAI の messages）。
"""
import json

from . import AIError, Result, base_url_of, cost_usd, get_account

# 拒否されたとき、サーバー側で別のモデルに回す（Claude API の server-side fallback。現行の Opus 5.5・Sonnet 5.5・Fable・Opus 5）
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
STREAM_ABOVE = 16000                     # 出力の上限がこれを超えるときはストリームで受ける（SDK の時間切れ対策）



IMG_NOTE = "[道具で開いた画像]"
IMG_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def _img_b64(f):
    import base64
    from pathlib import Path
    p = Path(f)
    return IMG_TYPES.get(p.suffix.lower(), "image/png"), base64.b64encode(p.read_bytes()).decode()


def _img_block_anthropic(f):
    mt, data = _img_b64(f)
    return {"type": "image", "source": {"type": "base64", "media_type": mt, "data": data}}


def _img_block_openai(f):
    mt, data = _img_b64(f)
    return {"type": "image_url", "image_url": {"url": f"data:{mt};base64,{data}"}}

class Step:
    """道具つきの 1 往復の結果。calls＝[{id, name, input}]。done＝道具を呼ばずに終わった"""
    def __init__(self, text, calls, done, input_tokens, output_tokens, usd, assistant_entry, stop=None):
        self.text, self.calls, self.done = text, calls, done
        self.input_tokens, self.output_tokens, self.usd = input_tokens, output_tokens, usd
        self.assistant_entry, self.stop = assistant_entry, stop


def _key(route):
    from . import account_for
    aid = route.get("account") or account_for(route.get("provider") or "openai")
    a = get_account(aid, reveal=True) if aid else None
    if not a:
        raise AIError("AI のアカウントが設定されていません（管理画面の「AI」で設定してください）")
    if not a["enabled"]:
        raise AIError(f"AI のアカウント「{a['name']}」は止めてあります")
    if not a.get("key"):
        raise AIError(f"AI のアカウント「{a['name']}」に API キーがありません")
    return a


class AnthropicAPI:
    name = "anthropic"

    def __init__(self, route):
        self.route = route
        self.acc = _key(route)
        try:
            import anthropic
        except ImportError:
            raise AIError("anthropic パッケージが入っていません（pip install anthropic）")
        self.sdk = anthropic
        self.client = anthropic.Anthropic(api_key=self.acc["key"], base_url=base_url_of(self.acc), max_retries=2)
        self.model = route.get("model")

    def _kwargs(self, system, messages, tools=None):
        kw = {"model": self.model, "max_tokens": int(self.route.get("max_tokens") or 16000), "messages": messages,
              "cache_control": {"type": "ephemeral"}}                    # 指示書と履歴の前の方をキャッシュ（同じ会話の 2 回目以降が安くなる）
        if system:
            kw["system"] = system
        if self.route.get("effort"):
            kw["output_config"] = {"effort": self.route["effort"]}
        if tools:
            kw["tools"] = tools
        return kw

    def _call(self, kw, timeout):
        c = self.client.with_options(timeout=timeout)
        use_fb = self.model in FALLBACK_MODELS and "api.anthropic.com" in (base_url_of(self.acc) or "")   # 公式の Claude API だけが受け付ける β 機能
        api = c.beta.messages if use_fb else c.messages
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if use_fb else {}
        try:
            if kw["max_tokens"] > STREAM_ABOVE:
                with api.stream(**kw, **extra) as s:
                    return s.get_final_message()
            return api.create(**kw, **extra)
        except self.sdk.AuthenticationError:
            raise AIError(f"Claude API のキーが無効です（アカウント「{self.acc['name']}」）")
        except self.sdk.PermissionDeniedError as e:
            raise AIError(f"Claude API の権限がありません: {e.message}")
        except self.sdk.NotFoundError:
            raise AIError(f"Claude API にモデル「{self.model}」がありません")
        except self.sdk.RateLimitError:
            raise AIError("Claude API の利用上限に達しました。しばらくしてからお試しください")
        except self.sdk.BadRequestError as e:
            raise AIError(f"Claude API が依頼を受け付けません: {e.message}")
        except self.sdk.APIStatusError as e:
            raise AIError(f"Claude API のエラー（{e.status_code}）: {e.message}")
        except self.sdk.APIConnectionError:
            raise AIError("Claude API につながりません（ネットワークを確かめてください）")

    def _usage(self, msg):
        u = msg.usage
        cr, cw = int(getattr(u, "cache_read_input_tokens", 0) or 0), int(getattr(u, "cache_creation_input_tokens", 0) or 0)
        inp, out = int(u.input_tokens or 0), int(u.output_tokens or 0)
        return inp + cr + cw, out, cost_usd(getattr(msg, "model", None) or self.model, inp, out, cr, cw)

    @staticmethod
    def _check_refusal(msg):
        if msg.stop_reason == "refusal":
            cat = getattr(getattr(msg, "stop_details", None), "category", None)
            raise AIError("Claude が依頼を断りました" + (f"（{cat}）" if cat else "") + "。表現を変えてもう一度お試しください")

    def complete(self, prompt, system=None, timeout=600, images=None):
        msg = self._call(self._kwargs(system, [self.user_entry(prompt, images)]), timeout)
        self._check_refusal(msg)
        text = "".join(b.text for b in msg.content if b.type == "text")
        i, o, usd = self._usage(msg)
        return Result(text, self.name, getattr(msg, "model", None) or self.model, i, o, usd, raw=msg)

    # --- 道具つき ---
    @staticmethod
    def tool_defs(tools):
        return [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in tools]

    @staticmethod
    def user_entry(text, images=None):
        if not images:
            return {"role": "user", "content": text}
        return {"role": "user", "content": [{"type": "text", "text": text}] + [_img_block_anthropic(f) for f in images]}

    def step(self, system, history, tools, timeout=600):
        msg = self._call(self._kwargs(system, history, self.tool_defs(tools)), timeout)
        self._check_refusal(msg)
        content = [b.model_dump(exclude_none=True) for b in msg.content]   # 次の依頼にそのまま返す（考えたブロックも含めて変えない）
        text = "".join(b.text for b in msg.content if b.type == "text")
        calls = [{"id": b.id, "name": b.name, "input": b.input} for b in msg.content if b.type == "tool_use"]
        i, o, usd = self._usage(msg)
        done = msg.stop_reason in ("end_turn", "stop_sequence", "max_tokens") or (not calls and msg.stop_reason != "pause_turn")
        return Step(text, calls, done, i, o, usd, {"role": "assistant", "content": content}, msg.stop_reason)

    @staticmethod
    def results_entries(results):
        """道具の結果は 1 つの user のメッセージにまとめて返す"""
        return [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": r["id"],
                                              "content": ([{"type": "text", "text": r["content"]}] + [_img_block_anthropic(f) for f in r["images"]]) if r.get("images") else r["content"],
                                              **({"is_error": True} if r.get("error") else {})} for r in results]}]


# ---------------------------------------------------------------------------
class OpenAIAPI:
    name = "openai"
    EFFORT_MAP = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}

    def __init__(self, route):
        self.route = route
        self.acc = _key(route)
        try:
            import openai
        except ImportError:
            raise AIError("openai パッケージが入っていません（pip install openai）")
        self.sdk = openai
        self.client = openai.OpenAI(api_key=self.acc["key"], base_url=base_url_of(self.acc), max_retries=2)
        self.model = route.get("model")

    def _call(self, messages, tools=None, timeout=600):
        kw = {"model": self.model, "messages": messages, "max_completion_tokens": int(self.route.get("max_tokens") or 16000)}
        if self.route.get("effort_set") and self.route.get("effort") in self.EFFORT_MAP:   # 考える量は管理者が決めたときだけ送る（考えないモデルは受け付けない）
            kw["reasoning_effort"] = self.EFFORT_MAP[self.route["effort"]]
        if tools:
            kw["tools"] = tools
        try:
            return self.client.with_options(timeout=timeout).chat.completions.create(**kw)
        except self.sdk.AuthenticationError:
            raise AIError(f"OpenAI API のキーが無効です（アカウント「{self.acc['name']}」）")
        except self.sdk.NotFoundError:
            raise AIError(f"OpenAI API にモデル「{self.model}」がありません")
        except self.sdk.RateLimitError:
            raise AIError("OpenAI API の利用上限に達しました。しばらくしてからお試しください")
        except self.sdk.BadRequestError as e:
            raise AIError(f"OpenAI API が依頼を受け付けません: {e.message}")
        except self.sdk.APIStatusError as e:
            raise AIError(f"OpenAI API のエラー（{e.status_code}）: {e.message}")
        except self.sdk.APIConnectionError:
            raise AIError("OpenAI API につながりません（ネットワークを確かめてください）")

    def _usage(self, resp):
        u = resp.usage
        i, o = (int(u.prompt_tokens or 0), int(u.completion_tokens or 0)) if u else (0, 0)
        cached = int(getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0) if u else 0   # 入力のうちキャッシュに当たった分（安い）
        return i, o, cost_usd(self.model, i - cached, o, cache_read=cached)

    def complete(self, prompt, system=None, timeout=600, images=None):
        msgs = ([{"role": "system", "content": system}] if system else []) + [self.user_entry(prompt, images)]
        resp = self._call(msgs, timeout=timeout)
        ch = resp.choices[0]
        if ch.finish_reason == "content_filter":
            raise AIError("OpenAI が依頼を断りました。表現を変えてもう一度お試しください")
        i, o, usd = self._usage(resp)
        return Result(ch.message.content or "", self.name, self.model, i, o, usd, raw=resp)

    @staticmethod
    def tool_defs(tools):
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["schema"]}} for t in tools]

    @staticmethod
    def user_entry(text, images=None):
        if not images:
            return {"role": "user", "content": text}
        return {"role": "user", "content": [{"type": "text", "text": text}] + [_img_block_openai(f) for f in images]}

    def step(self, system, history, tools, timeout=600):
        msgs = ([{"role": "system", "content": system}] if system else []) + history
        resp = self._call(msgs, self.tool_defs(tools), timeout)
        ch = resp.choices[0]
        if ch.finish_reason == "content_filter":
            raise AIError("OpenAI が依頼を断りました。表現を変えてもう一度お試しください")
        m = ch.message
        calls = []
        for tc in (m.tool_calls or []):
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_invalid_json": tc.function.arguments}
            calls.append({"id": tc.id, "name": tc.function.name, "input": args})
        entry = {"role": "assistant", "content": m.content or ""}
        if m.tool_calls:
            entry["tool_calls"] = [{"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}} for tc in m.tool_calls]
        i, o, usd = self._usage(resp)
        return Step(m.content or "", calls, not calls, i, o, usd, entry, ch.finish_reason)

    @staticmethod
    def results_entries(results):
        out = [{"role": "tool", "tool_call_id": r["id"], "content": r["content"]} for r in results]
        imgs = [f for r in results for f in (r.get("images") or [])]
        if imgs:                                                        # 道具の結果に画像は入れられない：開いた画像は続く user のメッセージで渡す
            out.append({"role": "user", "content": [{"type": "text", "text": IMG_NOTE}] + [_img_block_openai(f) for f in imgs]})
        return out
