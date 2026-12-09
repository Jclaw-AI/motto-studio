"""フレームワークの Kling 用の依頼文と、Kling に送る文"""
import tempfile
import unittest

from motto_studio import framework as FW  # noqa: E402
from motto_studio import models as M  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import prompts as PR  # noqa: E402
from tests.fw_fixture import BUILTIN  # noqa: E402


class FrameworkKling(unittest.TestCase):
    def test_engine_for(self):
        """動画生成モデルの書き方（style）で選ぶ：kling は kling、seedance・wan は seedance。無い・知らないモデルは既定のモデルの書き方"""
        self.assertEqual(FW.engine_for({"studio": "short", "video_model": "kling30"}), "kling")
        self.assertEqual(FW.engine_for({"studio": "short", "video_model": "seedance20fast"}), "seedance")
        self.assertEqual(FW.engine_for({"studio": "short", "video_model": "wan27"}), "seedance")    # Wan は Seedance 用の依頼文
        default = FW.engine_for({"video_model": M.default_video_model_key()})
        self.assertIn(default, ("kling", "seedance"))
        self.assertEqual(FW.engine_for({}), default)                                              # 設定なし
        self.assertEqual(FW.engine_for({"studio": "short", "video_model": "h3office"}), default)  # 消えたモデルの名前

    def test_spine_has_kling_templates(self):
        """Spine は Kling を選べ、Kling の作品ではビート表・生成プロンプト・点検が Kling 用、ほかの段は共通"""
        f = next(x for x in FW.list_frameworks() if x["id"] == BUILTIN)                        # 固めた版
        self.assertIn("kling", f["engines"])
        d = FW.get(BUILTIN)
        pj = FW.test_project("kling_t", engine="kling")                                         # Kling の試しの作品
        for s in d["steps"]:
            t = FW.template_for(d, s, pj)
            if s["id"] in ("V1", "V2", "QF"):
                self.assertIn("Kling", t.splitlines()[0], s["id"])                               # Kling 用
                self.assertEqual(t, d["templates"][s["id"] + ".kling"], s["id"])
            else:
                self.assertEqual(t, d["templates"][s["id"]], s["id"])                            # 共通

    def test_framework_without_kling_not_for_kling(self):
        """Kling 用の依頼文の無い版（DramaSkills）は Kling では選べない（作品を作るときの判定と同じ）"""
        f = next(x for x in FW.list_frameworks() if x["id"] == "drama-skills_v1.6")
        self.assertNotIn("kling", f["engines"])

    def test_dry_run_kling(self):
        """適合試験：試しの答えを Kling の作品で全部の段に流して止まらない"""
        j, tpls = FW._read_dir(FW.ROOT / BUILTIN)
        FW.dry_run(j, tpls, "kling")


class KlingPrompt(unittest.TestCase):
    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())                    # 作品は使い捨てのフォルダに作る（開発の projects/ に残さない）

    def tearDown(self):
        P.PROJECTS_DIR = self._old

    def _project(self, prompt_en, dialogue=None):
        pj = P.new_project(f"kling_send{len(list(P.PROJECTS_DIR.iterdir()))}", "試し", "")   # 1 つの試験で 2 つ作ることがあるので名前を分ける
        pj["settings"]["video_model"] = "kling30"
        pj["assets"]["characters"] = [{"id": "misaki", "name_ja": "美咲", "name_en": "Misaki", "images": [], "selected": None},
                                      {"id": "ken", "name_ja": "健", "name_en": "Ken", "images": [], "selected": None}]
        cut = P.new_cut(pj)
        cut.update({"seconds": 6, "characters": ["@misaki", "@ken"], "dialogue": dialogue or [], "prompt_en": prompt_en})
        pj["cuts"] = [cut]
        return pj, cut

    def _send(self, pj, cut, key="kling30"):
        return PR.render_video(pj, cut, M.VIDEO_MODELS[key])[0]

    def test_one_shot_beat_says_no_cuts(self):
        """1 カットのビートは「切らない」（Kling は時間の区切りが無いと勝手に切る）。複数カットは時間の見出しだけ"""
        pj, cut = self._project("[Shot 1 · 0-6s · medium shot / eye level · wait]\nOn screen: @misaki\n@misaki looks at the door. Mouths stay closed.\n")
        self.assertIn("One continuous shot with no cuts.", self._send(pj, cut))
        pj, cut = self._project("[Shot 1 · 0-3s · medium shot / eye level · a]\nOn screen: @misaki\n@misaki looks up.\n"
                                "[Shot 2 · 3-6s · close-up / eye level · b]\nOn screen: @ken\n@ken nods.\n")
        p = self._send(pj, cut)
        self.assertNotIn("One continuous shot", p)
        self.assertIn("Shot 1 (0-3s):", p)
        self.assertIn("Shot 2 (3-6s):", p)

    def test_dialogue_quoted_and_one_speaker(self):
        """セリフは日本語のまま引用符、会話は一人ずつ（Kling 公式）"""
        pj, cut = self._project("[Shot 1 · 0-6s · medium shot / eye level · greet]\nOn screen: @misaki, @ken\n@misaki turns to @ken.\nDialogue: @misaki 「ただいま」\n",
                                [{"char": "@misaki", "ja": "ただいま"}])
        p = self._send(pj, cut)
        self.assertRegex(p, r'says in Japanese: "[^"]+"')
        self.assertNotRegex(p, r"says in Japanese \{")
        self.assertIn("the others remain silent", p)

    def test_constraints_few_negatives(self):
        """末尾の決まり文句の否定は字幕と BGM だけ。Seedance は今までどおり"""
        pj, cut = self._project("[Shot 1 · 0-6s · medium shot / eye level · wait]\nOn screen: @misaki\n@misaki looks at the door. Mouths stay closed.\n")
        p = self._send(pj, cut)
        self.assertIn("No subtitles, no background music", p)
        for neg in ("Do not generate a logo", "are prohibited", "no distorted limbs", "No dialogue in this shot", PR.SD_FLASH_CONSTRAINTS):
            self.assertNotIn(neg, p)
        pj["settings"]["video_model"] = "seedance20fast"
        self.assertIn(PR.SD_FLASH_CONSTRAINTS, self._send(pj, cut, "seedance20fast"))   # Seedance は今までどおり決まり文句を付ける


if __name__ == "__main__":
    unittest.main()
