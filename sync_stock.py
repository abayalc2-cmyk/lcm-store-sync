"""Two-way stock between the International store and LCM Pak (matched by SKU).

    python sync_stock.py            test: lists the stock it would set, changes nothing
    python sync_stock.py --apply    sets the stock in both stores
"""
import argparse
import os
import time

from lcm_sync.report import Report
from lcm_sync.shopify import connect
from lcm_sync.stock import StockSync


def main():
    ap = argparse.ArgumentParser(description="Two-way stock between the two stores")
    ap.add_argument("--apply", action="store_true", help="set the stock (without it: test only)")
    args = ap.parse_args()
    started = time.time()
    main_store, pak = connect()
    report = Report("output/stock_report.csv", "Stock sync")
    StockSync(main_store, pak, report, apply=args.apply, run_id=os.environ.get("GITHUB_RUN_ID")).run()
    report.save(args.apply)
    print(f"Finished in {int(time.time() - started)} s.")


if __name__ == "__main__":
    main()
