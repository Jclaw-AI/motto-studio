"""素材の画像が作れなかったときの作り直し：
断られた → 原因を考えて文を直す／画像なし → 同じ文でもう一度 → 全部だめ → 試し終えた印"""
import base64
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import config as C  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import images as IM  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import openai_image as OI  # noqa: E402
from motto_studio import project as P  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
REFUSED = "OpenAI に届きません：Error code: 451 - 内容审核未通过 / Content blocked by Adobe's safety policy"   # 実際の応答の形
NO_IMAGE = "OpenAI の応答に画像がありません（data 0 件・url なし）"


class Retry(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        self._dir = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())                          # 一時フォルダに作品を作る
        pj = P.new_project("r1", "t", "c")
        P.add_asset(pj, "characters", "sara", "沙羅", "A slim seven-year-old girl with short black hair. She wears a white lace nightgown.")
        P.save(pj)
        OI.mark_ok()                                                       # 不調の記憶を空に
        self.sent, self.fixes = [], []
        self.openai = []                                                   # OpenAI の答え（順に使う。例外か "ok"）
        self.fix = lambda n: {"cause_ja": f"原因{n}", "changes_ja": f"直し{n}", "head_en": f"Plain studio photo {n}.", "subject_en": f"A seven-year-old girl, cotton sleepwear {n}"}
        self.patches = [mock.patch.object(IM, "image_engine_key", return_value="openai:gpt-image-2"),
                        mock.patch.object(IM, "_make_files", self._make),
                        mock.patch.object(IM, "rethink", self._rethink),
                        mock.patch.object(IM, "FLAKY_WAIT", 0),
                        mock.patch.object(F, "log_cost", lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR = self._dir
        OI.mark_ok()

    def _file(self, project, kind, aid):
        dest = IM._next_path(IM._asset_dir(project, kind, aid), "")
        dest.write_bytes(PNG)
        return dest

    def _make(self, project, kind, asset, prompt, gen_refs, count, report, mark):
        self.sent.append(prompt)
        r = self.openai.pop(0) if self.openai else "ok"
        if r != "ok":
            raise r
        return [self._file(project, kind, asset["id"])], "openai:gpt-image-2", [], 0.0

    def _rethink(self, project, kind, asset, prompt, error, tries, head=None, subject=None):
        self.fixes.append(error)
        return self.fix(len(self.fixes))

    def _asset(self):
        return P.find_asset(P.load("r1"), "sara")[1]

    def test_refused_is_fixed_and_retried(self):
        self.openai = [F.GenFailed(REFUSED)]
        img = IM.generate_asset(P.load("r1"), "characters", "sara")
        self.assertIsNotNone(img)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("white lace nightgown", self.sent[0])
        self.assertIn("cotton sleepwear 1", self.sent[1])                  # 直した見た目の文で送り直した
        self.assertIn("Plain studio photo 1.", self.sent[1])               # 直した頭の文
        self.assertIn("same person four times", self.sent[1])              # 並べ方は本体の型のまま
        a = self._asset()
        self.assertEqual(a["description_en"], "A slim seven-year-old girl with short black hair. She wears a white lace nightgown.")   # 素材の見た目の文は変えない
        self.assertEqual(a["gen_tries"][0]["cause_ja"], "原因1")
        self.assertEqual(a["gen_tries"][0]["kind"], "content")
        self.assertIn("直し1", img["note_ja"])
        self.assertEqual(img["prompt_en"], self.sent[1])                    # 通った文を残す

class Kind(unittest.TestCase):
    def test_failure_kind(self):
        self.assertEqual(IM.failure_kind(F.GenFailed(REFUSED)), "content")
        self.assertEqual(IM.failure_kind(F.GenBlocked("OpenAI で拒否されました：x")), "content")
        self.assertEqual(IM.failure_kind(F.GenFailed(NO_IMAGE)), "flaky")
        self.assertEqual(IM.failure_kind(F.GenFailed("OpenAI に届きません：Connection error.")), "flaky")
        self.assertEqual(IM.failure_kind(F.GenFailed("OpenAI の利用の上限に達しました：x")), "config")


class Rethink(unittest.TestCase):
    """言語モデルへの頼み方と答えの読み方（言語モデルは偽物）"""

    def setUp(self):
        self._dir = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        self.pj = P.new_project("r2", "t", "c")
        P.add_asset(self.pj, "characters", "sara", "沙羅", "A slim seven-year-old girl. She wears a white lace nightgown.")

    def tearDown(self):
        P.PROJECTS_DIR = self._dir

    def test_reads_json_and_passes_the_refusal(self):
        got = {}

        def fake(task, prompt, **k):
            got.update(task=task, prompt=prompt)
            return mock.Mock(text='考えました。\n{"cause_ja": "子どもに化粧の語", "changes_ja": "化粧の語を外した", "head_en": "Plain photo.", "subject_en": "A seven-year-old girl in cotton sleepwear."}')
        with mock.patch.object(L, "complete", fake):
            fx = IM.rethink(self.pj, "characters", P.find_asset(self.pj, "sara")[1], "PROMPT", REFUSED, [{"engine": "openai", "error": REFUSED}])
        self.assertEqual(got["task"], "image.fix")
        self.assertIn("451", got["prompt"])
        self.assertIn("white lace nightgown", got["prompt"])
        self.assertEqual(fx["subject_en"], "A seven-year-old girl in cotton sleepwear.")

    def test_unreadable_answer_gives_none(self):
        tries = [{"engine": "openai", "error": REFUSED}]
        with mock.patch.object(L, "complete", lambda *a, **k: mock.Mock(text="すみません")):
            self.assertIsNone(IM.rethink(self.pj, "characters", P.find_asset(self.pj, "sara")[1], "P", REFUSED, tries))
        self.assertIn("fix_error", tries[-1])


class OpenAIShape(unittest.TestCase):
    """画像が url で返った応答を受け取る・画像の無い応答は形を残す"""

    def setUp(self):
        fresh_dir()
        self.body = {}
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                data = json.dumps(api.body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                data = PNG * 200                                            # 1000 バイトを超える中身
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        L.save_account("openai", "img", key="sk-test-images-0002", base_url=base + "/v1")
        C.put("image.engine", "openai")
        self.base = base
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_url_is_downloaded(self):
        self.body = {"created": 0, "data": [{"url": self.base + "/img.png"}]}
        files, _ = OI.generate_image("openai:gpt-image-2", "x", [], self.tmp)
        self.assertEqual(files[0].read_bytes(), PNG * 200)

    def test_empty_answer_keeps_its_shape(self):
        self.body = {"created": 0, "data": [{"revised_prompt": "a calm girl"}]}
        with self.assertRaises(F.GenFailed) as cm:
            OI.generate_image("openai:gpt-image-2", "x", [], self.tmp)
        self.assertIn(OI.NO_IMAGE, str(cm.exception))
        self.assertIn("data 1 件・url なし", str(cm.exception))
        self.assertIn("revised_prompt: a calm girl", str(cm.exception))
        self.assertEqual(IM.failure_kind(cm.exception), "flaky")



if __name__ == "__main__":
    unittest.main()
