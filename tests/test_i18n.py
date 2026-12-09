"""画面の文と、AI アシストの返事の言語"""
import pathlib
import tempfile
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import assist as A  # noqa: E402
from motto_studio import project as P  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Locales(unittest.TestCase):
    """画面の文は locales/ui.ja.json だけを直す。作ったファイル（static/v2/locales.js）が古くないか"""

    def test_generated_file_is_current(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("i18n_build", ROOT / "tools" / "i18n_build.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.OUT.read_text(encoding="utf-8"), m.build(), "locales.js が古い（python tools/i18n_build.py）")


class AssistLanguage(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._old = (P.PROJECTS_DIR, A.MODE)
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        A.set_mode("mock")
        P.new_project("langtest", "t", "c")

    def tearDown(self):
        P.PROJECTS_DIR, mode = self._old
        A.set_mode(mode)

    def _prompt_for(self, **kw):
        seen = {}
        orig = A._mock_turn
        A._mock_turn = lambda run, prompt: seen.setdefault("prompt", prompt)
        try:
            run = A.send("langtest", "こんにちは", **kw)
            run.thread.join(10)
        finally:
            A._mock_turn = orig
        return seen["prompt"], run

    def test_language_note_follows_user_or_header(self):
        p, run = self._prompt_for(user={"id": "u", "name": "U", "lang": "en"})
        self.assertIn("English", p)
        self.assertEqual(run.lang, "en")
        p, _ = self._prompt_for(user={"id": "u", "name": "U"}, lang="zh")
        self.assertIn("简体中文", p)
        p, _ = self._prompt_for(user={"id": "u", "name": "U", "lang": "ja"})
        self.assertNotIn("返事の言語", p)
        self.assertTrue(p.endswith("こんにちは"))


if __name__ == "__main__":
    unittest.main()
