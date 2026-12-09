"""サムネイル：絵は OpenAI 互換の画像で作り、AI が物語の芯・使う素材・構図を決めて文を書く。
9:16・720×1280 で残し、送った文・書いたモデル・使った素材・物語の芯を記録する"""
import pathlib
import tempfile
import unittest

from PIL import Image

from tests.test_db_auth import fresh_dir

from motto_studio import generation as F  # noqa: E402
from motto_studio import openai_image as OI  # noqa: E402
from motto_studio import llm as L  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import thumbnail as TH  # noqa: E402


class _Res:
    def __init__(self, text):
        self.text = text


class Thumbnail(unittest.TestCase):
    # sent は 1 枚ごとに [背景の絵, 題名のロゴ] の順（から題名は別に作る）
    def setUp(self):
        fresh_dir()
        self._old = (P.PROJECTS_DIR, F.MODE, OI.image_ok, OI.generate_image, L.complete)
        P.PROJECTS_DIR = pathlib.Path(tempfile.mkdtemp())
        pj = P.new_project("th", "夜勤の写真", "c")
        pj["logline_ja"] = "夜勤の看護師が一枚の写真から真実に近づく"
        base = P.PROJECTS_DIR / "th"
        pj["assets"]["characters"] = [{"id": "aoi", "name_ja": "葵", "name_en": "Aoi", "description_en": "A nurse in her 20s.",
                                       "images": [{"path": "assets/characters/aoi/1.png"}], "primary": 0},
                                      {"id": "mother", "name_ja": "母", "name_en": "Mother", "description_en": "A woman in her 50s.",
                                       "images": [{"path": "assets/characters/mother/1.png"}], "primary": 0}]
        pj["assets"]["locations"] = [{"id": "ward", "name_ja": "病棟", "description_en": "A quiet hospital ward at night.",
                                      "images": [{"path": "assets/locations/ward/1.png"}], "primary": 0}]
        for rel in ("assets/characters/aoi/1.png", "assets/characters/mother/1.png", "assets/locations/ward/1.png"):
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 64), "white").save(base / rel)
        P.save(pj)
        F.MODE = "real"
        self.sent, self.asked, self.title_fails = [], [], False

        def gen(key, prompt, refs, dest_dir, aspect="16:9", report=None, **k):
            title = aspect == "3:2"                                               # 題名のロゴは横長で頼む
            k = dict(k, size=TH.TITLE_SIZE if title else None)
            self.sent.append({"key": key, "prompt": prompt, "refs": list(refs), "aspect": aspect, "size": k.get("size")})
            pathlib.Path(dest_dir).mkdir(parents=True, exist_ok=True)
            out = pathlib.Path(dest_dir) / "h3.png"
            im = Image.new("RGB", k.get("size") or (2304, 4096), "black" if k.get("size") == TH.TITLE_SIZE else "red")   # 頼んだ大きさで返す
            if k.get("size") == TH.TITLE_SIZE and not self.title_fails:          # 題名：黒い地に金の字（の代わりの四角）
                from PIL import ImageDraw
                ImageDraw.Draw(im).rectangle([400, 300, 1600, 700], fill=(250, 210, 120))
            im.save(out)
            return [out], 0.0
        OI.image_ok, OI.generate_image = (lambda: True), gen

    def tearDown(self):
        P.PROJECTS_DIR, F.MODE, OI.image_ok, OI.generate_image, L.complete = self._old

    def _writer(self, text):
        def complete(task, prompt, **k):
            self.asked.append({"task": task, "prompt": prompt, "override": k.get("override")})
            return _Res(text)
        L.complete = complete

    def _design(self, use, core="写真が母への疑いを呼ぶ", prompt=None, style="Thin white Mincho letters, restrained."):
        import json
        prompt = prompt or "A vertical 9:16 cover for a Japanese short drama. " * 8
        return json.dumps({"core": core, "use": use, "prompt": prompt, "title_style": style, "title_bg": "black"}, ensure_ascii=False), prompt.strip()

    def test_image_and_writer(self):
        raw, written = self._design(["aoi", "ward"])
        self._writer(raw)
        rec = TH.generate(P.load("th"))
        self.assertIsNone(self.asked[0]["override"])                              # 送り先とモデルは管理画面の割り当て
        self.assertIn("[aoi] person Aoi", self.asked[0]["prompt"])                    # 候補を id つきで渡す
        self.assertIn("[mother] person Mother", self.asked[0]["prompt"])
        self.assertIn("[ward] place", self.asked[0]["prompt"])
        self.assertEqual(self.sent[0]["key"], OI.PREFIX + OI.model())               # 絵は OpenAI 互換の画像
        self.assertEqual((self.sent[0]["aspect"], self.sent[0]["prompt"]), ("9:16", written))
        self.assertEqual([p.parent.name for p in self.sent[0]["refs"]], ["aoi", "ward"])  # 選んだ素材だけ・選んだ順
        self.assertEqual((rec["model"], rec["prompt"]), (OI.PREFIX + OI.model(), written))
        self.assertEqual((rec["use"], rec["core_ja"]), (["aoi", "ward"], "写真が母への疑いを呼ぶ"))
        self.assertNotIn("preset", rec)                                                  # スタイルは無くした
        self.assertIn("夜勤の写真", rec["prompt_base"])
        self.assertTrue(rec["with_title"])                                              # 題名入りが既定
        self.assertIn("「夜勤の写真」 is made as a separate title logo", rec["prompt_base"])
        self.assertEqual((rec["width"], rec["height"]), (720, 1280))                    # 9:16・720×1280

    def test_title_laid_at_fixed_band(self):
        """題名は別に作り（参照画像なし・横長）、地を抜いて高さの 64〜82% の帯に下端をそろえて重ねる"""
        self._writer(self._design(["aoi"])[0])
        rec = TH.generate(P.load("th"))
        t = self.sent[1]
        self.assertEqual((t["refs"], t["size"]), ([], TH.TITLE_SIZE))
        self.assertIn("exactly these 5 characters in this order: 夜, 勤, の, 写, 真", t["prompt"])
        self.assertNotIn("「", t["prompt"])                                               # 括弧で囲むと括弧も描いた
        self.assertIn("Thin white Mincho letters, restrained.", t["prompt"])            # 字の様子は Terra が物語から
        self.assertNotIn("夜勤の写真", self.sent[0]["prompt"])                            # 背景の絵には題名を書かない
        top, bottom = rec["title_box"]
        self.assertAlmostEqual(bottom, TH.TITLE_BAND[1], delta=0.003)
        self.assertGreaterEqual(top, TH.TITLE_BAND[0] - 0.003)
        im = Image.open(P.PROJECTS_DIR / "th" / rec["path"]).convert("RGB")
        self.assertEqual(im.getpixel((360, int(1280 * (bottom - 0.02)))), (250, 210, 120))   # 帯の中に題名の色
        self.assertTrue((P.PROJECTS_DIR / "th" / rec["title_part"]).exists())
        self.title_fails = True                                                          # 題名を作れなければ、題名の無い絵を残す
        rec2 = TH.generate(P.load("th"))
        self.assertFalse(rec2["with_title"])
        self.assertTrue(rec2["title_error"])

    def test_writer_chooses_people(self):
        """Terra が選んだ人と順番どおりに参照画像を渡す。選ばない人の画像は渡さない（渡すとその人の顔で描いた）"""
        self._writer(self._design(["mother", "aoi"])[0])
        rec = TH.generate(P.load("th"))
        self.assertEqual([p.parent.name for p in self.sent[-2]["refs"]], ["mother", "aoi"])
        self.assertEqual(rec["use"], ["mother", "aoi"])

    def test_bad_design_falls_back(self):
        """答えが JSON でない・知らない id だけ・多すぎるときは、材料の文のまま主役 1 人と主な舞台で作る"""
        for raw in ("ただの文章です " * 40,
                    self._design(["nobody"])[0],
                    self._design(["aoi", "mother", "ward", "ward2"], prompt="x" * 50)[0]):
            self._writer(raw)
            rec = TH.generate(P.load("th"))
            self.assertEqual(rec["prompt_by"], "")
            self.assertIn("文を書けませんでした", rec["prompt_error"])
            self.assertEqual(self.sent[-2]["prompt"], rec["prompt_base"])
            self.assertEqual([p.parent.name for p in self.sent[-2]["refs"]], ["aoi", "ward"])

    def test_writer_fails_sends_material(self):
        def boom(task, prompt, **k):
            raise RuntimeError("codex down")
        L.complete = boom
        rec = TH.generate(P.load("th"))
        self.assertEqual(rec["prompt_by"], "")
        self.assertIn("codex down", rec["prompt_error"])
        self.assertEqual(self.sent[0]["prompt"], rec["prompt_base"])                   # 材料の文のまま画像生成へ

    def test_title_and_episode_story(self):
        """題名を変えられ、次からも使う。作品のあらすじが空なら各話のあらすじを材料に"""
        P.update_fresh("th", lambda pj: pj.update(logline_ja="", title_ja="【試験】夜勤の写真",
                                                  episodes=[{"id": "ep1", "n": 1, "title_ja": "一", "summary_ja": "葵は古い写真を見つける"}]))
        self._writer(self._design(["aoi"])[0])
        rec = TH.generate(P.load("th"), title="夜勤の写真")
        self.assertIn("「夜勤の写真」 is made as a separate title logo", rec["prompt_base"])
        self.assertNotIn("【試験】", rec["prompt_base"])
        self.assertIn("葵は古い写真を見つける", rec["prompt_base"])
        self.assertEqual(TH.title_for(P.load("th")), "夜勤の写真")                     # 次（Motto のカバーなど）も変えた題名
        TH.generate(P.load("th"), title="【試験】夜勤の写真")                           # 作品の題名に戻したら覚えを消す
        self.assertNotIn("title_ja", P.load("th")["thumbnails"])

    def test_badge(self):
        """表紙の印：題名のすぐ上に置き、明るさで色つき／白を選ぶ。題名が分からなければ高さの 62%"""
        d = pathlib.Path(tempfile.mkdtemp())
        bd = d / "badge"
        bd.mkdir()
        for kind in ("color", "white"):
            Image.new("RGBA", (850, 158), (200, 30, 30, 255)).save(bd / f"badge_{kind}.png")
        old_dir, TH.BADGE_DIR = TH.BADGE_DIR, bd
        self.addCleanup(setattr, TH, "BADGE_DIR", old_dir)
        for color, kind in (((240, 240, 240), "color"), ((20, 20, 30), "white")):
            src, dest = d / "s.png", d / "o.png"
            Image.new("RGB", (720, 1280), color).save(src)
            k, y = TH.compose_badge(src, dest, (0.7, 0.85))
            self.assertEqual(k, kind)
            bh = round(720 * TH.BADGE_W * TH.BADGE_ICON)
            self.assertLess(y + bh, 0.7 * 1280)                               # 題名の上端より上（余白をあけて）
            self.assertEqual(Image.open(dest).size, (720, 1280))
        _k, y2 = TH.compose_badge(src, dest, None)
        self.assertLess(y2, TH.TITLE_TOP * 1280)

    def test_not_connected(self):
        OI.image_ok = lambda: False
        st = TH.gen_state(P.load("th"))
        self.assertFalse(st["ok"])
        self.assertIn("AI", st["why"])


if __name__ == "__main__":
    unittest.main()
