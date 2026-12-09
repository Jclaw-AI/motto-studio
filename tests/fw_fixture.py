"""試験用の固定のフレームワーク（tests/fixtures/spine_v6）を使う道具。
元からある版（templates/frameworks）は入れ替わるので、段の並びや依頼文の中身に頼る試験はこの固定の版で流す"""
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from motto_studio import framework as FW

FIXTURE = Path(__file__).parent / "fixtures" / "spine_v6"
FID = "spinefix_v6.0"                 # 一時の置き場に置いたときの版の id
BUILTIN = "spine-terra_v11.1"         # 元からある Spine（中身の決まった値に頼らない試験だけが使う）


def fixture():
    """固定のフレームワークの中身（FW.get と同じ形。置き場には置かない）"""
    j, t = FW._read_dir(FIXTURE)
    return dict(j, templates=t, id="spine_v6")


def install(test, did=FID, alias=None, builtin=False, added=True):
    """固定のフレームワークを一時の「元からある版」の置き場に置き、FW.ROOT・FW.ADDED をそこへ向ける（test の後片付けで戻す）→ 版の id。
    alias＝古い名前（alias_of のつなぎ）も置く。builtin＝本物の元からある版も一緒に置く。added=False＝FW.ADDED は向け直さない（試験が自分で向けているとき）"""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name) / "frameworks"
    root.mkdir()
    if builtin:
        for d in FW.ROOT.glob("*/framework.json"):
            shutil.copytree(d.parent, root / d.parent.name)
    shutil.copytree(FIXTURE, root / did)
    if alias:
        (root / alias).mkdir()
        (root / alias / "framework.json").write_text(json.dumps({"alias_of": did}), encoding="utf-8")
    for p in [mock.patch.object(FW, "ROOT", root)] + ([mock.patch.object(FW, "ADDED", Path(tmp.name) / "added")] if added else []):
        p.start()
        test.addCleanup(p.stop)
    return did


def files():
    """固定のフレームワークのファイル {名前: 中身}（zip にして足す試験用）"""
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(FIXTURE.iterdir()) if p.is_file()}
