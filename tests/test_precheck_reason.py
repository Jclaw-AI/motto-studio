"""生成前の検証エラーで順番待ちのビートを失敗にするとき、ビート番号の付かないエラーも理由に出す（今月今夜_原作）"""
import unittest
from unittest import mock

from motto_studio import video as V
from motto_studio import project as P


class PrecheckReasonTest(unittest.TestCase):
    def test_scene_error_shown_in_reason(self):
        e1 = {"id": "q1", "status": "waiting"}                         # 順番待ちの要素
        e2 = {"id": "q2", "status": "waiting"}
        c1 = {"n": 1, "episode": "ep1", "characters": [], "video": {"pending": [e1]}}
        c2 = {"n": 2, "episode": "ep1", "characters": [], "video": {"pending": [e2]}}
        pj = {"slug": "x", "settings": {}, "episodes": [{"id": "ep1", "n": 1}], "cuts": [c1, c2]}
        errs = ["第 1 話 シーン 1: ビート 2 が 3 秒で、動画生成モデルの最短 4 秒より短い", "カット 2: 秒数 3 が範囲外です"]
        with mock.patch.object(P, "validate", return_value=(errs, [])), \
             mock.patch.object(V, "waiting_entries", return_value=[(c1, e1), (c2, e2)]), \
             mock.patch.object(V, "targets_for", return_value=[c1, c2]), \
             mock.patch.object(P, "refresh_video_status"), \
             mock.patch.object(V, "_save_video"):
            self.assertEqual(V.generate(pj, waiting_ids={"q1", "q2"}), 1)
        self.assertEqual(e1["status"], "failed")
        self.assertIn("ビート 2 が 3 秒", e1["error"])                 # ビート 1 にも話・シーンのエラーが出る（前は空）
        self.assertNotIn("カット 2:", e1["error"])                     # ほかのビートのエラーは出さない
        self.assertIn("カット 2: 秒数 3", e2["error"])                 # 自分のエラーが先
        self.assertTrue(e2["error"].index("カット 2:") < e2["error"].index("第 1 話"))


if __name__ == "__main__":
    unittest.main()
