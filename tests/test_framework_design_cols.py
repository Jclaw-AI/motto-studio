"""フレームワークの設計の全話の表：列の見出しが「原作の章」でも読む（試験場の今月今夜：答えが「原作の使う所」でなく「原作の章」と書き、3 回とも読めず止まった）"""
import unittest

from motto_studio import framework as FW

DESIGN = """## 全話の表

| 話・題 | 原作の章 | つかみ：最初の5秒 | 山場・観客の感情 | 反転 | 引き：最後の画／最後のセリフ | 主な舞台・人物 |
|---|---|---|---|---|---|---|
| **1　三百万円の男** | 1・3〈冒頭のみ先出し〉 | 指輪 | 名刺 | 依存 | 顔 | 屋敷 |
| **2　恩人の指輪** | 1末・2 | 電話 | 再会 | 嘘 | 顔 | 公園 |
| **3　言えない理由** | 2・3・4〈第10話の前へ〉 | 楽譜 | チョコ | 母 | 指 | 白石家 |
"""


class DesignColumns(unittest.TestCase):
    def test_episodes_from_chapter_column(self):
        eps = FW.design_episodes(DESIGN)
        self.assertEqual([(e["n"], e["title"]) for e in eps], [(1, "三百万円の男"), (2, "恩人の指輪"), (3, "言えない理由")])

    def test_bare_chapter_numbers(self):
        self.assertEqual(FW.design_chapters(DESIGN, 1), [1, 3])
        self.assertEqual(FW.design_chapters(DESIGN, 2), [1, 2])
        self.assertEqual(FW.design_chapters(DESIGN, 3), [2, 3, 4])                 # 〈〉の中の「第10話」は章にしない

    def test_old_column_still_read(self):
        old = DESIGN.replace("原作の章", "原作の使う所").replace("1・3〈冒頭のみ先出し〉", "第1章・第3章")
        self.assertEqual(FW.design_chapters(old, 1), [1, 3])


if __name__ == "__main__":
    unittest.main()
