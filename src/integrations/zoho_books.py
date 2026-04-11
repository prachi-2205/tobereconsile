"""
Zoho Books API client (India region).

Handles:
- OAuth2 token refresh
- Paginated fetching of Purchase Bills and Vendor Credits
- Tax breakdown extraction (IGST / CGST / SGST / CESS)
- GSTIN-wise data isolation via organisation_id
"""

import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.auth.credential_manager import get_credential_manager
from src.models.database import get_db
from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── Tax classifier helpers ────────────────────────────────────────────────────

_IGST_RE  = re.compile(r"^igst", re.IGNORECASE)
_CGST_RE  = re.compile(r"^cgst", re.IGNORECASE)
_SGST_RE  = re.compile(r"^(sgst|utgst)", re.IGNORECASE)
_CESS_RE  = re.compile(r"cess", re.IGNORECASE)


def _classify_tax(tax_name: str) -> str:
    """Return 'igst' | 'cgst' | 'sgst' | 'cess' | 'other'."""
    if _IGST_RE.match(tax_name):
        return "igst"
    if _CGST_RE.match(tax_name):
        return "cgst"
    if _SGST_RE.match(tax_name):
        return "sgst"
    if _CESS_RE.search(tax_name):
        return "cess"
    return "other"


def _extract_taxes_from_bill(bill: Dict) -> Dict[str, float]:
    """
    Extract IGST, CGST, SGST, CESS from a Zoho bill/credit dict.

    Strategies (in priority order):
    1. bill["taxes"] summary array  – present in detail view, named "CGST 9%", "SGST 9%"
    2. bill["line_items"][i]["line_item_taxes"]  – per-line breakdown in detail view
    3. bill["line_items"][i] direct igst/cgst/sgst fields
    4. Heuristic split of tax_total using vendor vs company GSTIN state code
    """
    totals = {"igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}

    # ── Strategy 1: top-level 'taxes' summary array ───────────────────────────
    # Present in bill DETAIL response.
    # Each entry: {"tax_name": "CGST 9%", "tax_amount": 13524.48}
    taxes_arr = bill.get("taxes") or []
    for tax in taxes_arr:
        name   = str(tax.get("tax_name") or "")
        amount = float(tax.get("tax_amount") or 0)
        key    = _classify_tax(name)
        if key in totals:
            totals[key] += amount
    if any(v > 0 for v in totals.values()):
        return totals

    # ── Strategy 2: line_item_taxes[] inside each line item ───────────────────
    # Zoho India stores per-component taxes here:
    # line_items[i].line_item_taxes = [
    #   {"tax_name": "CGST 9%", "tax_amount": 900.0},
    #   {"tax_name": "SGST 9%", "tax_amount": 900.0}
    # ]
    line_items = bill.get("line_items") or []
    totals = {"igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}
    for li in line_items:
        for lit in (li.get("line_item_taxes") or []):
            name   = str(lit.get("tax_name") or "")
            amount = float(lit.get("tax_amount") or 0)
            key    = _classify_tax(name)
            if key in totals:
                totals[key] += amount
    if any(v > 0 for v in totals.values()):
        return totals

    # ── Strategy 3: direct igst/cgst/sgst fields on each line item ────────────
    totals = {"igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}
    for li in line_items:
        totals["igst"] += float(li.get("igst") or li.get("igst_amount") or 0)
        totals["cgst"] += float(li.get("cgst") or li.get("cgst_amount") or 0)
        totals["sgst"] += float(li.get("sgst") or li.get("sgst_amount") or
                                li.get("utgst") or li.get("utgst_amount") or 0)
        totals["cess"] += float(li.get("cess") or li.get("cess_amount") or 0)
    if any(v > 0 for v in totals.values()):
        return totals

    # ── Strategy 4: heuristic split of tax_total ──────────────────────────────
    # Only used when list-view raw_json was stored (no line items available).
    # Determines inter vs intra-state from GSTIN state prefix.
    totals = {"igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}
    tax_total = float(
        bill.get("tax_total") or bill.get("total_tax") or bill.get("gst_total") or 0
    )
    if tax_total > 0:
        gst_treatment = str(bill.get("gst_treatment") or "")
        vendor_gstin  = str(bill.get("gst_no") or bill.get("vendor_gst_no") or "")
        company_gstin = str(bill.get("company_gstin") or "")
        is_inter = (
            "inter" in gst_treatment.lower() or
            (len(vendor_gstin) >= 2 and len(company_gstin) >= 2 and
             vendor_gstin[:2] != company_gstin[:2])
        )
        if is_inter:
            totals["igst"] = round(tax_total, 2)
        else:
            half = round(tax_total / 2, 2)
            totals["cgst"] = half
            totals["sgst"] = round(tax_total - half, 2)

    return totals


def _extract_taxable_value(bill: Dict) -> float:
    """Return the taxable (pre-tax) value from a bill dict."""
    # Prefer sub_total (present in detail view)
    sub = bill.get("sub_total")
    if sub is not None:
        return float(sub)
    # Fall back: sum of line item totals (present when fetch_details=True)
    line_total = sum(float(li.get("item_total") or 0) for li in (bill.get("line_items") or []))
    if line_total:
        return line_total
    # Last resort: total minus all taxes (list-view fallback)
    total     = float(bill.get("total") or bill.get("bill_total") or 0)
    tax_total = float(bill.get("tax_total") or bill.get("total_tax") or 0)
    if total > 0:
        return round(total - tax_total, 2)
    return 0.0


# ── Zoho Books Client ─────────────────────────────────────────────────────────

class ZohoBooksClient:
    """
    Stateful API client for a single Zoho Books organisation.

    Usage::

        client = ZohoBooksClient.from_db(org_id="60027116474")
        bills = client.fetch_all_purchase_bills(date_from="2024-04-01", date_to="2024-03-31")
    """

    def __init__(
        self,
        org_id: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        company_gstin: str,
    ):
        self.org_id        = org_id
        self.client_id     = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.company_gstin = company_gstin
        self._access_token: Optional[str] = None
        self._token_expires: Optional[datetime] = None

    # ── Factory constructors ──────────────────────────────────────────────────

    @classmethod
    def from_env(cls) -> "ZohoBooksClient":
        """Build from the environment variables in .env / env file."""
        import config
        return cls(
            org_id        = config.DEFAULT_ZOHO_ORG_ID,
            client_id     = config.DEFAULT_ZOHO_CLIENT_ID,
            client_secret = config.DEFAULT_ZOHO_CLIENT_SECRET,
            refresh_token = config.DEFAULT_ZOHO_REFRESH_TOKEN,
            company_gstin = "",   # filled after fetching org details
        )

    @classmethod
    def from_db(cls, org_id: str) -> "ZohoBooksClient":
        """Build from an org record stored in the database."""
        db  = get_db()
        cm  = get_credential_manager()
        row = db.get_zoho_org(org_id)
        if not row:
            raise ValueError(f"No Zoho org found with org_id={org_id}")
        return cls(
            org_id        = row["org_id"],
            client_id     = cm.decrypt(row["client_id_enc"]),
            client_secret = cm.decrypt(row["client_secret_enc"]),
            refresh_token = cm.decrypt(row["refresh_token_enc"]),
            company_gstin = row["gstin"],
        )

    # ── Token management ──────────────────────────────────────────────────────

    def get_access_token(self) -> str:
        """Return a valid access token, refreshing if needed."""
        if self._access_token and self._token_expires and datetime.utcnow() < self._token_expires:
            return self._access_token

        import config
        resp = requests.post(
            config.ZOHO_TOKEN_URL,
            data={
                "grant_type":    "refresh_token",
                "client_id":     self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        if "access_token" not in data:
            raise RuntimeError(f"Token refresh failed: {data}")

        self._access_token  = data["access_token"]
        expires_in          = int(data.get("expires_in", 3600))
        self._token_expires = datetime.utcnow() + timedelta(seconds=expires_in - 60)

        # Persist new token to database
        db  = get_db()
        cm  = get_credential_manager()
        db.update_zoho_tokens(
            org_id           = self.org_id,
            access_token_enc = cm.encrypt(self._access_token),
            expires_at       = self._token_expires.isoformat(),
        )
        logger.debug("Refreshed Zoho access token for org %s", self.org_id)
        return self._access_token

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Zoho-oauthtoken {self.get_access_token()}"}

    def _get(self, endpoint: str, params: Dict = None, _retries: int = 5) -> Dict:
        import config
        url = f"{config.ZOHO_API_BASE}/{endpoint}"
        for attempt in range(_retries):
            resp = requests.get(
                url,
                headers = self._headers(),
                params  = {**(params or {}), "organization_id": self.org_id},
                timeout = 60,
            )
            if resp.status_code == 429:
                wait = 60 * (attempt + 1)   # 60s, 120s, 180s …
                logger.warning(
                    "Zoho 429 rate-limit on %s (attempt %d/%d). Waiting %ds…",
                    endpoint, attempt + 1, _retries, wait,
                )
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Zoho API rate-limited after {_retries} retries: {endpoint}")

    # ── Organisation info ─────────────────────────────────────────────────────

    def get_organisation_details(self) -> Dict:
        """Fetch the GSTIN and metadata for this organisation."""
        data = self._get("organizations")
        for org in data.get("organizations") or []:
            if str(org.get("organization_id")) == str(self.org_id):
                gstin = (
                    org.get("gst_no") or
                    (org.get("tax_info") or {}).get("tax_id") or ""
                )
                if gstin and not self.company_gstin:
                    self.company_gstin = gstin
                return org
        return {}

    # ── Purchase Bills ────────────────────────────────────────────────────────

    def fetch_purchase_bills_page(
        self, page: int = 1, date_from: str = None, date_to: str = None
    ) -> Tuple[List[Dict], bool]:
        """Return (list_of_bills, has_more)."""
        import config
        params: Dict[str, Any] = {
            "page":       page,
            "per_page":   config.ZOHO_PAGE_SIZE,
            "sort_column": "date",
            "sort_order":  "A",
        }
        if date_from:
            params["date_start"] = date_from
        if date_to:
            params["date_end"] = date_to

        data     = self._get("bills", params)
        bills    = data.get("bills") or []
        has_more = (data.get("page_context") or {}).get("has_more_page", False)
        return bills, has_more

    def fetch_bill_detail(self, bill_id: str) -> Dict:
        data = self._get(f"bills/{bill_id}")
        return data.get("bill") or {}

    def fetch_all_purchase_bills(
        self,
        date_from: str = None,
        date_to: str   = None,
        run_id: int    = None,
        fetch_details: bool = True,
    ) -> List[Dict]:
        """
        Fetch all paginated purchase bills and normalise them.
        Returns list of dicts ready for DB insertion.
        """
        import config
        if not self.company_gstin:
            self.get_organisation_details()

        all_rows: List[Dict] = []
        page = 1
        while True:
            bills, has_more = self.fetch_purchase_bills_page(page, date_from, date_to)
            logger.info("Zoho Bills – org %s, page %d, %d records", self.org_id, page, len(bills))

            for b in bills:
                bill_id = b.get("bill_id") or b.get("purchasebill_id") or ""
                if fetch_details:
                    try:
                        detail = self.fetch_bill_detail(bill_id)
                    except Exception as exc:
                        logger.warning("Could not fetch bill detail %s: %s", bill_id, exc)
                        detail = b
                else:
                    detail = b

                taxes  = _extract_taxes_from_bill(detail)
                taxval = _extract_taxable_value(detail)

                row = {
                    "org_id":        self.org_id,
                    "company_gstin": self.company_gstin,
                    "bill_id":       bill_id,
                    "bill_number":   detail.get("bill_number") or "",
                    "bill_date":     detail.get("date") or "",
                    "vendor_id":     detail.get("vendor_id") or "",
                    "vendor_name":   detail.get("vendor_name") or "",
                    "vendor_gstin":  (detail.get("gst_no") or detail.get("vendor_gst_no") or "").upper().strip(),
                    "taxable_value": round(taxval, 2),
                    "igst":          round(taxes["igst"], 2),
                    "cgst":          round(taxes["cgst"], 2),
                    "sgst":          round(taxes["sgst"], 2),
                    "cess":          round(taxes["cess"], 2),
                    "total_value":   round(float(detail.get("total") or 0), 2),
                    "status":        detail.get("status") or "",
                    "currency_code": detail.get("currency_code") or "INR",
                    "raw_json":      json.dumps(detail),
                    "fetch_run_id":  run_id,
                }
                all_rows.append(row)
                time.sleep(0.05)  # be polite to the API

            if not has_more:
                break
            page += 1
            time.sleep(config.ZOHO_RATE_LIMIT_SLEEP)

        logger.info("Fetched %d purchase bills for org %s", len(all_rows), self.org_id)
        return all_rows

    # ── Vendor Credits ────────────────────────────────────────────────────────

    def fetch_vendor_credits_page(
        self, page: int = 1, date_from: str = None, date_to: str = None
    ) -> Tuple[List[Dict], bool]:
        import config
        params: Dict[str, Any] = {
            "page":       page,
            "per_page":   config.ZOHO_PAGE_SIZE,
            "sort_column": "date",
            "sort_order":  "A",
        }
        if date_from:
            params["date_start"] = date_from
        if date_to:
            params["date_end"] = date_to

        data    = self._get("vendorcredits", params)
        credits = data.get("vendorcredits") or []
        has_more = (data.get("page_context") or {}).get("has_more_page", False)
        return credits, has_more

    def fetch_vendor_credit_detail(self, credit_id: str) -> Dict:
        data = self._get(f"vendorcredits/{credit_id}")
        return data.get("vendorcredit") or {}

    def fetch_all_vendor_credits(
        self,
        date_from: str = None,
        date_to: str   = None,
        run_id: int    = None,
        fetch_details: bool = True,
    ) -> List[Dict]:
        import config
        if not self.company_gstin:
            self.get_organisation_details()

        all_rows: List[Dict] = []
        page = 1
        while True:
            credits, has_more = self.fetch_vendor_credits_page(page, date_from, date_to)
            logger.info("Zoho Credits – org %s, page %d, %d records", self.org_id, page, len(credits))

            for c in credits:
                cid = c.get("vendorcredit_id") or c.get("credit_id") or ""
                if fetch_details:
                    try:
                        detail = self.fetch_vendor_credit_detail(cid)
                    except Exception as exc:
                        logger.warning("Could not fetch credit detail %s: %s", cid, exc)
                        detail = c
                else:
                    detail = c

                taxes  = _extract_taxes_from_bill(detail)
                taxval = _extract_taxable_value(detail)

                row = {
                    "org_id":        self.org_id,
                    "company_gstin": self.company_gstin,
                    "credit_id":     cid,
                    "credit_number": (
                        detail.get("vendorcredit_number") or
                        detail.get("credit_note_no") or
                        detail.get("creditnote_number") or ""
                    ),
                    "credit_date":   detail.get("date") or "",
                    "vendor_id":     detail.get("vendor_id") or "",
                    "vendor_name":   detail.get("vendor_name") or "",
                    "vendor_gstin":  (detail.get("gst_no") or "").upper().strip(),
                    "taxable_value": round(taxval, 2),
                    "igst":          round(taxes["igst"], 2),
                    "cgst":          round(taxes["cgst"], 2),
                    "sgst":          round(taxes["sgst"], 2),
                    "cess":          round(taxes["cess"], 2),
                    "total_value":   round(float(detail.get("total") or 0), 2),
                    "status":        detail.get("status") or "",
                    "currency_code": detail.get("currency_code") or "INR",
                    "raw_json":      json.dumps(detail),
                    "fetch_run_id":  run_id,
                }
                all_rows.append(row)
                time.sleep(0.05)

            if not has_more:
                break
            page += 1
            time.sleep(config.ZOHO_RATE_LIMIT_SLEEP)

        logger.info("Fetched %d vendor credits for org %s", len(all_rows), self.org_id)
        return all_rows
