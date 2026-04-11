"""
Central configuration for the GST Reconciliation application.
All paths, API settings, and app constants live here.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# ── Base paths ──────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent

# Load .env first, fall back to the existing 'env' file
_env_file = BASE_DIR / ".env"
if not _env_file.exists():
    _env_file = BASE_DIR / "env"
load_dotenv(_env_file)

# ── Data directories ─────────────────────────────────────────────────────────
DATA_DIR      = BASE_DIR / "data"
GSTR2B_DIR    = DATA_DIR / "gstr2b"
EXPORTS_DIR   = DATA_DIR / "exports"
LOGS_DIR      = BASE_DIR / "logs"
TMP_DIR       = BASE_DIR / ".tmp"

for _d in (DATA_DIR, GSTR2B_DIR, EXPORTS_DIR, LOGS_DIR, TMP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ── Security ──────────────────────────────────────────────────────────────────
# Master key file for credential encryption.
# Generated once and stored in ~/.gst_reco/master.key
MASTER_KEY_PATH = Path.home() / ".gst_reco" / "master.key"
MASTER_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)

# ── Database ──────────────────────────────────────────────────────────────────
DATABASE_PATH = str(BASE_DIR / "data" / "gst_reco.db")

# ── Flask ─────────────────────────────────────────────────────────────────────
SECRET_KEY       = os.getenv("SECRET_KEY", os.urandom(32).hex())
DEBUG            = os.getenv("FLASK_DEBUG", "false").lower() == "true"
HOST             = os.getenv("FLASK_HOST", "127.0.0.1")
PORT             = int(os.getenv("FLASK_PORT", "5000"))
MAX_UPLOAD_MB    = 50
MAX_CONTENT_LENGTH = MAX_UPLOAD_MB * 1024 * 1024

# ── Zoho Books (India) ────────────────────────────────────────────────────────
ZOHO_TOKEN_URL   = "https://accounts.zoho.in/oauth/v2/token"
ZOHO_AUTH_URL    = "https://accounts.zoho.in/oauth/v2/auth"
ZOHO_API_BASE    = "https://www.zohoapis.in/books/v3"
ZOHO_SCOPE       = (
    "ZohoBooks.purchasebills.READ,"
    "ZohoBooks.vendorcredits.READ,"
    "ZohoBooks.contacts.READ,"
    "ZohoBooks.settings.READ,"
    "ZohoBooks.organizations.READ"
)
ZOHO_PAGE_SIZE   = 200          # max items per page
ZOHO_RATE_LIMIT_SLEEP = 2.5     # seconds between pages (increased to avoid 429)

# ── GST Compliance / Vendor Insights ─────────────────────────────────────────
GSTINCHECK_API_KEY   = os.getenv("GSTINCHECK_API_KEY", "")
GSTINCHECK_STATUS_URL  = "https://sheet.gstincheck.co.in/check/{api_key}/{gstin}"
GSTINCHECK_RETURN_URL  = "https://sheet.gstincheck.co.in/check-return/{api_key}/{gstin}"
VENDOR_GST_CACHE_HOURS = 24   # skip re-check if checked within this window
VENDOR_RETURN_MONTHS   = 6    # how many past months to check for return filing

# Primary / default org from env
DEFAULT_ZOHO_CLIENT_ID     = os.getenv("ZOHO_CLIENT_ID", "")
DEFAULT_ZOHO_CLIENT_SECRET = os.getenv("ZOHO_CLIENT_SECRET", "")
DEFAULT_ZOHO_REFRESH_TOKEN = os.getenv("ZOHO_REFRESH_TOKEN", "")
DEFAULT_ZOHO_ORG_ID        = os.getenv("ZOHO_ORG_ID", "")

# ── Reconciliation ────────────────────────────────────────────────────────────
# Tolerance for value comparison (₹)
VALUE_TOLERANCE   = 1.0     # differences ≤ ₹1 treated as rounding
# Days tolerance for date matching when invoice number differs
DATE_TOLERANCE    = 5
# Fuzzy-match threshold for invoice numbers (0-100)
INV_FUZZY_THRESHOLD = 85

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_LEVEL        = os.getenv("LOG_LEVEL", "INFO")
LOG_FILE         = str(LOGS_DIR / "gst_reco.log")
LOG_MAX_BYTES    = 5 * 1024 * 1024   # 5 MB
LOG_BACKUP_COUNT = 5

# ── GSTR-2B sections we reconcile ────────────────────────────────────────────
GSTR2B_B2B_KEY   = "b2b"    # B2B invoices
GSTR2B_CDNR_KEY  = "cdnr"   # Credit / Debit notes received
GSTR2B_ISD_KEY   = "isd"    # Input service distributor (Phase 2)
GSTR2B_IMPG_KEY  = "impg"   # Import of goods via IGST (Phase 2)
