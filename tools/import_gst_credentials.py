"""
tools/import_gst_credentials.py

Reads the 'GST Credentials.xlsx' file and imports all GSTINs +
portal credentials into the encrypted database.

Columns expected in the Excel:
  S.No | Trade Name | GSTIN | State | ... | User Id | Password

Usage:
    python tools/import_gst_credentials.py
    python tools/import_gst_credentials.py --file "path/to/other.xlsx"
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl

from src.auth.credential_manager import get_credential_manager
from src.models.database import get_db
from src.utils.logger import get_logger

logger = get_logger("import_gst_credentials")

# Map state name → 2-digit GST state code
STATE_CODES = {
    "jammu and kashmir": "01", "j&k": "01",
    "himachal pradesh": "02", "himachal": "02",
    "punjab": "03",
    "chandigarh": "04",
    "uttarakhand": "05",
    "haryana": "06",
    "delhi": "07",
    "rajasthan": "08",
    "uttar pradesh": "09", "up": "09",
    "bihar": "10",
    "sikkim": "11",
    "arunachal pradesh": "12",
    "nagaland": "13",
    "manipur": "14",
    "mizoram": "15",
    "tripura": "16",
    "meghalaya": "17",
    "assam": "18",
    "west bengal": "19",
    "jharkhand": "20",
    "odisha": "21",
    "chhattisgarh": "22",
    "madhya pradesh": "23", "mp": "23",
    "gujarat": "24",
    "daman and diu": "25",
    "dadra and nagar haveli": "26",
    "maharashtra": "27",
    "andhra pradesh": "28",
    "karnataka": "29",
    "goa": "30",
    "lakshadweep": "31",
    "kerala": "32",
    "tamil nadu": "33",
    "puducherry": "34",
    "andaman and nicobar": "35",
    "telangana": "36",
    "andhra pradesh (new)": "37",
    "ladakh": "38",
}


def get_state_code(state_name: str, gstin: str) -> str:
    """Return 2-digit state code from state name or GSTIN prefix."""
    if gstin and len(gstin) >= 2:
        return gstin[:2]
    if state_name:
        return STATE_CODES.get(state_name.strip().lower(), "")
    return ""


def import_from_excel(file_path: str, dry_run: bool = False) -> int:
    """
    Read Excel and upsert all GSTIN rows into the database.
    Returns number of records imported.
    """
    db  = get_db()
    cm  = get_credential_manager()

    wb  = openpyxl.load_workbook(file_path, data_only=True)
    ws  = wb.active

    # Discover header row
    headers = []
    header_row_idx = 1
    for row in ws.iter_rows(min_row=1, max_row=3, values_only=True):
        if any(str(c or "").strip().lower() in ("gstin", "gst no", "gstin no") for c in row):
            headers = [str(c or "").strip().lower() for c in row]
            break
        header_row_idx += 1

    if not headers:
        raise ValueError("Could not find header row with 'GSTIN' column in the Excel file.")

    # Column index helpers (case-insensitive fuzzy)
    def col(names):
        for n in names:
            for i, h in enumerate(headers):
                if n.lower() in h:
                    return i
        return None

    idx_sno        = col(["s.no", "sno", "sr"])
    idx_trade      = col(["trade name", "company", "entity", "name"])
    idx_gstin      = col(["gstin"])
    idx_state      = col(["state"])
    idx_username   = col(["user id", "username", "user name", "login"])
    idx_password   = col(["password", "pwd", "pass"])

    if idx_gstin is None:
        raise ValueError("GSTIN column not found in header row.")

    imported = 0
    skipped  = 0

    for row in ws.iter_rows(min_row=header_row_idx + 1, values_only=True):
        # Skip blank rows
        if not any(row):
            continue

        gstin      = str(row[idx_gstin] or "").upper().strip() if idx_gstin is not None else ""
        trade_name = str(row[idx_trade] or "").strip()         if idx_trade is not None else ""
        state      = str(row[idx_state] or "").strip()         if idx_state is not None else ""
        username   = str(row[idx_username] or "").strip()      if idx_username is not None else ""
        password   = str(row[idx_password] or "").strip()      if idx_password is not None else ""

        # Basic GSTIN validation (15 chars, starts with digit)
        if not gstin or len(gstin) != 15 or not gstin[0].isdigit():
            skipped += 1
            continue

        state_code = get_state_code(state, gstin)

        if dry_run:
            print(f"  [DRY RUN] Would import: {gstin} | {trade_name} | {state} | user={username}")
            imported += 1
            continue

        db.upsert_gst_gstin({
            "gstin":        gstin,
            "trade_name":   trade_name,
            "state_code":   state_code,
            "username_enc": cm.encrypt(username),
            "password_enc": cm.encrypt(password),
            "notes":        f"State: {state}",
        })
        imported += 1
        logger.info("Imported GSTIN: %s | %s | %s", gstin, trade_name, state)

    print(f"\nDone: Imported {imported} GSTINs  ({skipped} skipped - invalid/blank rows)")
    return imported


def main():
    parser = argparse.ArgumentParser(description="Import GST credentials from Excel")
    parser.add_argument(
        "--file",
        default=os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "GST Credentials.xlsx",
        ),
        help="Path to Excel file (default: GST Credentials.xlsx in project root)",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be imported without writing to DB")
    args = parser.parse_args()

    print(f"Reading credentials from: {args.file}")
    try:
        import_from_excel(args.file, dry_run=args.dry_run)
    except Exception as exc:
        print(f"\nERROR: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
