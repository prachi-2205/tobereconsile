"""
tools/process_gstr2b.py – CLI tool to import a GSTR-2B JSON file.

Usage:
    python tools/process_gstr2b.py --gstin 27AABCU9603R1ZX --file /path/to/gstr2b.json
    python tools/process_gstr2b.py --gstin 27AABCU9603R1ZX --file /path/to/gstr2b.json --no-overwrite
"""

import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.integrations.gstr2b_processor import GSTR2BProcessor
from src.utils.logger import get_logger

logger = get_logger("process_gstr2b")


def main():
    parser = argparse.ArgumentParser(description="Import GSTR-2B JSON into local DB")
    parser.add_argument("--gstin", required=True, help="Company GSTIN (recipient)")
    parser.add_argument("--file",  required=True, help="Path to the GSTR-2B JSON file")
    parser.add_argument("--no-overwrite", action="store_true",
                        help="Do not delete existing data for the period before importing")
    args = parser.parse_args()

    if not os.path.exists(args.file):
        print(f"File not found: {args.file}")
        sys.exit(1)

    print(f"Processing GSTR-2B for GSTIN {args.gstin}…")
    print(f"  File: {args.file}")

    try:
        proc = GSTR2BProcessor()
        b2b_cnt, cdn_cnt = proc.process_file(
            file_path     = args.file,
            company_gstin = args.gstin.upper().strip(),
            overwrite     = not args.no_overwrite,
        )
        print(f"\n✓ Done: {b2b_cnt} B2B invoices, {cdn_cnt} credit/debit notes imported.")
    except Exception as exc:
        print(f"\n✗ Error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
