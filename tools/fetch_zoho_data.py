"""
tools/fetch_zoho_data.py – CLI tool to fetch Zoho Books data.

Usage:
    python tools/fetch_zoho_data.py --org-id 60027116474 --from 2024-04-01 --to 2024-03-31
    python tools/fetch_zoho_data.py --from-env     # uses ZOHO_ORG_ID from env file
"""

import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.integrations.zoho_books import ZohoBooksClient
from src.models.database import get_db
from src.utils.logger import get_logger

logger = get_logger("fetch_zoho_data")


def main():
    parser = argparse.ArgumentParser(description="Fetch Zoho Books data into local DB")
    group  = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--org-id",    help="Zoho organisation ID (must be saved in DB)")
    group.add_argument("--from-env",  action="store_true",
                       help="Use org ID from ZOHO_ORG_ID environment variable")
    parser.add_argument("--from",  dest="date_from", default=None,
                        help="Start date YYYY-MM-DD (optional)")
    parser.add_argument("--to",    dest="date_to",   default=None,
                        help="End date   YYYY-MM-DD (optional)")
    parser.add_argument("--no-details", action="store_true",
                        help="Skip per-bill detail API call (faster, less tax data)")
    args = parser.parse_args()

    db = get_db()

    if args.from_env:
        import config
        org_id = config.DEFAULT_ZOHO_ORG_ID
        if not org_id:
            print("ZOHO_ORG_ID not set in env file.")
            sys.exit(1)
        client = ZohoBooksClient.from_env()
    else:
        org_id = args.org_id
        client = ZohoBooksClient.from_db(org_id)

    print(f"Fetching Bills and Vendor Credits for org {org_id}…")
    print(f"  Date range: {args.date_from or 'all'} → {args.date_to or 'all'}")

    run_id = db.log_fetch({
        "log_type":        "zoho_fetch",
        "org_id":          org_id,
        "company_gstin":   client.company_gstin,
        "period_from":     args.date_from,
        "period_to":       args.date_to,
        "ret_period":      None,
        "records_fetched": 0,
        "status":          "running",
        "error_message":   None,
    })

    try:
        bills   = client.fetch_all_purchase_bills(
            date_from=args.date_from, date_to=args.date_to,
            run_id=run_id, fetch_details=not args.no_details,
        )
        credits = client.fetch_all_vendor_credits(
            date_from=args.date_from, date_to=args.date_to,
            run_id=run_id, fetch_details=not args.no_details,
        )

        for b in bills:
            db.upsert_purchase_bill(b)
        for c in credits:
            db.upsert_vendor_credit(c)

        db.execute(
            "UPDATE fetch_logs SET records_fetched=?, status='success' WHERE id=?",
            (len(bills) + len(credits), run_id),
        )
        print(f"\n✓ Done: {len(bills)} bills, {len(credits)} vendor credits stored.")

    except Exception as exc:
        db.execute(
            "UPDATE fetch_logs SET status='error', error_message=? WHERE id=?",
            (str(exc), run_id),
        )
        print(f"\n✗ Error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
