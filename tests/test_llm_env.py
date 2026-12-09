"""AI の送り先：API だけ（OpenAI 互換・Anthropic 互換）。base_url が空なら APIRouter。環境変数のキーは登録なしで使える"""
import os
import unittest
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import llm as L


class EnvAccounts(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_only_api_providers(self):
        self.assertEqual(set(L.PROVIDERS), {"openai", "anthropic"})
        with self.assertRaises(L.AIError):
            L.provider_impl("claude_code")

    def test_env_key_is_an_account(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env-1234", "OPENAI_BASE_URL": ""}, clear=False):
            accs = [a for a in L.list_accounts() if a.get("env")]
            self.assertEqual([a["id"] for a in accs], ["env:openai"])
            self.assertNotIn("key", accs[0])                                 # 一覧にはキーを出さない
            self.assertEqual(L.get_account("env:openai", reveal=True)["key"], "sk-env-1234")
            self.assertEqual(L.account_for("openai"), "env:openai")
            self.assertEqual(L.base_url_of(L.get_account("env:openai")), "https://apirouter.jp/v1")
            with self.assertRaises(ValueError):
                L.delete_account("env:openai")

    def test_default_route_is_openai_with_the_account(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env-1234"}):
            r = L.route("assist.chat")
            self.assertEqual((r["provider"], r["account"], r["source"]), ("openai", "env:openai", "default"))
            self.assertTrue(r["model"])

    def test_anthropic_default_base(self):
        a = L.save_account("anthropic", "a", key="sk-ant-x")
        self.assertEqual(L.base_url_of(a), "https://apirouter.jp")
        b = L.save_account("openai", "o", key="sk-x", base_url="https://api.openai.com/v1")
        self.assertEqual(L.base_url_of(b), "https://api.openai.com/v1")       # 決めた送り先はそのまま（APIRouter に固定しない）

    def test_legacy_override_falls_back_to_api(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env-1234"}):
            seen = {}

            class Impl:
                def __init__(self, route):
                    seen.update(route)

                def complete(self, prompt, system=None, timeout=600):
                    return L.Result("ok", "openai", seen.get("model"))
            with mock.patch.object(L, "provider_impl", lambda name: Impl), mock.patch("motto_studio.usage.check", lambda *a, **k: None):
                res = L.complete("judge", "hi", record=False, override={"provider": "codex", "model": "gpt-6.1-terra"})
            self.assertEqual((seen["provider"], seen["account"], res.model), ("openai", "env:openai", "gpt-6.1-terra"))


if __name__ == "__main__":
    unittest.main()
