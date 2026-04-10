"""
tools/run_reconciliation.py – CLI reconciliation runner.

Usage:
    python tools/run_reconciliation.py --gstin 27AABCU9603R1ZX --period 032024
    python tools/run_reconciliation.py --gstin 27AABCU9603R1ZX --period 032024 --from 2024-03-01 --to 2024-03-31
"""

import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.reconciliation.engine import ReconciliationEngine
from src.export.excel_exporter import ExcelExporter
from src.models.database import get_db
from src.utils.logger import get_logger
import config

logger = get_logger("run_reconciliation")


def main():
    parser = argparse.ArgumentParser(description="Run GSTR-2B reconciliation")
    parser.add_argument("--gstin",    required=True, help="Company GSTIN")
    parser.add_argument("--period",   required=True, help="GSTR-2B return period (MMYYYY, e.g. 032024)")
    parser.add_argument("--from",  dest="date_from", default=None, help="Books date from (YYYY-MM-DD)")
    parser.add_argument("--to",    dest="date_to",   default=None, help="Books date to   (YYYY-MM-DD)")
    parser.add_argument("--export",   action="store_true", help="Also export to Excel after reconciliation")
    args = parser.parse_args()

    print(f"Running reconciliation for GSTIN {args.gstin}, period {args.period}…")

    try:
        engine = ReconciliationEngine()
        run_id = engine.run(
            company_gstin = args.gstin.upper().strip(),
            ret_period    = args.period.strip(),
            date_from     = args.date_from,
            date_to       = args.date_to,
        )

        db  = get_db()
        row = db.fetchone("SELECT * FROM recon_runs WHERE id=?", (run_id,))

        print(f"\n✓ Reconciliation complete – Run #{run_id}")
        print(f"  Matched:           {row['matched']}")
        print(f"  Missing in GSTR-2B:{row['missing_in_2b']}")
        print(f"  Missing in Books:  {row['missing_in_books']}")
        print(f"  Mismatched:        {row['mismatched']}")

        if args.export:
            from datetime import datetime
            rows    = db.get_recon_results(run_id)
            fname   = f"GSTR2B_Reco_{args.gstin}_{args.period}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
            outpath = str(config.EXPORTS_DIR / fname)
            ExcelExporter().export(rows, outpath, args.gstin, args.period, row)
            db.update_recon_run_export(run_id, outpath)
            print(f"\n  Excel exported to: {outpath}")

    except Exception as exc:
        print(f"\n✗ Error: {exc}")
        import traceback; traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
