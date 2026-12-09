"""人物の声の見本を AI で作る・語り手を人物に紐付ける。
確かめること：①設計の「語り手：名前」を読む ②語りの声・声の見本は語り手の人物のもの（語り手を決めていない作品は今までどおり）
③声の見本を作ると人物に付く（mock）・無い人物だけまとめて作る ④FW の voice.samples の形"""
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import generation as F
from motto_studio import framework as FW
from motto_studio import project as P
from motto_studio import prompts as PR
from motto_studio import voice_sample as VS
from tests.fw_fixture import BUILTIN, FID, install

MIO_VOICE = "Her voice is a soft, clear young adult female voice."


def project(narrator="三浦澪"):
    pj = FW.test_project("vs1", engine="h3")                           # 保存しない試しの作品
    pj["assets"]["characters"] = [{"id": "mio", "name_ja": "三浦澪", "description_en": "A Japanese woman.", "voice_en": MIO_VOICE},
                                  {"id": "ren", "name_ja": "真壁蓮", "description_en": "A Japanese man.", "voice_en": "His voice is low."},
                                  {"id": "extra", "name_ja": "通行人", "description_en": "A passer-by."}]
    if narrator is not None:
        pj["settings"]["narrator"] = narrator
    return pj


class NarratorTest(unittest.TestCase):
    def test_design_row(self):
        self.assertEqual(FW.design_narrator("1. 題\n2-2. 語り手：三浦澪\n3. 全話の表"), "三浦澪")
        self.assertEqual(FW.design_narrator("**語り手**：真壁蓮（主人公）"), "真壁蓮")
        self.assertEqual(FW.design_narrator("語り手：なし"), "")
        self.assertIsNone(FW.design_narrator("人物表\n三浦澪"))                  # 行の無い版は設定に触らない

    def test_narrator_asset(self):
        self.assertEqual(P.narrator_asset(project())["id"], "mio")
        self.assertEqual(P.narrator_asset(project("@ren"))["id"], "ren")
        self.assertIsNone(P.narrator_asset(project("")))
        self.assertIsNone(P.narrator_asset(project(None)))
        self.assertIsNone(P.narrator_asset(project("いない人")))

    def test_narration_line_uses_her_voice(self):
        line = PR._dialogue_flash(project(), P.NARRATOR, "あの日のことを覚えている。", {}, {}, "Japanese", "en", None)
        self.assertIn("An off-screen woman's voice says in Japanese as a voice-over, her voice is a soft, clear young adult female voice", line)
        self.assertIn("The voice-over says: {あの日のことを覚えている。}", line)
        self.assertNotIn("Mio", line)                                         # 映っていないカットでは名前を書かない（書くと本人が画面に出る）
        seen = PR._dialogue_flash(project(), P.NARRATOR, "あ。", {}, {}, "Japanese", "en", None, present_narrator=True)
        self.assertIn("own voice, heard as a voice-over", seen)
        self.assertIn("man's voice", PR._dialogue_flash(project("真壁蓮"), P.NARRATOR, "あ。", {}, {}, "Japanese", "en", None))

    def test_no_narrator_is_as_before(self):
        for pj in (project(None), project(""), project("通行人")):              # 決めていない・なし・声の説明の無い人物
            line = PR._dialogue_flash(pj, P.NARRATOR, "あ。", {}, {}, "Japanese", "en", None)
            self.assertTrue(line.startswith("An off-screen narrator says in Japanese as a voice-over"), line)
            self.assertTrue(line.endswith(": {あ。}"), line)
        self.assertEqual(PR._voice_of(project(None), P.NARRATOR), PR.NARRATOR_VOICE_EN.rstrip("."))
        self.assertEqual(PR._voice_of(project(), P.NARRATOR), MIO_VOICE.rstrip("."))

    def test_voice_refs_follow_narrator(self):
        from motto_studio import backends as BK
        pj = project()
        P.set_voice(pj, "mio", "assets/characters/mio/v.wav", "v", 8)
        P.set_voice(pj, "ren", "assets/characters/ren/v.wav", "v", 8)
        cut = {"dialogue": [{"char": P.NARRATOR, "text": "あ"}, {"char": "@ren", "text": "い"}]}
        self.assertEqual(PR.voice_refs(pj, cut, "seedance20fast"), [])                    # 声の見本を受け取らない送り先（組み込みの OpenAI Videos API の形）には送らない
        with mock.patch.object(BK, "for_endpoint", lambda ep: types.SimpleNamespace(AUDIO_REFS=True)):   # 声の見本を受け取る送り先
            self.assertEqual(PR.voice_ref_limit("seedance20fast"), (3, 15.0))          # Seedance 2.0 は 3 本・合計 15 秒まで
            self.assertIsNone(PR.voice_ref_limit("kling30"))
            self.assertEqual([a["id"] for a, _ in PR.voice_refs(pj, cut, "seedance20fast")], ["mio"])   # 語りは語り手の人物の見本。合計 15 秒を超える ren は入らない
            pj["settings"]["narrator"] = ""
            self.assertEqual([a["id"] for a, _ in PR.voice_refs(pj, cut, "seedance20fast")], ["ren"])
            pj["settings"]["narrator"] = "三浦澪"
            P.set_voice(pj, "ren", "assets/characters/ren/v.wav", "v", 5)
            self.assertEqual([a["id"] for a, _ in PR.voice_refs(pj, cut, "seedance20fast")], ["mio", "ren"])


class FrameworkVoiceTest(unittest.TestCase):
    def test_check_and_flag(self):
        install(self, builtin=True)
        d = FW.get(FW.default_for("short")["id"])
        base = {k: v for k, v in d.items() if k != "templates"}
        self.assertFalse([b for b in FW.check({**base, "voice": {"samples": True}}, d["templates"]) if "voice" in b])
        self.assertTrue([b for b in FW.check({**base, "voice": {"samples": "yes"}}, d["templates"]) if "voice" in b])
        self.assertTrue([b for b in FW.check({**base, "voice": {"model": "x"}}, d["templates"]) if "voice" in b])
        pj = project()
        pj["settings"]["framework"] = FID
        self.assertFalse(FW.voice_samples(pj))                                # voice を書かない版は作らない
        pj["settings"]["framework"] = BUILTIN
        self.assertTrue(FW.voice_samples(pj))                                 # voice.samples: true の版


class GenerateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old, self._mode = P.PROJECTS_DIR, F.MODE
        P.PROJECTS_DIR = Path(self.tmp.name)
        F.MODE = "mock"
        pj = P.new_project("vs1", "t", "x")
        pj["assets"]["characters"] = project()["assets"]["characters"]
        P.save(pj)

    def tearDown(self):
        P.PROJECTS_DIR, F.MODE = self._old, self._mode
        self.tmp.cleanup()

    def test_generate_attaches_to_character(self):
        a = VS.generate(P.load("vs1"), "@mio")
        v = P.find_asset(P.load("vs1"), "mio")[1]["voice"]
        self.assertEqual(a["voice"]["path"], v["path"])
        self.assertTrue((P.PROJECTS_DIR / "vs1" / v["path"]).is_file())
        self.assertEqual(v["source"], "ai")
        self.assertIn("soft, clear young adult female voice", v["instruct"])
        lo, hi = P.VOICE_SECONDS
        self.assertTrue(lo <= v["seconds"] <= hi)
        with self.assertRaises(F.GenFailed):
            VS.generate(P.load("vs1"), "extra")                               # 声の説明が無い人物は作れない

    def test_generate_missing_only(self):
        VS.generate(P.load("vs1"), "mio")
        pj = P.load("vs1")
        self.assertEqual(VS.missing(pj), ["ren"])                             # 見本のある人・声の説明の無い人は入らない
        self.assertEqual(VS.missing(pj, ["mio", "extra"]), [])
        self.assertEqual(VS.generate_missing(pj), {"made": ["ren"], "failed": {}})
        self.assertEqual(VS.missing(P.load("vs1")), [])


if __name__ == "__main__":
    unittest.main()


class InstructWho(unittest.TestCase):
    def test_gender_and_age_lead(self):                    # 声の説明の先頭に年齢と性別（無いと低い女性の声が男性になる）
        from motto_studio import voice_sample as VS
        a = {"description_en": "Mio is a 31-year-old Japanese woman of medium height.", "voice_en": "Her low mezzo voice has a husky timbre."}
        self.assertTrue(VS.instruct_of(a).startswith("The voice of a 31-year-old Japanese woman, clearly a female voice. Her low mezzo"))
        self.assertTrue(VS.instruct_of({"voice_en": "His low baritone is dark."}).startswith("The voice of a Japanese man, clearly a male voice."))
        g = {"description_en": "Three students: a 20-year-old woman and a man.", "voice_en": "Their voices are clear."}
        self.assertTrue(VS.instruct_of(g).startswith("Their voices"))
        self.assertEqual(VS.instruct_of({"voice_en": ""}), "")

