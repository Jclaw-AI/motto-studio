"""費用の統計は定価で数える（サブスク・月額・自前の機械の 0 の行も meta.equiv_usd で）。額度は実際に払う額のまま"""
import unittest

from tests.test_db_auth import fresh_dir

from motto_studio import usage as U  # noqa: E402


class ListPrice(unittest.TestCase):
    def setUp(self):
        fresh_dir()

    def test_report_counts_list_price_totals_keep_billed(self):
        U.record("gen.video", 1.0, user="amy", project="p1", provider="openai", meta={"seconds": 8}, mode="real")
        U.record("ai.assist.review", 0.0, user="amy", project="p1", provider="anthropic", meta={"equiv_usd": 0.5}, mode="real")
        U.record("gen.video", 0.0, user="amy", project="p1", provider="plugin", meta={"equiv_usd": 0.25}, mode="real")
        r = U.report(mode="real")
        self.assertEqual((r["totals"]["usd"], r["totals"]["billed"]), (1.75, 1.0))
        self.assertEqual(sorted(x["usd"] for x in r["rows"]), [0.25, 0.5, 1.0])
        self.assertEqual(U.totals("amy")["usd"], 1.0)                      # 額度は払う額


if __name__ == "__main__":
    unittest.main()
