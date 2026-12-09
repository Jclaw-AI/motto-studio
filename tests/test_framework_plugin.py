"""フレームワークのプラグイン方式（規格 1）：本体は段の名前でなく受け口（段の output）で読む。
確かめること：①今までの版の送る文が、直す前と 1 字も変わらない ②段の名前を全部変えた FW が全自動で進む ③作品に 1 回の段を何個でも
④審査の無い最小の FW ⑤規格に合わない FW は固められない ⑥固めた版はどれも規格どおり"""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW
from motto_studio import project as P
from motto_studio import server as S

NOVEL = "題\n\n第一章　はじまり\n　一章の本文。\n\n第二章　つづき\n　二章の本文。\n\n第十一章　おわり\n　十一章の本文。\n"
SCRIPT = "# 第1話 試し\n## 1 公園｜夜\n山田太郎が指輪を差し出す。\n山田太郎「受け取ってくれ。」\n佐藤花子「無理よ。」\n## 2 坂道｜夜\n佐藤花子が振り返る。\n"
ITEMS = {k: {"found": k in ("duplicate", "split"), "time": 1.5 if k == "duplicate" else None, "note": "試しの所" if k == "duplicate" else ""} for k in FW.REVIEW_KEYS}

FIXTURE = Path(__file__).parent / "fixtures" / "spine_v6"


def fixture():
    """試験用の固定のフレームワーク（tests/fixtures/spine_v6。段の並びが決まっている）"""
    j, t = FW._read_dir(FIXTURE)
    return dict(j, templates=t, id="spine_v6")
RENAME = {"A": "plan", "S": "bones", "K": "note1", "B": "draft", "C": "note2", "R": "final", "X": "table", "V1": "split", "FILL": "act", "V2": "write", "Q": "judge", "QF": "mend"}


def sent_texts(did, engine, free_answer=None):
    """固めた版を試しの作品に通しで流し、段ごとの送る文を返す（直す前のコードで指紋を取ったときと同じ流し方）。free_answer＝受け口の無い段の id → 答え"""
    d = FW.get(did)
    pj, outs, ep, sent = FW.test_project("golden", engine=engine), {}, None, {}
    pj["settings"]["length_free"] = True
    for st in d["steps"]:
        if st.get("scope") == "version":
            continue
        series = st.get("scope") == "series"
        if not series:
            ep = next(e for e in pj["episodes"] if e["n"] == 1)
        prompt, _ = FW.build_prompt(pj, d, st, None if series else ep, outputs=outs, novel_text=NOVEL)
        sent[st["id"]] = re.sub(r"\n\n【画風（作品のスタイル。[^】]*】\n.*?</card>", "", prompt, flags=re.S)   # 作品のスタイルの決まり（に本体が足した材料）は指紋から外す
        ans = (free_answer or {}).get(st["id"]) or FW.mock_answer(st["id"], prompt, output=st.get("output"))
        outs[st["id"]] = FW.finish_answer(pj, st["id"], None if series else ep, ans, d)
        FW.apply_step(pj, st["id"], None if series else ep["id"], outs[st["id"]], d)
    if FW.step_for(d, "review"):
        sent[FW.step_for(d, "review")["id"]] = FW.review_prompt(pj, d, 1, {"text": "【材料】\n試しの材料"})
    if FW.step_for(d, "prompt_fix"):
        sent[FW.step_for(d, "prompt_fix")["id"]] = FW.fix_prompt_text(pj, d, 1, ITEMS)
    return sent


def renamed_spine(root, rename=RENAME, drop=(), extra_series=False, name="other"):
    """Spine v6.0 の段の名前を全部変えた FW を root/frameworks/<name>_v1.0/ に置く（drop＝外す受け口。extra_series＝設計の前に、作品に 1 回の段をもう 1 つ）→ id"""
    src = fixture()
    dst = root / "frameworks" / f"{name}_v1.0"
    dst.mkdir(parents=True)
    steps = []
    if extra_series:
        steps.append({"id": "read", "name": "原作の読解", "scope": "series", "route": "assist.script", "inputs": [{"label": "原作", "from": "novel"}]})
        (dst / "read.md").write_text("原作を読み解いてください。", encoding="utf-8")
    for s in src["steps"]:
        if s.get("output") in drop:
            continue
        st = dict(s, id=rename[s["id"]], inputs=[dict(i, **({"from": rename[i["from"]]} if i["from"] in rename else {})) for i in s.get("inputs") or []])
        if extra_series and s.get("output") == "episodes":
            st["inputs"] = st["inputs"] + [{"label": "読解", "from": "read"}]
        steps.append(st)
        for e in [""] + [f".{v}" for v in s.get("variants") or []]:
            (dst / f"{st['id']}{e}.md").write_text(src["templates"][s["id"] + e], encoding="utf-8")
    (dst / "framework.json").write_text(json.dumps({"spec": 1, "name": "Other", "version": "1.0", "date": "2026-11-19", "engines": ["h3", "kling"], "steps": steps}, ensure_ascii=False), encoding="utf-8")
    return dst.name


class OtherNames(unittest.TestCase):
    """段の名前が Spine と全部違う FW でも、全自動が話を並べ、素材・場面・ビート・生成プロンプトを入れて、素材の画像まで進む"""
    DROP, SERIES2 = (), False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        did = renamed_spine(root, drop=self.DROP, extra_series=self.SERIES2)   # Spine を読んでから ROOT を差し替える
        self._old = P.PROJECTS_DIR
        P.PROJECTS_DIR = root / "projects"
        P.PROJECTS_DIR.mkdir()
        self.assets, self.order = [], []

        def run_now(slug, sid, ep_id):                                 # 段を裏でなく、その場で流す
            FW._busy[slug] = (sid, 0)
            self.order.append(sid)
            FW._run(slug, sid, ep_id)
            return True
        self.patches = [mock.patch.object(FW, "ROOT", root / "frameworks"),
                        mock.patch.object(FW, "_call", lambda pj, step, prompt: FW.mock_answer(step["id"], prompt, output=step.get("output"))),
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
        pj = P.new_project("oth1", "t", "c")
        pj["settings"].update(studio="short", flow=2, from_original=True, target_seconds=150, video_model="h3office", framework=did, length_free=True)
        P.save_original(pj, "原作.txt", NOVEL, {})
        P.save(pj)
        P.update_fresh("oth1", lambda p: (S.autopilot_start(p, None), p.update(bgm_set={"status": "ready"})))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        P.PROJECTS_DIR = self._old
        self.tmp.cleanup()

    def run_to_assets(self):
        for _ in range(25):
            S._autopilot_step("oth1")
            if self.assets:
                break
        pj = P.load("oth1")
        self.assertTrue(self.assets, "素材の画像まで進まなかった：" + " / ".join(x["text"] for x in pj["autopilot"]["log"][-5:]))
        return pj

    def test_runs_to_assets(self):
        pj = self.run_to_assets()
        self.assertEqual([e["title_ja"] for e in pj["episodes"]], ["指輪を返す", "電話の主"])     # 話の並びの受け口
        self.assertEqual(FW.ep_done(pj, "ep1"), ["bones", "note1", "draft", "note2", "final", "table", "split", "act", "write"])
        self.assertTrue(P.find_asset(pj, "hanako:coat"))                                        # 素材の表の受け口
        cuts = [c for c in pj["cuts"] if c["episode"] == "ep1"]
        self.assertEqual(len(cuts), 3)                                                          # ビート表の受け口
        self.assertTrue(all(c["prompt_en"].startswith("[Shot 1") for c in cuts))                # 生成プロンプトの受け口
        lines = [ln for sc in pj["episodes"][0]["scenes"] for ln in sc["lines"] if ln["kind"] == "line"]
        self.assertTrue(all(ln.get("speech") for ln in lines))                                  # 演技の欄の受け口
        work = P.PROJECTS_DIR / "oth1" / "framework"
        self.assertIn("一章の本文", (work / "ep1" / "bones_prompt.md").read_text(encoding="utf-8"))   # この話で使う章は、話の並びの段（plan）の答えから
        self.assertNotIn("二章の本文", (work / "ep1" / "bones_prompt.md").read_text(encoding="utf-8"))
        self.assertIn("@hanako:coat", (work / "ep1" / "write_prompt.md").read_text(encoding="utf-8"))
        self.assertIn("[0-1] 山田太郎「受け取ってくれ。」", (work / "ep1" / "act_prompt.md").read_text(encoding="utf-8"))   # 演技の欄の段には本体がセリフの行を付ける
        d = FW.get(FW.framework_of(pj))
        self.assertTrue(FW.has_review(d))                                                       # 審査の段も受け口で見つかる
        self.assertEqual(FW.step_route(d, FW.step_of(d, "mend")), FW.step_route(d, FW.step_of(d, "write")))   # 点検の段は生成プロンプトの段と同じ送り先

    def test_review_and_fix_by_socket(self):
        pj = self.run_to_assets()
        d = FW.get(FW.framework_of(pj))
        n = next(c["n"] for c in pj["cuts"] if c["episode"] == "ep1")
        from motto_studio import review as RV
        with mock.patch.object(RV, "review_material", lambda pj, n, k: {"text": "（材料）", "images": [], "leak_end": None}), \
                mock.patch.object(FW, "_llm", lambda pj, step, prompt, images=None: FW.mock_answer(step["id"], prompt, output=step.get("output"))):
            r = FW.run_review(pj, n, 0, d)
            self.assertEqual(r["decision"]["result"], "ok")
            self.assertFalse(FW.run_fix(pj, n, ITEMS, d)["changed"])
        self.assertTrue((P.PROJECTS_DIR / "oth1" / "framework" / "ep1" / "review" / f"judge_b{n}_v1.md").exists())


class TwoSeriesSteps(OtherNames):
    """作品に 1 回の段は何個でも（原作の読解 → 設計）。全部済んでから話ごとの段へ進む"""
    SERIES2 = True

    def test_runs_to_assets(self):
        S._autopilot_step("oth1")
        pj = P.load("oth1")
        self.assertEqual((self.order, FW.series_ready(pj), FW.next_series_step(pj)), (["read"], False, "plan"))
        pj = self.run_to_assets()
        self.assertEqual(self.order[:3], ["read", "plan", "bones"])
        self.assertTrue(FW.series_ready(pj))
        self.assertIn("【読解】\n（試しの答え：段 read）", (P.PROJECTS_DIR / "oth1" / "framework" / "plan_prompt.md").read_text(encoding="utf-8"))

    def test_review_and_fix_by_socket(self):
        pass


class Minimal(OtherNames):
    """任意の受け口（審査・プロンプトの点検）の無い FW：必須の 5 つだけで進み、版の確認はアシスト"""
    DROP = ("review", "prompt_fix")

    def test_runs_to_assets(self):
        pj = self.run_to_assets()
        self.assertEqual(FW.ep_done(pj, "ep1"), ["bones", "note1", "draft", "note2", "final", "table", "split", "act", "write"])
        cuts = [c for c in pj["cuts"] if c["episode"] == "ep1"]
        self.assertTrue(cuts and all(c["prompt_en"].startswith("[Shot 1") for c in cuts))
        self.assertFalse(FW.has_review(FW.get(FW.framework_of(pj))))

    def test_review_and_fix_by_socket(self):
        pass


class Check(unittest.TestCase):
    """規格どおりかの点検（固める前・PR の前）"""
    def fw(self, **over):
        d = fixture()
        j = {"spec": 1, "name": "T", "engines": ["h3", "kling"], "steps": [dict(s) for s in d["steps"]]}
        j.update(over)
        return j, dict(d["templates"])

    def bad(self, change):
        j, t = self.fw()
        change(j, t)
        return "／".join(FW.check(j, t))

    def step(self, j, sid):
        return next(s for s in j["steps"] if s["id"] == sid)

    def test_packages_all_pass(self):
        for f in FW.list_frameworks():
            j, t = FW._read_dir(FW._dir(f["id"]))
            self.assertEqual(FW.check(j, t), [], f["id"])
            for eng in f["engines"]:
                self.assertEqual(FW.dry_run(j, t, eng)["prompts"], 3, f["id"])

    def test_what_is_stopped(self):
        self.assertEqual(self.bad(lambda j, t: None), "")
        self.assertIn("必須の受け口「ビート表」（beats）に入れる段がありません", self.bad(lambda j, t: self.step(j, "V1").pop("output")))
        self.assertIn("受け口「生成プロンプト」（prompts）に入れる段が 2 つあります：FILL・V2", self.bad(lambda j, t: self.step(j, "FILL").update(output="prompts")))
        self.assertIn("必須の受け口「セリフの演技の欄」（acting）に入れる段がありません", self.bad(lambda j, t: self.step(j, "FILL").pop("output")))   # 読みが無いと生成前の点検で止まるので必須
        self.assertIn("受け口「nazo」はありません", self.bad(lambda j, t: self.step(j, "X").update(output="nazo")))
        self.assertIn("受け口「話の並び」の段は作品に 1 回（scope: series）にしてください", self.bad(lambda j, t: self.step(j, "A").pop("scope")))
        self.assertIn("版ごとの段は、審査（review）かプロンプトの点検（prompt_fix）の受け口だけです", self.bad(lambda j, t: self.step(j, "QF").pop("output")))
        self.assertIn("受け口「ビート表」（beats）の段には、前に受け口「人物・舞台・小道具の表」（assets）の段が要ります",
                      self.bad(lambda j, t: j["steps"].insert(6, j["steps"].pop(7))))                # X と V1 を入れ替える
        self.assertIn("受け口「セリフの演技の欄」（acting）の段は、受け口「生成プロンプト」（prompts）の段より前に並べてください",
                      self.bad(lambda j, t: j["steps"].insert(8, j["steps"].pop(9))))                # FILL と V2 を入れ替える
        self.assertIn("入力「脚本」は、前にある段の id か", self.bad(lambda j, t: self.step(j, "C")["inputs"].__setitem__(0, {"label": "脚本", "from": "R"})))
        self.assertIn("入力「この話で使う章」（novel_ep）は、話の並びの受け口（episodes）の段より後の、話ごとの段でだけ使えます",
                      self.bad(lambda j, t: self.step(j, "A")["inputs"].append({"label": "原作", "from": "novel_ep"})))
        self.assertIn("依頼文 S.md の {NAME} は使えません", self.bad(lambda j, t: t.update(S=t["S"] + "{NAME}")))
        self.assertIn("依頼文 X.md の {IDS} は、ビート表の受け口（beats）の段より後の段でだけ使えます", self.bad(lambda j, t: t.update(X=t["X"] + "{IDS}")))
        self.assertIn("依頼文 V1.kling.md がありません", self.bad(lambda j, t: t.pop("V1.kling")))
        self.assertIn("段の id「S」が重なっています", self.bad(lambda j, t: self.step(j, "K").update(id="S")))
        self.assertIn("段の id「あ」は英数字と _ だけ", self.bad(lambda j, t: self.step(j, "K").update(id="あ")))
        self.assertIn("段の並びは、作品に 1 回の段（series）→ 話ごとの段 → 版ごとの段（version）の順", self.bad(lambda j, t: j["steps"].append(j["steps"].pop(0))))
        self.assertIn("kling 用の依頼文は、使える動画生成モデル（engines）に kling を入れてから", self.bad(lambda j, t: j.update(engines=["h3"])))
        self.assertIn("規格 2 は、この Motto Studio（規格 1 まで）では読めません", self.bad(lambda j, t: j.update(spec=2)))

    def test_unknown_providers_are_stopped(self):
        """本体に無い送り先・割り当てを書いた FW は固められない（選べてから最初の段で止まるのを、足す時点で止める）"""
        M = {"provider": "anthropic", "model": "claude-sonnet-5-5", "effort": "medium"}
        put = lambda **kw: (lambda j, t: self.step(j, "B").update(model=dict(M, **kw)))
        self.assertIn("段 B（脚本）：言語モデルの送り先「gemini」は Motto Studio にありません（openai・anthropic のどれか）", self.bad(put(provider="gemini", model="gemini-3")))
        self.assertEqual(self.bad(put(model="claude-sonnet-9")), "")                             # モデルの名前は送り先が決める（表に無い名前でも通す）
        self.assertIn("段 B（脚本）：言語モデルの名前が空です", self.bad(put(model="")))
        self.assertIn("段 B（脚本）：考える量「huge」は選べません", self.bad(put(effort="huge")))
        self.assertIn("段 B（脚本）：割り当て「assist.nai」は Motto Studio にありません", self.bad(lambda j, t: self.step(j, "B").update(route="assist.nai")))
        self.assertEqual(self.bad(put(provider="openai", model="gpt-6.1-sol")), "")                # 本体にある組み合わせは通る
        self.assertEqual(self.bad(lambda j, t: self.step(j, "B").pop("model")), "")             # モデルを決めない段は、サーバーの割り当てで動く

    def test_server_without_the_account_is_told_at_creation(self):
        """鍵の要る送り先（OpenAI API など）の段は、このサーバーにアカウントが無ければ、作品を作るときに止める"""
        from motto_studio import llm as L
        from tests.test_db_auth import fresh_dir
        fresh_dir()                                                                           # 空のサーバー
        d = fixture()
        d = dict(d, steps=[{k: v for k, v in st.items() if k != "model"} for st in d["steps"]])
        self.assertEqual(FW.unready(d), [])                                                   # モデルを決めない段は、サーバーの割り当てで動く
        api = dict(d, steps=[dict(s, model={"provider": "openai", "model": "gpt-6.1-sol"}) if s["id"] == "B" else s for s in d["steps"]])   # 段には送り先の名前だけ
        self.assertEqual(FW.unready(api), ["段「脚本」の送り先 OpenAI 互換 API のアカウントが、このサーバーにありません"])
        L.save_account("anthropic", "別の送り先", key="sk-ant-test")
        self.assertEqual(len(FW.unready(api)), 1)                                             # 別の送り先の鍵では流せない
        aid = L.save_account("openai", "自分の", key="sk-test-0000")["id"]
        self.assertEqual(FW.unready(api), [])                                                 # 鍵を足せば、同じ FW がそのまま使える
        L.save_account("openai", "自分の", enabled=False, aid=aid)
        self.assertEqual(FW.unready(api), ["段「脚本」の送り先 OpenAI 互換 API のアカウントが、このサーバーにありません"])   # 止めてある鍵は数えない

    def test_api_step_uses_this_servers_account(self):
        """鍵の要る送り先の段は、送り先の名前だけ書けば、そのサーバーのアカウントで呼ばれる（アカウントの id はサーバーごとに違うので段に書かない）"""
        from motto_studio import assist as AS
        from motto_studio import llm as L
        from tests.test_db_auth import fresh_dir
        fresh_dir()
        old = L.save_account("openai", "古い鍵", key="sk-test-1111")["id"]
        new = L.save_account("openai", "新しい鍵", key="sk-test-2222")["id"]
        self.assertEqual(L.account_for("openai"), old)                                        # 決めていなければ一番古い有効な鍵
        self.assertEqual(L.account_for("openai", "assist.script", "openai_yoso"), old)        # ほかのサーバーの id が書いてあっても、このサーバーの鍵
        self.assertEqual(L.account_for("openai", "assist.script", new), new)                  # このサーバーにある id が書いてあればそれ
        L.set_route("judge", provider="openai", account=new, model="gpt-6.1-sol")
        self.assertEqual(L.account_for("openai", "judge"), new)                               # 管理画面の ② でその割り当てに選んである鍵が先
        self.assertIsNone(L.account_for("anthropic", "judge"))
        seen = []

        class Fake:
            def __init__(self, r):
                seen.append((r["provider"], r["account"], r["model"]))

            def complete(self, prompt, system=None, timeout=600):
                return mock.Mock(text="答え", input_tokens=0, output_tokens=0, usd=0)
        step = {"id": "B", "name": "脚本", "route": "assist.script", "model": {"provider": "openai", "model": "gpt-6.1-sol"}}
        with mock.patch.object(AS, "MODE", "real"), mock.patch.dict("os.environ", {"MOTTO_ASSIST_MODE": ""}), \
                mock.patch.object(L, "provider_impl", lambda name: Fake), mock.patch.object(L, "_record", lambda *a, **k: None), \
                mock.patch("motto_studio.usage.check", lambda *a, **k: None):
            self.assertEqual(FW._call({"slug": "x"}, step, "依頼"), "答え")
        self.assertEqual(seen, [("openai", old, "gpt-6.1-sol")])

    def test_pack_refuses_and_lists_everything(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(FW, "ROOT", Path(tmp) / "frameworks"), mock.patch.object(FW, "DRAFTS", Path(tmp) / "frameworks_draft"):
            d = FW.DRAFTS / "mine"
            d.mkdir(parents=True)
            (d / "framework.json").write_text(json.dumps({"spec": 1, "name": "Mine", "steps": [
                {"id": "plan", "name": "設計", "scope": "series", "output": "episodes", "inputs": [{"label": "原作", "from": "novel"}]},
                {"id": "write", "name": "生成プロンプト", "output": "prompts", "inputs": [{"label": "設計", "from": "plan"}]}]}, ensure_ascii=False), encoding="utf-8")
            (d / "plan.md").write_text("設計して", encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                FW.pack("mine")
            msg = str(cm.exception)
            for want in ("固められません", "必須の受け口「人物・舞台・小道具の表」（assets）", "必須の受け口「ビート表」（beats）", "依頼文 write.md がありません"):
                self.assertIn(want, msg)
            self.assertFalse((FW.ROOT / "mine_v1.0").exists())

    def test_newer_spec_is_not_listed(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(FW, "ROOT", Path(tmp)), mock.patch.object(FW, "ADDED", Path(tmp) / "_added"):
            (Path(tmp) / "next_v1.0").mkdir()
            (Path(tmp) / "next_v1.0" / "framework.json").write_text(json.dumps({"spec": 2, "name": "Next", "version": "1.0", "steps": []}), encoding="utf-8")
            self.assertEqual(FW.list_frameworks(), [])
            self.assertIsNone(FW.get("next_v1.0"))


if __name__ == "__main__":
    unittest.main()


class SpecDoc(unittest.TestCase):
    """規格書（docs/フレームワークの作り方.md）の例は、そのまま規格どおりに読める"""
    DOC = (Path(__file__).parent.parent / "docs" / "フレームワークの作り方.md").read_text(encoding="utf-8")

    def blocks(self, lang):
        """文書の ``` で囲んだ例（lang＝json・bash・空）"""
        out, cur = [], None
        for line in self.DOC.split("\n"):
            if line.startswith("```"):
                if cur is None:
                    cur = [line[3:].strip()]
                else:
                    out.append((cur[0], "\n".join(cur[1:]) + "\n"))
                    cur = None
            elif cur is not None:
                cur.append(line)
        return [text for kind, text in out if kind == lang]

    def test_minimal_example_passes(self):
        j = json.loads(self.blocks("json")[0])
        tpls = {s["id"]: "書いてください。" for s in j["steps"]}
        self.assertEqual(FW.check(j, tpls), [])
        self.assertEqual(FW.dry_run(j, tpls, "h3")["prompts"], 3)
        self.assertEqual({s["output"] for s in j["steps"] if s.get("output")}, {k for k, v in FW.SOCKETS.items() if v["required"]})   # 例は必須の受け口だけ
        for out, sk in FW.SOCKETS.items():                              # 受け口の表は本体の一覧と同じ
            self.assertIn(f"| `{out}` | {sk['name']} | {'必須' if sk['required'] else '任意'} |", self.DOC)

    def test_answer_examples_are_read(self):
        pj = FW.test_project("doc")
        pj["settings"]["length_free"] = True
        ep = pj["episodes"][0]
        js = self.blocks("json")                                       # 答えの例は中身の頭で選ぶ（文書に設定の欄の断片の例が増えて、並びの番号がずれた）
        assets, acting, review = (json.loads(next(x for x in js if x.startswith(h))) for h in ('{"characters"', '[{"id"', '{"background"'))
        assets["characters"].append({"id": "mizuki", "name_ja": "白石美月"})
        FW.apply_assets(pj, ep, assets)
        self.assertTrue(P.find_asset(pj, "ren:coat"))
        table = next(b for b in self.blocks("") if b.startswith("## 1 "))
        timed = FW.time_beats(pj, ep, table)
        self.assertRegex(timed, r"### ビート 1｜[\d.]+秒")                 # 秒は本体が数える
        FW.apply_beats(pj, ep, timed)
        lines = ep["scenes"][0]["lines"]
        self.assertEqual([(l["kind"], l.get("char"), l.get("via")) for l in lines],
                         [("action", None, None), ("line", "真壁蓮", None), ("line", "白石美月", P.VIA_INNER)])
        self.assertEqual(ep["scenes"][0]["location_id"], "beach")
        FW.apply_fill(pj, ep, json.dumps(acting + [{"id": "0-2", "speech": "ほんとうわうれしいのに。", "to": "視聴者"}], ensure_ascii=False))
        self.assertEqual(lines[1]["speech"], "うけとってくれ。")
        prompt = next(b for b in self.blocks("") if b.startswith("### ビート 1｜6秒"))
        FW.apply_prompts(pj, ep, prompt)
        self.assertTrue(pj["cuts"][0]["prompt_en"].startswith("[Shot 1 · 0-3s"))
        self.assertEqual(FW.review_decision(FW.parse_review(json.dumps(review)))["result"], "ok")
        eps = FW.design_episodes(next(b for b in self.blocks("") if b.startswith("| 話・題")))
        self.assertEqual([(e["n"], e["title"]) for e in eps], [(1, "指輪を返す"), (2, "電話の主")])
