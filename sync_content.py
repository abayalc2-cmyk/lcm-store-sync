"""Copy the International store's changes into LCM Pak.

    python sync_content.py                     test: lists every change it would make, changes nothing
    python sync_content.py --apply             makes the changes
    python sync_content.py --only products     only some parts (files, definitions, products, collections, pages,
                                               blogs, menus, redirects; several with commas)
"""
import argparse
import sys
import time

from lcm_sync.content import PARTS, ContentSync
from lcm_sync.report import Report
from lcm_sync.shopify import connect


def main():
    ap = argparse.ArgumentParser(description="Copy the International store's changes into LCM Pak")
    ap.add_argument("--apply", action="store_true", help="make the changes (without it: test only)")
    ap.add_argument("--only", default="all", help="all, or some of: " + ", ".join(PARTS))
    ap.add_argument("--replace-variants", action="store_true",
                    help="where the two stores have different variants, make LCM Pak's the same (its old variants are deleted)")
    args = ap.parse_args()
    parts = PARTS if args.only in ("", "all") else tuple(p.strip() for p in args.only.split(","))
    unknown = [p for p in parts if p not in PARTS]
    if unknown:
        sys.exit(f"Unknown part: {', '.join(unknown)}. Use: all, {', '.join(PARTS)}")
    started = time.time()
    main_store, pak = connect()
    print(f"International: {main_store.domain}  ->  LCM Pak: {pak.domain}  ({'APPLY' if args.apply else 'TEST, nothing will be changed'})")
    report = Report("output/content_report.csv", "Content sync")
    ContentSync(main_store, pak, report, apply=args.apply, replace_variants=args.replace_variants).run(parts)
    report.save(args.apply)
    print(f"Finished in {int(time.time() - started) // 60} min {int(time.time() - started) % 60} s. Report: output/content_report.csv")


if __name__ == "__main__":
    main()
