"""管理画面からフレームワークを足す・隠す・取り出す。
確かめること：①取り出した zip を別の名前で足すと選べる（既定にはならない）②元からある名前・画面の名前は使えない ③同じ名前で足すと次の版
④隠すと選べないが中身は読める ⑤古い版（規格の無い形）の zip も足せる ⑥Mac の余計なファイルは無視・リンクや外を指す名前は断る
⑦規格に合わない・本体に無いモデルの物は理由付きで断る ⑧一覧は今の Motto Studio での点検を毎回出す"""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW
from motto_studio import llm as L
from tests import fw_fixture
from tests.fw_fixture import BUILTIN, FIXTURE


def zip_of(files, top="x/"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, text in files.items():
            z.writestr(top + name if not name.startswith("__") else name, text)
    return b.getvalue()


def spine_files():
    _, data = FW.export_zip(BUILTIN)
    z = zipfile.ZipFile(io.BytesIO(data))
    return {i.filename.split("/")[-1]: z.read(i).decode("utf-8") for i in z.infolist()}


class Add(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(FW, "ADDED", Path(self.tmp.name) / "added")
        self.p.start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(L, "account_for", lambda *a, **k: "acc1").start()       # 鍵の要る送り先のアカウントがあるサーバー（unready を空にする）
        mock.patch.object(L, "get_account", lambda aid: {"id": aid, "name": "試し", "enabled": True, "has_key": True}).start()
        self.user = {"id": "u1", "name": "池本"}

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_add_list_default_hide(self):
        _, data = FW.export_zip(BUILTIN)
        r = FW.add_from_zip(data, "kai", user=self.user, note="試し", title_name="Kai")
        self.assertEqual((r["id"], r["version"], r["unready"]), ("kai_v1.0", "1.0", []))
        ls = FW.list_frameworks()
        self.assertFalse(ls[0]["added"])                              # 既定（先頭）は元からある版のまま
        self.assertEqual(ls[-1]["id"], "kai_v1.0")
        self.assertTrue(ls[-1]["added"])
        self.assertEqual(FW.get("kai_v1.0")["title"], "Kai v1.0 [GPT-6.2 Sol･medium]")
        self.assertEqual(FW.get("kai_v1.0")["templates"], FW.get(BUILTIN)["templates"])
        rows = [x for x in FW.admin_list() if x["id"] == "kai_v1.0"]
        self.assertEqual(len(rows), 1)                                 # 足した版を「同じ id が元からある」の行で重ねて出さない
        row = rows[0]
        self.assertEqual((row["by_name"], row["note"], row["problems"], row["hidden"]), ("池本", "試し", [], False))
        self.assertEqual(list(FW.ADDED.glob(".tmp*")), [])             # 一時フォルダは残さない
        FW.set_hidden("kai_v1.0", True)
        self.assertNotIn("kai_v1.0", [x["id"] for x in FW.list_frameworks()])
        self.assertTrue(FW.is_hidden("kai_v1.0"))
        self.assertIsNotNone(FW.get("kai_v1.0"))                       # 作っている作品は読める
        FW.set_hidden("kai_v1.0", False)
        self.assertIn("kai_v1.0", [x["id"] for x in FW.list_frameworks()])
        with self.assertRaises(ValueError):
            FW.set_hidden("no_such_v1.0", True)                        # 無い版は隠せない

    def test_hide_builtin_and_standard(self):
        """元からある版と「標準（今の全自動）」も隠せる。既定（先頭）と工場は隠していない一番新しい版"""
        fw_fixture.install(self, builtin=True, added=False)            # 先頭を隠したときに既定になれる版（固定の版）も元からある版に置く
        top = FW.list_frameworks()[0]["id"]
        FW.set_hidden(top, True)
        try:
            ids = [x["id"] for x in FW.list_frameworks()]
            self.assertNotIn(top, ids)
            self.assertTrue(FW.is_hidden(top))
            self.assertIsNotNone(FW.get(top))                          # 作っている作品は読める
            self.assertEqual(FW.default_for("short")["id"], [x["id"] for x in FW.list_frameworks() if not x["no_default"]][0])     # 既定は次の版（no_default の版＝DramaSkills は飛ばす）
            self.assertIn(top, [x["id"] for x in FW.list_frameworks(include_hidden=True)])   # 管理画面の ② の「表示」には出す
            self.assertTrue([x for x in FW.admin_list() if x["id"] == top][0]["hidden"])
        finally:
            FW.set_hidden(top, False)
        self.assertEqual(FW.list_frameworks()[0]["id"], top)
        self.assertFalse(FW.standard_hidden())
        FW.set_hidden(FW.STANDARD, True)
        self.assertTrue(FW.standard_hidden())
        FW.set_hidden(FW.STANDARD, False)
        self.assertFalse(FW.standard_hidden())

    def test_names(self):
        _, data = FW.export_zip(BUILTIN)
        for name, title, want in (("spine-terra", "X", "元からあるフレームワークと同じ"), ("kai", None, "画面に出る名前「Spine」"),
                                  ("a_v2", "X", "英数字"), ("日本語", "X", "英数字"), ("", "X", "英数字")):
            with self.assertRaises(ValueError) as cm:
                FW.add_from_zip(data, name, title_name=title)
            self.assertIn(want, str(cm.exception), name)

    def test_next_version(self):
        files = spine_files()
        FW.add_from_zip(zip_of(files), "kai", title_name="Kai")
        with self.assertRaises(ValueError) as cm:
            FW.add_from_zip(zip_of(files), "kai", title_name="Kai")
        self.assertIn("変わっていません", str(cm.exception))
        files["B.md"] += "\n短く書く。"
        self.assertEqual(FW.add_from_zip(zip_of(files), "kai", title_name="Kai")["id"], "kai_v1.1")   # 依頼文の文だけ＝小

    def test_legacy_zip(self):
        j = json.loads((FIXTURE / "framework.json").read_text(encoding="utf-8"))   # 規格の無い古い形（spec も受け口も書かない。受け口は段の名前で決まる）
        j.pop("spec")
        for st in j["steps"]:
            st.pop("output", None)
        files = {p.name: p.read_text(encoding="utf-8") for p in FIXTURE.glob("*.md")}
        files["framework.json"] = json.dumps(j, ensure_ascii=False)
        r = FW.add_from_zip(zip_of(files), "old", title_name="Old")
        self.assertEqual(json.loads((FW.ADDED / r["id"] / "framework.json").read_text(encoding="utf-8"))["spec"], FW.SPEC)

    def test_zip_shapes(self):
        files = spine_files()
        flat = dict(files, **{"__MACOSX/._x": "", ".DS_Store": ""})
        self.assertEqual(FW.add_from_zip(zip_of(flat, top=""), "flat", title_name="Flat")["id"], "flat_v1.0")   # フォルダが無くても・Mac の余計な物は無視
        for bad, want in ((dict(files, **{"run.py": "x"}), "使えないファイル"), ({"a.md": "x"}, "framework.json がありません")):
            with self.assertRaises(ValueError) as cm:
                FW.add_from_zip(zip_of(bad), "bad", title_name="Bad")
            self.assertIn(want, str(cm.exception))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("x/framework.json", files["framework.json"])
            z.writestr("x/../evil.md", "x")
        with self.assertRaises(ValueError) as cm:
            FW.add_from_zip(b.getvalue(), "bad", title_name="Bad")
        self.assertIn("名前が正しくありません", str(cm.exception))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("x/framework.json", files["framework.json"])
            info = zipfile.ZipInfo("x/A.md")
            info.external_attr = 0o120777 << 16                          # リンク
            z.writestr(info, "/etc/passwd")
        with self.assertRaises(ValueError) as cm:
            FW.add_from_zip(b.getvalue(), "bad", title_name="Bad")
        self.assertIn("リンク", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            FW.add_from_zip(b"not a zip", "bad")
        self.assertIn("zip のファイルではありません", str(cm.exception))
        self.assertEqual(list(FW.ADDED.glob("bad*")), [])

    def test_refused_with_reasons(self):
        files = fw_fixture.files()                                     # ルートの無い版（段を抜くとルートの点検が先に言う）
        j = json.loads(files["framework.json"])
        j["steps"] = [s for s in j["steps"] if s.get("output") != "beats"]
        j["steps"][0]["model"] = {"provider": "nothing9", "model": "claude-sonnet-5-5"}
        with self.assertRaises(ValueError) as cm:
            FW.add_from_zip(zip_of(dict(files, **{"framework.json": json.dumps(j, ensure_ascii=False)})), "bad", title_name="Bad")
        msg = str(cm.exception)
        for want in ("足せません", "必須の受け口「ビート表」（beats）", "nothing9"):
            self.assertIn(want, msg)

    def test_list_rechecks(self):
        FW.add_from_zip(zip_of(spine_files()), "kai", title_name="Kai")
        p = FW.ADDED / "kai_v1.0" / "framework.json"
        j = json.loads(p.read_text(encoding="utf-8"))
        j["steps"][0]["model"]["provider"] = "retired1"                # あとで本体から送り先が外れた
        p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
        row = next(x for x in FW.admin_list() if x["id"] == "kai_v1.0")
        self.assertTrue(any("retired1" in x for x in row["problems"]))

    def test_builtin_wins_same_id(self):
        d = FW.ADDED / BUILTIN
        d.mkdir(parents=True)
        (d / "framework.json").write_text('{"spec": 1, "name": "偽物", "steps": []}', encoding="utf-8")
        self.assertEqual(FW.get(BUILTIN)["name"], "Spine")
        self.assertTrue(any(x["shadowed"] for x in FW.admin_list() if x["id"] == BUILTIN))
        self.assertEqual([x["id"] for x in FW.list_frameworks()].count(BUILTIN), 1)

    def test_no_alias_in_added(self):
        d = FW.ADDED / "fake_v1.0"
        d.mkdir(parents=True)
        (d / "framework.json").write_text('{"alias_of": "%s"}' % BUILTIN, encoding="utf-8")
        self.assertIsNone(FW.get("fake_v1.0"))                         # 足した版から別の版へのつなぎは作らせない


if __name__ == "__main__":
    unittest.main()
