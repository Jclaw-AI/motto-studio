"""映っていない人の声を重ねる（motto_studio/dub.py）の試験：重ねる行の見つけ方・映像用の写し・声の合わせ"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from motto_studio import dub as DUB
from motto_studio import ffmpeg_utils as FF
from motto_studio import prompts as PR


def _char(aid):
    return {"id": aid, "name_ja": aid, "images": []}


def _project():
    """声を重ねる流れの試験なので、声を重ねるモデル（Kling）の作品にする"""
    return {"slug": "t", "settings": {"video_model": "kling30"}, "assets": {"characters": [_char("kyogo"), _char("kotone")], "locations": [_char("room")], "props": []}}


VIA_CUT = {   # 「変身」ビート 6 の形：映っているのは兄だけ、妹の声はドアの外（話す人の無い「Dialogue: 「…」」）
    "n": 6, "seconds": 4.5, "characters": ["@kyogo"],
    "prompt_en": ("[Shot 1 · 0-1.2s · CU / floor level]\nOn screen: none\nInsert close-up of the gap under the door of @room.\n\n"
                  "[Shot 2 · 1.2-4.5s · CU / slight low angle]\nOn screen: @kyogo\n@kyogo turns toward the door.\n"
                  "Dialogue: 「お兄ちゃん、具合悪いの？　開けて。お願い」"),
    "dialogue": [{"char": "@kotone", "ja": "お兄ちゃん、具合悪いの？　開けて。お願い", "via": "ドアの外"}],
}


class DubLinesTest(unittest.TestCase):
    def test_offscreen_via_line_found_on_its_shot(self):
        got = DUB.dub_lines(_project(), VIA_CUT)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["shot"], 1)
        self.assertEqual((got[0]["start"], got[0]["end"]), (1.2, 4.5))

    def test_onscreen_speaker_not_dubbed(self):
        cut = {"n": 1, "seconds": 4, "characters": ["@kotone"],
               "prompt_en": "[Shot 1 · 0-4s · MCU]\nOn screen: @kotone\n@kotone speaks.\nDialogue: @kotone 「開けて」",
               "dialogue": [{"char": "@kotone", "ja": "開けて"}]}
        self.assertEqual(DUB.dub_lines(_project(), cut), [])

    def test_offscreen_speaker_without_via(self):
        cut = {"n": 2, "seconds": 4, "characters": ["@kyogo"],
               "prompt_en": "[Shot 1 · 0-4s · MCU]\nOn screen: @kyogo\n@kyogo listens.\nDialogue: @kotone 「開けて」",
               "dialogue": [{"char": "@kotone", "ja": "開けて"}]}
        got = DUB.dub_lines(_project(), cut)
        self.assertEqual([x["text"] for x in got], ["開けて"])

    def test_nobody_on_screen_not_dubbed(self):
        cut = {"n": 3, "seconds": 4, "characters": [],
               "prompt_en": "[Shot 1 · 0-4s · WS]\nOn screen: none\nThe empty room.\nDialogue: @kotone 「開けて」",
               "dialogue": [{"char": "@kotone", "ja": "開けて"}]}
        self.assertEqual(DUB.dub_lines(_project(), cut), [])

    def test_switch_off(self):
        pj = _project()
        pj["settings"]["dub_voice"] = False
        self.assertEqual(DUB.dub_lines(pj, VIA_CUT), [])
        self.assertEqual(DUB.gens(pj, VIA_CUT), 1)
        self.assertEqual(DUB.gens(_project(), VIA_CUT), 2)


class SilentCutTest(unittest.TestCase):
    def test_line_removed_from_prompt_and_dialogue(self):
        rc = DUB.silent_cut(_project(), VIA_CUT)
        self.assertNotIn("お兄ちゃん", rc["prompt_en"])
        self.assertEqual(rc["dialogue"], [])
        self.assertIn("お兄ちゃん", VIA_CUT["prompt_en"])                 # 元のビートは変えない
        self.assertEqual(len(PR.parse_shots(rc["prompt_en"], rc["seconds"])), 2)   # カットの割りはそのまま


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg が無い")
class MergeTest(unittest.TestCase):
    def _clip(self, path, hz, secs=4):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s=320x240:d={secs}",
                        "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={secs}", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path)], check=True)

    def test_voice_only_in_span(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            pic, voice, out = d / "pic.mp4", d / "voice.mp4", d / "out.mp4"
            self._clip(pic, 220)
            self._clip(voice, 1000)
            DUB.merge(pic, voice, [[1.5, 2.5]], out)
            self.assertTrue(FF.has_audio(out))
            self.assertAlmostEqual(FF.duration(out), FF.duration(pic), delta=0.1)

            def level(a, b):                                             # その区間の 1000Hz（声用の音）の大きさ
                r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(a), "-t", str(b - a), "-i", str(out), "-af", "bandpass=f=1000:w=100,volumedetect", "-f", "null", "-"],
                                   capture_output=True, text=True)
                return float(r.stderr.split("mean_volume:")[1].split("dB")[0])
            self.assertGreater(level(1.7, 2.3), level(0.2, 1.2) + 20)    # 区間の中だけ声用の音が鳴る


if __name__ == "__main__":
    unittest.main()


class VoiceCutTest(unittest.TestCase):
    """声用にだけ語り手を映す（「何もない女」ビート 6：翔だけが映るカットで、美咲の心の声が男の声になった）"""

    def _pj(self, narrator="kotone"):
        pj = _project()
        pj["settings"]["narrator"] = narrator
        return pj

    NARR = {"n": 6, "seconds": 4, "characters": ["@kyogo"],
            "prompt_en": "[Shot 1 · 0-4s · MCU]\nOn screen: @kyogo\n@kyogo looks down.\nDialogue: Narration 「信じていた」",
            "dialogue": [{"char": "ナレーション", "ja": "信じていた"}]}

    def test_unseen_narrator_added_to_voice_cut_only(self):
        rc = DUB.voice_cut(self._pj(), self.NARR)
        self.assertIn("On screen: @kotone, @kyogo", rc["prompt_en"])
        self.assertEqual(rc["characters"], ["@kotone", "@kyogo"])
        self.assertNotIn("@kotone", self.NARR["prompt_en"])               # 元のビート（見せる画）は変えない
        self.assertNotIn("@kotone", DUB.silent_cut(self._pj(), self.NARR)["prompt_en"])

    def test_seen_narrator_unchanged(self):
        cut = dict(self.NARR, characters=["@kotone"], prompt_en=self.NARR["prompt_en"].replace("@kyogo", "@kotone"))
        self.assertIs(DUB.voice_cut(self._pj(), cut), cut)

    def test_no_person_narrator_unchanged(self):                          # 語り手を決めていない作品・語りの無いビートは触らない
        self.assertIs(DUB.voice_cut(self._pj(""), self.NARR), self.NARR)
        self.assertIs(DUB.voice_cut(self._pj(), VIA_CUT), VIA_CUT)
