"""一括生成の前の確かめ（server.assist_missing）：使う送り先ごとに、使えるアカウントがあるかだけを見る"""
import unittest
from unittest import mock

from tests.test_llm import Base

from motto_studio import assist as A  # noqa: E402
from motto_studio import framework as FW  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import server as S  # noqa: E402

FW_OA = {"steps": [{"id": "A", "route": "assist.script", "model": {"provider": "openai", "model": "m"}},
                   {"id": "K", "route": "judge", "model": {"provider": "openai", "model": "m"}}]}


class AssistMissing(Base):
    def run_with(self, have, fw_def=FW_OA):
        """本物で動かす扱いにして、アカウントのある送り先を決めて assist_missing を呼ぶ"""
        with mock.patch.object(S.F, "MODE", "real"), mock.patch.object(A, "MODE", "real"), \
             mock.patch.object(FW, "get", lambda did: fw_def if did == "fw-test" else None), \
             mock.patch.object(L, "account_for", lambda p, *a, **k: "acc" if p in have else None):
            return S.assist_missing({"settings": {"framework": "fw-test"}})

    def test_only_used_provider_is_checked(self):
        self.assertEqual(self.run_with({"openai"}), [])                  # anthropic の鍵が無くても、使わないので止めない

    def test_missing_account_is_named(self):
        miss = self.run_with(set())
        self.assertEqual(miss, [L.PROVIDERS["openai"]["label"]["ja"]])
        self.assertIn("アカウント", S.assist_missing_text(miss))

    def test_mock_mode_always_ready(self):
        with mock.patch.object(S.F, "MODE", "mock"), mock.patch.object(A, "MODE", "mock"):
            self.assertEqual(S.assist_missing({"settings": {}}), [])


if __name__ == "__main__":
    unittest.main()
