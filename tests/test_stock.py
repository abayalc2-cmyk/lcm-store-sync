"""Two-way stock, offline, with pretend stores."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lcm_sync.report import Report  # noqa: E402
from lcm_sync.stock import StockSync  # noqa: E402
from tests.fakes import FakeShop  # noqa: E402


def variant(sku, qty, item, tracked=True):
    return {"sku": "", "title": sku, "product": {"handle": "stone-abaya", "status": "ACTIVE"},
            "inventoryItem": {"id": item, "tracked": tracked, "inventoryLevel": {"quantities": [{"name": "available", "quantity": qty}]}}}


def stores(main_qty, pak_qty):
    loc = [{"id": "L1", "name": "Shop location", "isActive": True, "fulfillsOnlineOrders": True}]
    main = FakeShop("International", {"locations": loc, "variants": [variant(s, q, f"M-{s}") for s, q in main_qty.items()]})
    pak = FakeShop("LCM Pak", {"locations": loc, "variants": [variant(s, q, f"P-{s}") for s, q in pak_qty.items()]})
    return main, pak


def qty(shop):
    return {v["title"]: v["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] for v in shop.data["variants"]}


def run(main, pak, apply=True):
    report = Report(os.path.join(tempfile.mkdtemp(), "r.csv"), "t", log=lambda *a: None)
    StockSync(main, pak, report, apply=apply, log=lambda *a: None).run()
    return report.rows


class StockTests(unittest.TestCase):
    def test_first_run_uses_the_main_store_numbers(self):
        main, pak = stores({"A": 5, "B": 2}, {"A": 3, "B": 2})
        run(main, pak)
        self.assertEqual(qty(pak), {"A": 5, "B": 2})
        self.assertEqual(qty(main), {"A": 5, "B": 2})

    def test_a_sale_in_each_store_counts_once_each(self):
        main, pak = stores({"A": 5}, {"A": 5})
        run(main, pak)  # remembers 5
        main.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 4  # sold 1 in main
        pak.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 3   # sold 2 in Pak
        run(main, pak)
        self.assertEqual(qty(main), {"A": 2})
        self.assertEqual(qty(pak), {"A": 2})
        run(main, pak)  # nothing new: nothing changes
        self.assertEqual((qty(main), qty(pak)), ({"A": 2}, {"A": 2}))

    def test_restock_in_pak_reaches_main(self):
        main, pak = stores({"A": 1}, {"A": 1})
        run(main, pak)
        pak.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 11
        run(main, pak)
        self.assertEqual(qty(main), {"A": 11})

    def test_a_sale_during_the_write_is_counted_next_run(self):
        main, pak = stores({"A": 5}, {"A": 5})
        run(main, pak)
        main.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 4  # main sold 1
        pak.stale.add("P-A")  # Pak sells 1 while we write: our write there is refused
        run(main, pak)
        self.assertEqual(qty(main), {"A": 4})
        pak.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 4  # the Pak sale (5 -> 4)
        run(main, pak)
        self.assertEqual((qty(main), qty(pak)), ({"A": 3}, {"A": 3}))

    def test_oversold_goes_to_zero_and_is_reported(self):
        main, pak = stores({"A": 1}, {"A": 1})
        run(main, pak)
        main.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 0
        pak.data["variants"][0]["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 0
        rows = run(main, pak)
        self.assertEqual((qty(main), qty(pak)), ({"A": 0}, {"A": 0}))
        self.assertTrue(any(r[2] == "Oversold" for r in rows))

    def test_test_mode_writes_nothing_and_unmatched_skus_are_listed(self):
        main, pak = stores({"A": 5, "ONLY-MAIN": 1}, {"A": 3})
        rows = run(main, pak, apply=False)
        self.assertEqual(pak.calls, [])
        self.assertEqual(main.calls, [])
        self.assertTrue(any(r[1] == "stone-abaya|only main" and r[2] == "Only in International" for r in rows))

    def test_matched_by_product_and_name_ignoring_capitals_and_hyphens(self):
        main, pak = stores({"Mustard Gold / S": 4}, {"mustard-gold / s": 9})
        run(main, pak)
        self.assertEqual(qty(pak), {"mustard-gold / s": 4})

    def test_memory_saved_in_pak(self):
        main, pak = stores({"A": 5}, {"A": 5})
        run(main, pak)
        self.assertEqual(json.loads(pak.data["metaobjects"]["stock-0"]), {"stone-abaya|a": [5, 5, 5]})


if __name__ == "__main__":
    unittest.main()
