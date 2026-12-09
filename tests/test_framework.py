"""フレームワーク（settings.framework）：設計で話を並べ → 話ごとにフレームワークの段 → ビートと生成プロンプト → 素材の画像へ"""
import tempfile
import json
import re
import os
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW
from motto_studio import project as P
from motto_studio import server as S
from tests.fw_fixture import FID, fixture, install

NOVEL = "題\n\n第一章　はじまり\n　一章の本文。\n\n第二章　つづき\n　二章の本文。\n\n第十一章　おわり\n　十一章の本文。\n"


class Parsers(unittest.TestCase):
    def test_chapters_and_design(self):
        chs = FW.novel_chapters(NOVEL)
        self.assertEqual(sorted(chs), [1, 2, 11])
        design = "| 話・題 | 原作の使う所 | つかみ |\n|---|---|---|\n| **1　始まり** | 第1章／第11章の先出し | x |\n| **2　次** | 第2・11章 | y |\n"
        self.assertEqual(FW.design_chapters(design, 1), [1, 11])
        self.assertEqual(FW.design_chapters(design, 2), [2, 11])
        body, note = FW.novel_for_episode(NOVEL, design, 1)
        self.assertIn("一章の本文", body)
        self.assertIn("十一章の本文", body)
        self.assertNotIn("二章の本文", body)
        self.assertIn("第1章・第11章", note)
        eps = FW.design_episodes(design)
        self.assertEqual([(e["n"], e["title"]) for e in eps], [(1, "始まり"), (2, "次")])
        self.assertEqual(FW.novel_for_episode("見出しの無い原作", design, 1)[0], "見出しの無い原作")   # 章が読めなければ全文

    def test_design_in_headings(self):
        """表でなく見出しと箇条書きで返った全話も読む（今月今夜_原作の答えの抜き書き）"""
        design = ("## 2. 人物表\n\n| 名前 | 年齢 |\n|---|---|\n| **真壁蓮** | 25歳 |\n\n---\n\n## 3. 全話構成（全20話）\n\n"
                  "### 第1話「300万円の指輪」\n- **原作**：第1章\n- **つかみ**：蓮が拳を握る顔\n- **山場**：対比\n- **反転**：恥をかく\n- **引き**：顔のアップ\n- **舞台/人物**：堀口家\n\n"
                  "### 第2話「十年の約束」\n- **原作**：第2・11章\n- **つかみ**：崩れ落ちる\n\n"
                  "### 第20話「今月今夜」（最終話）\n- **原作**：第11章後半\n- **つかみ**：開所\n\n---\n\nこれで設計は以上です。")
        eps = FW.design_episodes(design)
        self.assertEqual([(e["n"], e["title"]) for e in eps], [(1, "300万円の指輪"), (2, "十年の約束"), (20, "今月今夜")])
        self.assertIn("つかみ：蓮が拳を握る顔", eps[0]["summary"])
        self.assertEqual(FW.design_chapters(design, 1), [1])
        self.assertEqual(FW.design_chapters(design, 2), [2, 11])
        self.assertEqual(FW.design_chapters(design, 20), [11])
        self.assertIn("二章の本文", FW.novel_for_episode(NOVEL, design, 2)[0])

    def test_starts(self):
        """章の見出しの無い原作：設計に写した始まりの文で、その話の部分だけを渡す（先出しも）"""
        novel = "出会いの朝、僕は店に入った。\n店の話。\n雨の夜、彼女が言った。\n雨の話。\n十一月のある日、僕は物置に隠れた。\nホテルの話。\n"
        design = ("| 話・題 | 原作の使う所 | つかみ |\n|---|---|---|\n"
                  "| 第1話 出会い | 始まり「出会いの朝、僕は店に入った。」／先出し「十一月のある日、僕は物置に隠れた」 | x |\n"
                  "| 第2話 雨 | 始まり：「雨の夜、彼女が言った…」 | y |\n"
                  "| 第3話 尾行 | 始まり「十一月のある日、僕は物置にこもった」 | z |\n")   # 第3話は末尾を言い換え（前の 12 字で見つける）
        b1, n1 = FW.novel_for_episode(novel, design, 1)
        self.assertIn("店の話", b1)
        self.assertNotIn("雨の話", b1)                                 # 次の話の始まりの手前まで
        self.assertIn("ホテルの話", b1)                                # 先出しの場面も届く
        self.assertIn("この話の部分", n1)
        b2, _ = FW.novel_for_episode(novel, design, 2)
        self.assertIn("雨の話", b2)
        self.assertNotIn("店の話", b2)
        self.assertNotIn("ホテルの話", b2)
        self.assertIn("ホテルの話", FW.novel_for_episode(novel, design, 3)[0])   # 最後の話は原作の終わりまで
        bad = design.replace("雨の夜、彼女が言った…", "まったく無い文です")
        b, note = FW.novel_for_episode(novel, bad, 2)
        self.assertEqual(b, novel)                                     # 見つからなければ全文（止めない）
        self.assertIn("始まりの文が原作に見つからない", note)
        self.assertIsNone(FW.novel_by_starts(novel, "| 話・題 | 原作の使う所 |\n|---|---|\n| 第1話 x | 出会いのくだり |\n", 1))   # 始まりを書かない版（前の版）は今までどおり
        talk = "「ちわっす」\n朝の話。\n「ちわっす」\n夜の話。\n"            # 始まりがセリフ（括弧が二重）で、同じセリフが 2 度出る（痴人の愛の第15話）
        d2 = ("| 話・題 | 原作の使う所 |\n|---|---|\n| 第1話 朝 | 始まり「「ちわっす」」 |\n| 第2話 夜 | 始まり「「ちわっす」」 |\n")
        self.assertIn("朝の話", FW.novel_for_episode(talk, d2, 1)[0])
        self.assertNotIn("夜の話", FW.novel_for_episode(talk, d2, 1)[0])
        self.assertIn("夜の話", FW.novel_for_episode(talk, d2, 2)[0])    # 前の話の始まりより後ろから探す
        self.assertNotIn("朝の話", FW.novel_for_episode(talk, d2, 2)[0])

    def test_switch_framework_redoes_unmade_episodes(self):
        """フレームワークを変えると、まだビートの無い話だけ段の進み具合と失敗を消す（新しい版の脚本の段から書き直す）。ビートのある話と全話の設計はそのまま"""
        pj = FW.test_project("sw1")
        pj["cuts"] = [{"n": 1, "episode": "ep1"}]
        pj["framework"] = {"series_done": True, "series": {"done": ["A"]}, "errors": {"ep3:V1": "長さ", "ep1:V2": "x"},
                           "eps": {"ep1": {"done": ["S", "V1"]}, "ep3": {"done": ["S", "K", "B", "C", "R", "X"], "scenes": {"1": {"location": ["a", "b"]}}}}}
        P.update_fields(pj, {"settings": {"assist_auto": True}})                                 # 版を変えない保存では消さない
        self.assertIn("ep3", pj["framework"]["eps"])
        P.update_fields(pj, {"settings": {"framework": "spine-terra_v9.3"}})
        self.assertNotIn("ep3", pj["framework"]["eps"])
        self.assertNotIn("ep3:V1", pj["framework"]["errors"])
        self.assertEqual(pj["framework"]["eps"]["ep1"]["done"], ["S", "V1"])                     # ビートのある話はそのまま
        self.assertIn("ep1:V2", pj["framework"]["errors"])
        self.assertEqual(pj["framework"]["series"]["done"], ["A"])

    def test_assets_scene_location_must_be_one(self):
        """場面の舞台が 2 つの一覧の答えは取り込まず、その段の失敗にする（真珠夫人 第 3 話：ビート表の取り込みで 'list' object has no attribute 'strip' になって止まった）"""
        pj = FW.test_project("loc1")
        ep = pj["episodes"][0]
        bad = {"locations": [{"id": "reception", "name_ja": "応接室"}, {"id": "entrance", "name_ja": "玄関"}],
               "scenes": [{"n": 1, "location": ["reception", "entrance"], "cast": []}, {"n": 2, "location": "reception", "cast": []}]}
        with self.assertRaisesRegex(ValueError, "場面 1 の舞台が 1 つの id ではありません"):
            FW.apply_assets(pj, ep, bad)
        self.assertFalse(P.find_asset(pj, "reception"))                                          # 失敗した答えの素材は足さない
        FW.apply_assets(pj, ep, {**bad, "scenes": [{"n": 1, "location": "reception", "cast": []}]})
        self.assertTrue(P.find_asset(pj, "reception"))

    def test_beats_as_answered(self):
        """本物の答えの揺れ（今月今夜_原作）：「### ビート1｜」の空白なし・短い名前の話す人・句点で分けたセリフの続き・「（顔）」だけの行"""
        pj = FW.test_project("b1")                                     # 保存しない試しの作品（作品のフォルダに残さない）
        pj["settings"]["length_free"] = True                          # 2 ビートだけなので 1 話の長さの帯は見ない
        ep = pj["episodes"][0]
        FW.apply_assets(pj, ep, FW._json_of('前置き [0-1] の説明\n```json\n{"characters": [{"id": "ren", "name_ja": "真壁蓮"}, {"id": "kurose", "name_ja": "黒瀬隼人"}],'
                                            ' "scenes": [{"n": 1, "location": "", "cast": ["ren", "kurose"]}]}\n```'))
        v1 = ("## 1 浜辺｜夜\n### ビート1｜5.0秒\n- カット1｜0-2.5秒｜寄り・目の高さ・固定｜映る：真壁蓮｜指輪を見せる\n  指輪が光る。\n"
              "- カット2｜2.5-5.0秒｜胸から上・目の高さ・固定｜映る：真壁蓮｜悲しみを伝える\n  （蓮の顔）\n\n"
              "### ビート 1-02｜6.2秒\n- カット1｜0-3.0秒｜胸から上｜映る：黒瀬隼人｜余裕\n  黒瀬「ああ、心配しなくていい。」\n"
              "- カット2｜3.0-6.2秒｜胸から上｜映る：黒瀬隼人｜優位\n  うちから仕事は切らさないよ」\n")
        FW.apply_beats(pj, ep, v1)
        lines = ep["scenes"][0]["lines"]
        self.assertEqual([(x["kind"], x.get("char"), x["text"]) for x in lines],
                         [("action", None, "指輪が光る。"), ("action", None, "悲しみを伝える"),
                          ("line", "黒瀬隼人", "ああ、心配しなくていい。"), ("line", "黒瀬隼人", "うちから仕事は切らさないよ")])
        self.assertEqual(len([c for c in pj["cuts"] if c.get("episode") == ep["id"]]), 2)

    def test_json_of_outer_only(self):
        """壊れた・分かれた・切れた答えは中の一部を読まずに失敗（たけくらべ・真珠夫人：人物 0 人のまま人物の表の段が済んだ）"""
        whole = '{"characters": [{"id": "mio", "name_ja": "佐倉美緒", "looks": [{"look": "yukata", "name_ja": "浴衣"}]}], "scenes": [{"n": 1}]}'
        broken = whole.replace('"浴衣"', '"浴衣 "SUMMER" 柄"')          # 文の中の引用符で壊れた JSON
        tail = whole[whole.index('"looks"'):]                         # 長い答えの後半だけ（メッセージが分かれた）
        cut = whole[:whole.index('"scenes"')]                         # 途中で切れた答え
        for bad in (broken, tail, cut):
            with self.assertRaises(ValueError):
                FW._json_of(bad)
        self.assertEqual(FW._json_of("前置き {N} と [0-1]\n```json\n" + whole + "\n```")["scenes"], [{"n": 1}])   # 前置きの括弧は今までどおり飛ばす
        self.assertEqual(FW._json_of('前置き [0-1]\n[{"id": "a"}]', "[")[0]["id"], "a")
        self.assertEqual(FW._json_of('{"bgm": {"a": 1}}\n\n## 次の表 {x}')["bgm"], {"a": 1})   # 後ろに続く文があっても読む
        comma = ('{\n  "characters": [{"id": "riko", "name_ja": "大鷹莉子", "looks": []}],\n  "locations": [\n    {\n      "id": "living",\n'
                 '      "image_prompt_en": "The image is a room. There is no writing anywhere.",\n    },\n    {"id": "station", "image_prompt_en": "The sign reads “小田原駅”.",\n    }\n  ],\n'
                 '  "props": [],\n  "scenes": [{"n": 1, "location": "living", "cast": ["riko"],}]\n}')   # 実際に返った形：最後の項目のあとの余分な「,」
        got = FW._json_of(comma)
        self.assertEqual([c["name_ja"] for c in got["characters"]], ["大鷹莉子"])
        self.assertEqual([x["id"] for x in got["locations"]], ["living", "station"])
        self.assertEqual(got["scenes"][0]["cast"], ["riko"])

    def test_framework_listed(self):
        install(self, alias="spinefix_1")
        d = FW.get("spinefix_1")                                       # 古い名前は固めた版 v6.0 につながる
        self.assertEqual(d["title"], "SpineFixture v6.0 [GPT-6.2 Sol]")
        self.assertEqual(FW._title({"name": "Spine", "tool": "GPT-6.2 Sol", "version": "4.1"}), "Spine v4.1 [GPT-6.2 Sol]")   # 名前 ＋ 版 ＋ [使う AI ツール]
        self.assertEqual(FW._title({"name": "GPT-6.1 Sol", "version": "3"}), "GPT-6.1 Sol v3.0")   # tool の無い古い版は名前 ＋ 版
        ids = [x["id"] for x in FW.list_frameworks()]
        self.assertIn(FID, ids)
        self.assertNotIn("spinefix_1", ids)                                     # 古い名前は選ぶ欄に出さない
        self.assertIn("{IDS}", d["templates"]["V2"])


class Pack(unittest.TestCase):
    """作業用を版のパッケージに固める：段が変わる＝大、依頼文だけ＝小、変わらなければ固めない、上書きしない"""
    def setUp(self):
        import json
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.p = [mock.patch.object(FW, "ROOT", root / "frameworks"), mock.patch.object(FW, "DRAFTS", root / "frameworks_draft")]
        for x in self.p:
            x.start()
        self.draft = root / "frameworks_draft" / "fw"
        self.draft.mkdir(parents=True)
        self.json = json
        self.steps = [{"id": "A", "name": "設計", "scope": "series", "output": "episodes", "route": "assist.script", "inputs": [{"label": "原作", "from": "novel"}]},
                      {"id": "B", "name": "脚本", "route": "assist.script", "inputs": [{"label": "設計", "from": "A"}]},
                      {"id": "T", "name": "表", "output": "assets", "route": "assist.script", "inputs": [{"label": "脚本", "from": "B"}]},      # 固めるには必須の受け口（話の並び・素材の表・ビート表・演技の欄・生成プロンプト）が要る
                      {"id": "W", "name": "ビート表", "output": "beats", "route": "assist.script", "inputs": [{"label": "脚本", "from": "B"}]},
                      {"id": "F", "name": "演技の欄", "output": "acting", "route": "assist.script", "inputs": []},
                      {"id": "P", "name": "生成プロンプト", "output": "prompts", "route": "assist.script", "inputs": [{"label": "ビート表", "from": "W"}]}]
        self.write(self.steps, {"A": "設計して", "B": "書いて", "T": "表にして", "W": "割って", "F": "欄を付けて", "P": "書き出して"})

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def write(self, steps, tpls):
        (self.draft / "framework.json").write_text(self.json.dumps({"spec": 1, "name": "FW", "engine": "h3", "steps": steps}, ensure_ascii=False), encoding="utf-8")
        for k, v in tpls.items():
            (self.draft / f"{k}.md").write_text(v, encoding="utf-8")

    def test_versions(self):
        r = FW.pack("fw", version="3.0")
        self.assertEqual((r["id"], r["level"]), ("fw_v3.0", "first"))
        with self.assertRaises(ValueError):                            # 変わっていなければ固めない
            FW.pack("fw")
        self.write(self.steps, {"B": "もっと書いて"})                    # 依頼文だけ＝小
        r = FW.pack("fw")
        self.assertEqual((r["version"], r["level"], r["changes"]), ("3.1", "minor", ["段 B の依頼文を変えた"]))
        self.write(self.steps + [{"id": "C", "name": "直し", "route": "assist.script", "inputs": [{"label": "脚本", "from": "B"}]}], {"C": "直して"})
        r = FW.pack("fw")                                              # 段を足した＝大
        self.assertEqual((r["version"], r["level"]), ("4.0", "major"))
        self.assertIn("段 C を足した", r["changes"])
        self.assertEqual([x["title"] for x in FW.list_frameworks()], ["FW v4.0", "FW v3.1", "FW v3.0"])
        self.assertEqual(FW.get("fw_v3.1")["templates"]["B"], "もっと書いて")   # 古い版は中身が残る
        with self.assertRaises(ValueError):                            # 前の版より古い番号にはしない
            FW.pack("fw", version="3.5")

    def test_engine_variants(self):
        """動画生成モデルで依頼文を分ける段：モデル別の依頼文を足すのは大きい変更、作品のモデルで選ぶ"""
        FW.pack("fw", version="3.0")
        steps = [dict(self.steps[0]), dict(self.steps[1], variants=["kling"])] + self.steps[2:]
        (self.draft / "framework.json").write_text(self.json.dumps({"spec": 1, "name": "FW", "engines": ["h3", "kling"], "steps": steps}, ensure_ascii=False), encoding="utf-8")
        (self.draft / "B.kling.md").write_text("Kling で書いて", encoding="utf-8")
        r = FW.pack("fw")
        self.assertEqual(r["version"], "4.0")
        self.assertIn("段 B の kling 用の依頼文を足した", r["changes"])
        d = FW.get("fw_v4.0")
        self.assertEqual(d["engines"], ["h3", "kling"])
        self.assertEqual(next(x for x in FW.list_frameworks() if x["id"] == "fw_v4.0")["engines"], ["h3", "kling"])
        step = d["steps"][1]
        self.assertEqual(FW.template_for(d, step, {"settings": {"studio": "short", "video_model": "kling30"}}), "Kling で書いて")
        self.assertEqual(FW.template_for(d, step, {"settings": {"studio": "short", "video_model": "seedance20fast"}}), "書いて")   # seedance 用が無ければ共通
        self.assertEqual(FW.template_for(d, d["steps"][0], {"settings": {"studio": "short", "video_model": "kling30"}}), "設計して")   # モデル別が無い段は共通

    def test_diff_and_draft_from(self):
        self.assertEqual((FW.pack_diff("fw")["level"], FW.pack_diff("fw")["version"]), ("first", "1.0"))
        FW.pack("fw")
        self.assertEqual(FW.pack_diff("fw")["level"], "same")              # 画面の確かめと pack は同じ判定
        self.write(self.steps, {"A": "もっと設計して"})
        self.assertEqual({k: FW.pack_diff("fw")[k] for k in ("level", "version", "changes")}, {"level": "minor", "version": "1.1", "changes": ["段 A の依頼文を変えた"]})
        FW.draft_from("fw_v1.0", "fw2")                                    # 固めた版から新しい作業用
        self.assertEqual((FW.DRAFTS / "fw2" / "A.md").read_text(encoding="utf-8"), "設計して")
        self.assertEqual([d["id"] for d in FW.list_drafts()], ["fw", "fw2"])
        with self.assertRaises(ValueError):                                # 同じ名前・版の印の付いた名前は作らない
            FW.draft_from("fw_v1.0", "fw2")
        with self.assertRaises(ValueError):
            FW.draft_from("fw_v1.0", "fw_v9")

    def test_step_model_is_a_minor_change_and_every_step_uses_it(self):
        FW.pack("fw")
        M = {"provider": "anthropic", "model": "claude-sonnet-5-5", "effort": "medium"}
        self.write([dict(st, model=M) for st in self.steps], {})
        df = FW.pack_diff("fw")
        self.assertEqual((df["level"], df["version"]), ("minor", "1.1"))  # 段のモデルだけ＝小
        self.assertIn("段 A のモデルを claude-sonnet-5-5・medium にした", df["changes"])
        d = FW.get(FW.pack("fw")["id"])
        from motto_studio import assist as AS
        from motto_studio import llm as L
        seen = []
        with mock.patch.object(AS, "MODE", "real"), mock.patch.dict(os.environ, {"MOTTO_ASSIST_MODE": ""}), \
                mock.patch.object(L, "complete", side_effect=lambda route, prompt, **kw: seen.append((route, kw.get("override"))) or mock.Mock(text="")):
            FW._call({"slug": "x"}, d["steps"][0], "依頼")              # 脚本の段も段のモデルで（割り当てより優先）
        self.assertEqual(seen, [(d["steps"][0].get("route") or "assist.script", M)])


class TestProject(unittest.TestCase):
    def test_steps_without_project(self):
        """作品を作らずに、試しの作品で全段の送る文を組んで答えを取り込める（FWF の試験）"""
        d = fixture()
        pj, outs, ep = FW.test_project(), {}, None
        pj["settings"]["length_free"] = True                           # 偽の答えは短い（1 話の長さの帯は test_episode_total_in_band で見る）
        for st in d["steps"]:
            if st.get("scope") == "version":                           # 版ごとの段（審査・点検）は動画ができてから
                continue
            if st.get("scope") != "series":
                ep = next(e for e in pj["episodes"] if e["n"] == 1)
            prompt, _ = FW.build_prompt(pj, d, st, ep if st.get("scope") != "series" else None, outputs=outs, novel_text=NOVEL)
            outs[st["id"]] = FW.mock_answer(st["id"], prompt)
            FW.apply_step(pj, st["id"], ep and ep["id"] if st.get("scope") != "series" else None, outs[st["id"]])
            if st["id"] == "V2":
                self.assertIn("@taro", prompt)                             # {IDS} は X の結果から
        self.assertTrue(all(c.get("prompt_en") for c in pj["cuts"]))
        self.assertFalse((P.PROJECTS_DIR / pj["slug"]).exists())          # 保存しない


class EpisodeLength(unittest.TestCase):
    def test_episode_total_in_band(self):
        """ビート表の 1 話の合計が長さの帯（2 分 30 秒の作品は 156〜172 秒）の外なら取り込まず、やり直しの依頼文に付ける（を FW の作品にも）"""
        pj = FW.test_project()
        ep = pj["episodes"][0]
        beat = ("### ビート {k}｜10秒\n- カット1｜0-5秒｜胸から上・目の高さ・固定｜映る：山田太郎｜歩く\n  山田太郎が歩く。\n"
                "- カット2｜5-10秒｜寄り・目の高さ・固定｜映る：佐藤花子｜見る\n  佐藤花子が見る。\n")
        v1 = lambda n: "## 1 公園｜夜\n" + "".join(beat.format(k=k) for k in range(1, n + 1))
        with self.assertRaises(ValueError) as cm:
            FW.apply_beats(pj, ep, v1(30))                             # 300 秒
        self.assertTrue(str(cm.exception).startswith(FW.RANGE_ERR))   # やり直しの依頼文に付く形
        self.assertIn("1 話の合計が 300 秒", str(cm.exception))
        FW.apply_beats(pj, ep, v1(16))                                 # 160 秒は通る
        self.assertEqual(len(ep["scenes"][0]["shot_breaks"]), 15)
        pj["settings"]["length_free"] = True
        FW.apply_beats(pj, ep, v1(30))                                 # 長さを決めない作品は見ない

    def test_short_speaker_names(self):
        """話す人が名字だけ・下の名前だけでも人物表の名前で読む。人物表に無い名前は止める（今月今夜：脚本が「蓮」「久美子」と書いて止まった）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))       # 人物の表（山田太郎・佐藤花子）
        v1 = ("## 1 公園｜夜\n### ビート 1｜6秒\n- カット1｜0-3秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n  太郎「受け取ってくれ。」\n"
              "- カット2｜3-6秒｜胸から上・目の高さ・固定｜映る：佐藤花子｜断る\n  佐藤「無理よ。」\n")
        FW.apply_beats(pj, ep, v1)
        self.assertEqual([l["char"] for l in ep["scenes"][0]["lines"]], ["山田太郎", "佐藤花子"])
        with self.assertRaises(ValueError) as cm:
            FW.apply_beats(pj, ep, v1.replace("佐藤「", "女「"))
        self.assertIn("女", str(cm.exception))

    def test_narration_with_narrator_name(self):
        """語り手を添えたナレーション「ナレーション（太郎の声）「…」」もナレーションとして読む（痴人の愛 第 1 話：行が捨てられて止まった）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        v1 = ("## 1 公園｜夜\n### ビート 1｜6秒\n- カット1｜0-3秒｜胸から上・目の高さ・固定｜映る：山田太郎｜歩く\n  ナレーション（山田太郎の声）「あれから二か月。」\n"
              "- カット2｜3-6秒｜胸から上・目の高さ・固定｜映る：佐藤花子｜笑う\n  佐藤花子「また来たの。」\n")
        FW.apply_beats(pj, ep, v1)
        self.assertEqual([l["char"] for l in ep["scenes"][0]["lines"]], [FW.NARRATOR, "佐藤花子"])

    def test_split_line_without_closing_quote(self):
        """句点で分けた前半を「」を閉じずに書いた行（太郎「…だ。）もセリフとして読む（真珠夫人 第 1 話で止まった）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        v1 = ("## 1 公園｜夜\n### ビート 1｜6秒\n- カット1｜0-3秒｜胸から上・目の高さ・固定｜映る：山田太郎｜話す\n  山田太郎「ずっと待っていた。\n"
              "- カット2｜3-6秒｜胸から上・目の高さ・固定｜映る：山田太郎｜続ける\n  山田太郎「もう離さない」\n")
        FW.apply_beats(pj, ep, v1)
        self.assertEqual([(l["kind"], l.get("char"), l["text"]) for l in ep["scenes"][0]["lines"]],
                         [("line", "山田太郎", "ずっと待っていた。"), ("line", "山田太郎", "もう離さない")])

    def test_inner_voice_of_someone_off_screen(self):
        """映っていない人の心の声（その人が見ている物の画に考えだけが聞こえる）は点検で止めず、その人を参照画像に入れず、画の外の声として書く（試験場の真珠夫人 第 1 話ビート 13）"""
        from motto_studio import prompts as PR
        pj = FW.test_project()
        FW.apply_step(pj, "X", pj["episodes"][0]["id"], FW.mock_answer("X", ""))
        cut = {"n": 1, "characters": ["@hanako"], "dialogue": [{"char": "@taro", "ja": "あれは母校のマークだ", "via": P.VIA_INNER}]}
        self.assertNotIn("taro", [r[1]["id"] for r in PR.collect_refs(pj, cut, 6)])
        self.assertFalse(PR._in_cut(cut, "@taro"))
        line = PR._offscreen_line(pj, "@taro", P.VIA_INNER, "あれは母校のマークだ", "S1", "Japanese", "en", present=False)
        self.assertIn("stays outside the frame", line)
        cut["characters"].append("@taro")                                  # 映っていれば今までどおり本人の口を閉じる形
        self.assertTrue(PR._in_cut(cut, "@taro"))
        self.assertIn("lips remain completely closed", PR._offscreen_line(pj, "@taro", P.VIA_INNER, "あれは母校のマークだ", "S1", "Japanese", "en"))

    def test_speaker_with_alias(self):
        """名前に別名を添えた書き方（山田太郎〈タロ〉・タロ／山田太郎・山田太郎（タロ））も人物表の人として読む。2 人を含む書き方は読まない（痴人の愛 第 2 話）"""
        names = {"山田太郎": "山田太郎", "佐藤花子": "佐藤花子", FW.NARRATOR: FW.NARRATOR}
        for w in ("山田太郎〈タロ〉", "タロ／山田太郎", "山田太郎（タロ）"):
            self.assertEqual(FW._resolve_speaker(w, names), "山田太郎", w)
        self.assertIsNone(FW._resolve_speaker("山田太郎と佐藤花子", names))
        self.assertEqual(FW._resolve_speaker("ナレーション（山田太郎の声）", names), FW.NARRATOR)
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        v1 = "## 1 公園｜夜\n### ビート 1｜4秒\n- カット1｜0-4秒｜胸から上・目の高さ・固定｜映る：山田太郎｜話す\n  山田太郎〈タロ〉「待っていた」\n"
        FW.apply_beats(pj, ep, v1)
        self.assertEqual([(l["kind"], l.get("char")) for l in ep["scenes"][0]["lines"]], [("line", "山田太郎")])

    def test_listener_by_part_of_name(self):
        """相手（to）が人物表の名前の一部（1 人にだけ当たる頭か終わり）でも、その人として読む。2 人に当たる・1 字は読まない（痴人の愛 第 2 話）"""
        pj = FW.test_project()
        pj["assets"]["characters"] = [{"id": "mom", "name_ja": "絵茉の母・絵里子"}, {"id": "ken", "name_ja": "河村健人"}, {"id": "ema", "name_ja": "河村絵茉"}]
        self.assertEqual(P.to_kind(pj, "絵里子"), ("person", "mom"))
        self.assertEqual(P.to_kind(pj, "健人"), ("person", "ken"))
        self.assertEqual(P.to_kind(pj, "画面外：絵里子"), ("offscreen", "mom"))
        self.assertEqual(P.to_kind(pj, "河村")[0], "unknown")                  # 2 人に当たる
        self.assertEqual(P.to_kind(pj, "人"), ("person", "ken"))               # 1 字でも、1 人にだけ当たればその人（「誠」＝森川誠。演技の欄が名だけで書いた。前は 1 字を読まなかった）
        self.assertEqual(P.to_kind(pj, "河")[0], "unknown")                    # 1 字でも 2 人に当たれば読まない

    def test_code_times_untimed_beats(self):
        """秒の無いビート表に、コードが秒を入れる：セリフは字数の式・無言は長さの語、ビートは 4〜10 秒、1 話の合計は帯の内側（モデルに秒を計算させると考えすぎて答えが切れた）"""
        pj = FW.test_project()
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        beat = ("### ビート {k}\n- カット1｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n  山田太郎が指輪を差し出す。\n  山田太郎「これを受け取ってほしいんだ、ずっと前から決めていた。」\n"
                "- カット2｜長い｜寄り・目の高さ・固定｜映る：佐藤花子｜迷い\n  佐藤花子が目を伏せる。\n")
        v1 = "## 1 公園｜夜\n" + "".join(beat.format(k=k) for k in range(1, 21)) + "\nビート20・セリフ540字\n"
        timed = FW.finish_answer(pj, "V1", ep, v1)
        secs = [float(x) for x in re.findall(r"^### ビート \d+｜([\d.]+)秒", timed, flags=re.M)]
        self.assertEqual(len(secs), 20)
        lo, hi = P.length_band(pj)
        self.assertTrue(lo <= sum(secs) <= hi, sum(secs))              # 帯に合わせた
        self.assertTrue(all(4 <= x <= 10 for x in secs), secs)
        self.assertIn("- カット2｜", timed)
        self.assertNotIn("｜長い｜", timed)                              # 長さの語は秒に置き換わる
        FW.apply_beats(pj, ep, timed)                                  # 今までの取り込みで読める
        self.assertEqual(FW.finish_answer(pj, "V1", ep, timed), timed)  # 秒の書いてある表はそのまま
        v1b = "## 1 公園｜夜\n" + "".join(beat.format(k=f"1-{k:02d}") for k in range(1, 21)) + "\nビート20・セリフ540字\n"   # 見出しが画面の番号の形でも
        self.assertEqual(len(re.findall(r"^### ビート \d+｜([\d.]+)秒", FW.finish_answer(pj, "V1", ep, v1b), flags=re.M)), 20)

    def test_fill_takes_growth_from_actions(self):
        """読みでセリフの秒が伸びた分は、同じビートのト書きから引き、ビートの長さを保つ（ばあば：読みで 168.9 → 184 秒になり帯を出た）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))       # 人物の表（山田太郎・佐藤花子）
        v1 = ("## 1 公園｜夜\n### ビート 1｜8秒\n- カット1｜0-8秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n"
              "  山田太郎が指輪を差し出す。\n  山田太郎「受け取れ。」\n")
        FW.apply_beats(pj, ep, v1)
        before = FW._beat_secs(ep["scenes"])
        _, refs = FW.fill_rows(ep)
        ans = [{"id": t, "speech": "うけとってくれないかなあ、たのむよ。", "to": "佐藤花子", "gaze": "見る", "tempo": "平静"} for t in refs]
        FW.apply_fill(pj, ep, json.dumps(ans, ensure_ascii=False))
        line = next(l for l in ep["scenes"][0]["lines"] if l["kind"] == "line")
        self.assertGreaterEqual(line["sec"], P.estimate_line_seconds(line, P.speech_cps(pj)))   # セリフは目安まで伸びる
        self.assertEqual(FW._beat_secs(ep["scenes"]), before)          # ビートの長さは変わらない

    def test_fill_takes_growth_from_other_lines_slack(self):
        """ト書きから引き切れない分は、同じビートのほかのセリフの目安を超えた余りから引く（たけくらべ：10.1 秒のビートで生成の前に止まった）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        v1 = ("## 1 公園｜夜\n### ビート 1｜8秒\n- カット1｜0-8秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n"
              "  山田太郎が指輪を差し出す。\n  山田太郎「受け取れ。」\n  山田太郎「頼む。」\n")
        FW.apply_beats(pj, ep, v1)
        lines = ep["scenes"][0]["lines"]
        act, l1, l2 = lines[0], lines[1], lines[2]
        act["sec"], l1["sec"], l2["sec"] = 0.5, 2.0, 5.5                 # ト書きは最低の 0.5 秒・2 行目に余り
        before = FW._beat_secs(ep["scenes"])
        _, refs = FW.fill_rows(ep)
        speech = {l1["text"]: "うけとってくれないかなあ、たのむよ。", l2["text"]: "たのむ。"}
        ans = [{"id": t, "speech": speech[ep["scenes"][si]["lines"][li]["text"]], "to": "佐藤花子", "gaze": "見る", "tempo": "平静"} for t, (si, li) in refs.items()]
        FW.apply_fill(pj, ep, json.dumps(ans, ensure_ascii=False))
        cps = P.speech_cps(pj)
        for l in (l1, l2):
            self.assertGreaterEqual(l["sec"] + 1e-6, P.estimate_line_seconds(l, cps))   # どのセリフも目安より短くしない
        self.assertAlmostEqual(sum(FW._beat_secs(ep["scenes"])), sum(before), places=1)   # ビートの長さは変わらない


    def test_beat_too_long_when_read(self):
        """読みで数えるとセリフだけで最長を超えるビートは、ビート表の取り込みで「分ける」と返す（V3 のそのまま复刻：漢字の多い行が字数の式では入り、読みが付いて超えた）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        hi = float(P.beat_max_seconds(pj, ep))
        cps, pad = P.speech_cps(pj), P.speech_pad(pj)
        text = "現金五十万円と市内中心部の権利書"
        while FW._speech_need(text, cps, pad) <= hi:
            text = "結納金" + text                                     # 漢字の多い行を、字数の式では入り読みでは入らない長さにする
        self.assertLessEqual(P.estimate_line_seconds({"kind": "line", "text": text}, cps, pad), hi)   # 字数の式では入る
        v1 = f"## 1 公園｜夜\n### ビート 1｜{hi:g}秒\n- カット1｜0-{hi:g}秒｜胸から上・目の高さ・固定｜映る：山田太郎｜問う\n  山田太郎「{text}」\n"
        with self.assertRaises(ValueError) as cm:
            FW.apply_beats(pj, ep, v1)
        self.assertIn("セリフを話すのに", str(cm.exception))
        pj["settings"]["language"] = "zh"                              # 読みを付けない作品は数えない
        FW.apply_beats(pj, ep, v1)

    def test_time_beats_splits_long_beat(self):
        """読みで数えて最長を超えるビートは、コードがカットの境目で分ける（言葉とカットは変えない。V3 の）"""
        pj = FW.test_project()
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        hi = float(P.beat_max_seconds(pj, ep))
        cps, pad = P.speech_cps(pj), P.speech_pad(pj)
        text = "結納金"
        while FW._speech_need(text, cps, pad) < hi * 0.6:
            text += "現金五十万円と権利書"                               # 1 カットでは入り、2 カット合わせると読みで入らない長さ
        while 2 * max(P.estimate_line_seconds({"kind": "line", "text": text}, cps, pad), FW._speech_secs(text, FW.SPEECH_RATE)) + 0.5 > hi:
            text = text[:-1]                                           # 字数の式では 2 カットで入る（今までの分け方 _split_beat では分けない）
        self.assertGreater(2 * FW._speech_need(text, cps, pad), hi)
        ans = (f"## 1 公園｜夜\n### ビート 1\n- カット1｜｜胸から上・目の高さ・固定｜映る：山田太郎｜問う\n  山田太郎「{text}」\n"
               f"- カット2｜｜胸から上・目の高さ・固定｜映る：佐藤花子｜答える\n  佐藤花子「{text}」\n")
        v1 = FW.finish_answer(pj, "V1", ep, ans)
        self.assertEqual(len(re.findall(r"^### ビート", v1, flags=re.M)), 2, v1)
        self.assertEqual(v1.count(text), 2)                            # 言葉は変えない
        FW.apply_beats(pj, ep, v1)                                     # 取り込みの点検を通る
        pj["settings"]["language"] = "zh"                              # 読みを付けない作品は分けない
        self.assertEqual(len(re.findall(r"^### ビート", FW.finish_answer(pj, "V1", ep, ans), flags=re.M)), 1)

    def test_fill_raises_tempo_to_fit_beat(self):
        """行の速さで秒が変わるモデル（実測の速さ speech_cps の無いモデル）：読みと速さを入れてビートが最長を超えたら、遅い行から速さを上げて入れる"""
        from motto_studio import models as M
        self.enterContext(mock.patch.dict(M.VIDEO_MODELS, {"notempo": M.Model(key="notempo", name_ja="速さの実測なし", endpoint="openai:notempo", kind="video",
                                                                                max_refs=1, min_seconds=4, max_seconds=15, speech_cps=0.0)}))
        pj = FW.test_project()
        pj["settings"].update(length_free=True, video_model="notempo")
        self.assertEqual(P.speech_cps(pj), 0.0)                        # 行の速さで数える作品
        ep = pj["episodes"][0]
        FW.apply_step(pj, "X", ep["id"], FW.mock_answer("X", ""))
        hi = float(P.beat_max_seconds(pj, ep))
        v1 = (f"## 1 公園｜夜\n### ビート 1｜{hi:g}秒\n- カット1｜0-{hi:g}秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n"
              "  山田太郎が指輪を差し出す。\n  山田太郎「受け取れ。」\n")
        FW.apply_beats(pj, ep, v1)
        _, refs = FW.fill_rows(ep)
        n = int((hi - P.SPEECH_PAD - 0.5) * 6.5)                       # 遅い（5.5 拍/秒）では入らず、平静（7.5 拍/秒）なら入る読みの字数（ト書き 0.5 秒を残す）
        ans = [{"id": t, "speech": "あ" * n, "to": "佐藤花子", "gaze": "見る", "tempo": "遅い"} for t in refs]
        FW.apply_fill(pj, ep, json.dumps(ans, ensure_ascii=False))
        line = next(l for l in ep["scenes"][0]["lines"] if l["kind"] == "line")
        self.assertEqual(line["tempo"], "平静")
        self.assertTrue(all(s <= hi + 0.05 for s in FW._beat_secs(ep["scenes"])), FW._beat_secs(ep["scenes"]))
        self.assertGreaterEqual(line["sec"], P.estimate_line_seconds(line, P.speech_cps(pj), P.speech_pad(pj)))   # 声は途切れない


class Autopilot(unittest.TestCase):
    VIDEO_MODEL = "seedance20fast"                                      # seedance 用の依頼文の無い段は共通の依頼文で流れる
    WITH_BUILTIN = False                                                # 元からある版も置くか（Spine の今の版で流す試験）

    def setUp(self):
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = Path(tempfile.mkdtemp())
        install(self, builtin=self.WITH_BUILTIN)
        pj = P.new_project("dir1", "t", "c")
        pj["settings"].update(studio="short", flow=2, from_original=True, target_seconds=150, video_model=self.VIDEO_MODEL, framework=FID,
                              length_free=True)                        # 偽の答えは短い（1 話の長さの帯は test_episode_total_in_band で見る）
        P.save_original(pj, "原作.txt", NOVEL, {})
        P.save(pj)
        P.update_fresh("dir1", lambda p: (S.autopilot_start(p, None), p.update(bgm_set={"status": "ready"})))
        self.assets = []
        def run_now(slug, sid, ep_id):                                          # 段を裏でなく、その場で流す
            FW._busy[slug] = (sid, 0)
            FW._run(slug, sid, ep_id)
            return True
        self.patches = [mock.patch.object(FW, "_call", lambda pj, step, prompt: FW.mock_answer(step["id"], prompt)),
                        mock.patch.object(FW, "start", run_now),
                        mock.patch.object(S.A, "send", lambda *a, **k: self.fail("フレームワークの作品はアシストに頼まない")),
                        mock.patch.object(S.A, "running", lambda slug: False),
                        mock.patch.object(S.A, "limit_until", lambda: 0),
                        mock.patch.object(S.A, "note", lambda *a, **k: None),
                        mock.patch.object(S.NT, "push", lambda *a, **k: None),
                        mock.patch.object(S.MU, "start", lambda slug: None),
                        mock.patch.object(S, "_blocking_job", lambda slug: None),
                        mock.patch.object(S, "_assets_batch_job", lambda slug: None),
                        mock.patch.object(S.J, "start", lambda *a, **k: self.assets.append(a))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR = self._old

    def test_runs_to_assets(self):
        for _ in range(20):
            S._autopilot_step("dir1")
            if self.assets:
                break
        pj = P.load("dir1")
        ap = pj["autopilot"]
        self.assertTrue(self.assets, "素材の画像まで進まなかった：" + " / ".join(x["text"] for x in ap["log"][-5:]))
        self.assertEqual([e["title_ja"] for e in pj["episodes"]], ["指輪を返す", "電話の主"])          # 設計の表で話が並ぶ
        self.assertEqual(ap["eps"], ["ep1", "ep2"])
        self.assertEqual(FW.ep_done(pj, "ep1"), ["S", "K", "B", "C", "R", "X", "V1", "FILL", "V2"])
        self.assertTrue(P.find_asset(pj, "hanako:coat"))                                             # 人物の表 → 素材と外見
        cuts = [c for c in pj["cuts"] if c["episode"] == "ep1"]
        self.assertEqual([c["seconds"] for c in cuts], [6.0, 5.0, 6.0])                              # ビート表の秒
        self.assertTrue(all(c["prompt_en"].startswith("[Shot 1") for c in cuts))
        lines = [ln for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln["kind"] == "line"]
        self.assertTrue(all(ln.get("speech") for ln in lines))                                       # 演技の欄が入った
        self.assertEqual([ln.get("via") for ln in lines if ln["char"] == "佐藤花子"], [None, P.VIA_INNER])   # （心）は心の声
        self.assertEqual(pj["episodes"][0]["scenes"][1]["cast_ids"], ["hanako:coat"])
        self.assertTrue(any(d.get("speech") for c in cuts for d in c.get("dialogue") or []))          # sync で読みがビートに写った
        sent = (P.PROJECTS_DIR / "dir1" / "framework" / "ep1" / "S_prompt.md").read_text(encoding="utf-8")
        self.assertIn("一章の本文", sent)
        self.assertNotIn("二章の本文", sent)                                                          # 原作はこの話の章だけ
        v2 = (P.PROJECTS_DIR / "dir1" / "framework" / "ep1" / "V2_prompt.md").read_text(encoding="utf-8")
        self.assertIn("@hanako:coat", v2)                                                            # V2 の @id は作品の素材から

    def test_bgm_set_starts(self):
        """設計の段が曲の指定だけ先に入れても、そろい（16 曲）を作り始める（Spine v8.2：指定 16 曲・作った曲 0 で BGM が付かなかった）"""
        P.update_fresh("dir1", lambda p: p.update(bgm_set={"tracks": {"theme": {"tags": "piano"}}, "spec_at": P.now_iso()}))   # 設計の段が入れた形（status なし）
        started = []
        with mock.patch.object(S.MU, "start", lambda slug: started.append(slug)):
            for _ in range(20):
                S._autopilot_step("dir1")
                if self.assets:
                    break
        self.assertEqual(started[:1], ["dir1"])
        P.update_fresh("dir1", lambda p: p["bgm_set"].update(status="failed"))                      # 作って失敗したそろいは、全自動では作り直さない（今までどおり）
        started.clear()
        with mock.patch.object(S.MU, "start", lambda slug: started.append(slug)):
            S._autopilot_step("dir1")
        self.assertEqual(started, [])

    def test_stops_after_failures(self):
        with mock.patch.object(FW, "_call", lambda pj, step, prompt: ""):                            # 答えが空 → 3 回で止める
            for _ in range(10):
                S._autopilot_step("dir1")
        ap = P.load("dir1")["autopilot"]
        self.assertFalse(ap["active"])
        self.assertIn("フレームワークの段「設計」が終わりませんでした", ap["reason"])


class BeatSeconds(Autopilot):
    """ビート表の秒（今月今夜_原作：3 秒のビートが 15 本・ナレーションの秒が半分になり、第 1 話が 1 本も作れなかった）"""

    SHORT_V1 = ("## 1 公園｜夜\n### ビート 1｜6秒\n- カット1｜0-3秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n  山田太郎が指輪を差し出す。\n  山田太郎「受け取ってくれ。」\n"
                "- カット2｜3-6秒｜胸から上・目の高さ・固定｜映る：佐藤花子｜断る\n  佐藤花子「無理よ。」\n\n"
                "### ビート 2｜3秒\n- カット1｜0-3秒｜寄り・目の高さ・固定｜映る：佐藤花子｜締め\n  佐藤花子がうつむく。\n\nビート2・合計9秒・セリフ12字\n")

    def test_cut_secs_speech_first(self):
        cut = [{"kind": "action", "text": "二人が歩いていく。"}, {"kind": "line", "char": P.NARRATOR, "text": "真壁蓮と白石美月は、ひそかに婚約していた。"}]
        FW._cut_secs(cut, 4.5, P.SPEECH_CPS)
        self.assertGreaterEqual(cut[1]["sec"], P.estimate_line_seconds(cut[1], P.SPEECH_CPS))   # 前は 4.5 ÷ 2 ＝ 2.25 秒
        self.assertGreaterEqual(cut[0]["sec"], 0.5)

    def test_short_beat_retried_with_feedback(self):
        calls = []

        def call(pj, step, prompt):
            if step["id"] == "V1":
                calls.append(prompt)
                if len(calls) == 1:
                    return self.SHORT_V1                                                         # 1 回目は 3 秒のビート
            return FW.mock_answer(step["id"], prompt)
        with mock.patch.object(FW, "_call", call):
            for _ in range(25):
                S._autopilot_step("dir1")
                if self.assets:
                    break
        self.assertEqual(len(calls), 2)                                                          # 1 回目は取り込まず、やり直した
        self.assertIn("前回の答えで直す所", calls[1])
        self.assertIn("ビート 2 が 3 秒", calls[1])
        self.assertTrue(self.assets)
        pj = P.load("dir1")
        errs, _ = P.validate(pj, for_generation=True)
        self.assertFalse([e for e in errs if "最短" in e or "話す長さ" in e], errs)                # 生成前の点検に落ちない

    def test_kling_project_uses_kling_prompts(self):
        """動画生成モデルが Kling の作品は、同じフレームワークの Kling 用のビート表・生成プロンプトの依頼文で流れる。
        固定の版の Kling 用の依頼文は、元の Muse 用の文（「Kling Video」と書いてある。共通の依頼文には無い）"""
        P.update_fresh("dir1", lambda p: p["settings"].update(video_model="kling30"))
        for _ in range(20):
            S._autopilot_step("dir1")
            if self.assets:
                break
        self.assertTrue(self.assets)
        tpl = fixture()["templates"]
        self.assertNotIn("Kling Video", tpl["V1"] + tpl["V2"])
        sent = (FW.work_dir("dir1", "ep1") / "V1_prompt.md").read_text(encoding="utf-8")
        self.assertIn("Kling Video", sent)
        self.assertIn("2〜10秒", sent)
        self.assertIn("Kling Video", (FW.work_dir("dir1", "ep1") / "V2_prompt.md").read_text(encoding="utf-8"))
        self.assertEqual(P.load("dir1")["settings"]["video_model"], "kling30")

    def test_fill_extends_short_speech(self):
        for _ in range(20):
            S._autopilot_step("dir1")
            if self.assets:
                break
        pj = P.load("dir1")
        cps = P.speech_cps(pj)
        lines = [ln for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln["kind"] == "line" and ln.get("speech")]
        self.assertTrue(lines)
        self.assertTrue(all(float(ln["sec"]) >= P.estimate_line_seconds(ln, cps) for ln in lines))
        cuts = [c for c in pj["cuts"] if c["episode"] == "ep1"]
        self.assertEqual([c["seconds"] for c in cuts], FW._beat_secs(pj["episodes"][0]["scenes"]))   # ビートの秒は行の秒の合計

    def test_timed_beat_never_overflows(self):
        """コードが秒を入れたビート表は、1 カットで 10 秒を超えない限り、取り込んでも 10 秒を超えない（実際に起きた例：
        カットごとに丸めて足して 10.0 秒が 10.1 秒と書かれた・ト書きの 0.5 秒の最低でカットが伸びた・セリフの多いビートが縮まず 10.5 秒。
        どれもビート表の段が 3 回落ちて止まった。縮まないビートはカットの切れ目で分ける）"""
        import random
        pj = {"settings": {"video_model": "seedance20fast", "flow": 2, "from_original": True, "target_seconds": 150, "studio": "short"},
              "assets": {"characters": [{"name_ja": "大鷹莉子"}]}, "cuts": [], "episodes": [{"id": "ep3"}]}
        ep = pj["episodes"][0]
        rnd = random.Random(1)                                                                   # 同じ並びで毎回同じ表を作る
        full = split = 0
        for _ in range(1500):
            cuts = []
            for k in range(1, rnd.randint(2, 4) + 1):
                body = f"    大鷹莉子「{'あ' * rnd.randint(5, 30)}」" if rnd.random() < 0.8 else "    莉子が顔を上げる。"
                if rnd.random() < 0.4:
                    body += "\n    莉子が顔を上げる。"
                cuts.append(f"- カット{k}｜{rnd.choice(['短い', '普通', '長い', ''])}｜胸から上｜映る：大鷹莉子｜伝えること\n{body}")
            src = "## 場面 1 書斎\n### ビート 1\n" + "\n".join(cuts) + "\n"
            table = FW.time_beats(pj, ep, src)
            blocks = re.split(r"^### ", table, flags=re.M)[1:]
            split += len(blocks) > 1
            for b in blocks:
                head = float(re.search(r"^ビート \d+｜([\d.]+)秒", b).group(1))
                ends = [float(x) for x in re.findall(r"｜[\d.]+-([\d.]+)秒｜", b)]
                self.assertEqual(head, ends[-1], table)                                          # 見出しの秒は最後のカットの終わり
                self.assertLessEqual(head, 10, table)                                            # 30 字までのセリフは 1 カットで 10 秒に入るので、どのビートも 10 秒以内
                full += head >= 9.9
            self.assertEqual([x.strip() for x in src.split("\n") if x.startswith("    ")],
                             [x.strip() for x in table.split("\n") if x.startswith("    ")])        # 分けても脚本の行は変わらない
            try:
                FW.apply_beats(pj, ep, table)
            except ValueError as ex:
                self.assertNotRegex(str(ex), r"ビート \d+ が", table)
        self.assertGreater(full, 50)                                                             # 10 秒近くまで詰めたビートを十分に試した
        self.assertGreater(split, 50)                                                            # 分けたビートも十分に試した

    def test_blink_cut_stays_short(self):
        """長さ「一瞬」のカット（気持ちが表れる顔や体の一部の差し込み）は 0.5〜1 秒に収まり、大きさの最低の秒やビートの秒合わせで伸びない
        """
        pj = {"settings": {"video_model": "seedance20fast", "flow": 2, "from_original": True, "target_seconds": 150, "studio": "short"},
              "assets": {"characters": [{"name_ja": "大鷹莉子"}]}, "cuts": [], "episodes": [{"id": "ep3"}]}
        src = ("## 場面 1 書斎\n### ビート 1\n"
               "- カット1｜｜胸から上｜映る：大鷹莉子｜伝えること\n    大鷹莉子「あああああああああああああああ」\n"
               "- カット2｜一瞬｜大寄り｜映る：大鷹莉子｜動揺\n    莉子の目が小さく泳ぐ。\n")
        table = FW.time_beats(pj, pj["episodes"][0], src)
        bounds = [(float(a), float(b)) for a, b in re.findall(r"｜([\d.]+)-([\d.]+)秒｜", table)]
        self.assertEqual(len(bounds), 2, table)
        self.assertTrue(0.5 <= bounds[1][1] - bounds[1][0] <= 1.0, table)

if __name__ == "__main__":
    unittest.main()
