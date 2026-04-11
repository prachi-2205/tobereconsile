"""
GST Compliance API client for Vendor Insights.

Integrates with gstincheck.co.in to:
  - Verify GSTIN status (Active / Cancelled / Suspended)
  - Check GST return filing (GSTR1, GSTR3B) for last N months
  - Generate compliance warnings
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.models.database import get_db
from src.utils.logger import get_logger

logger = get_logger(__name__)

# ── Warning constants ──────────────────────────────────────────────────────────

WARN_OK               = "Compliant"
WARN_NO_GSTIN         = "GST Not Available"
WARN_CANCELLED        = "GST Cancelled"
WARN_SUSPENDED        = "GST Suspended"
WARN_API_ERROR        = "GST API Failed"
WARN_NO_DATA          = "Return Data Not Available"
WARN_RETURN_API_FAIL  = "Return API Failed"
WARN_1_MONTH          = "Return Not Filed – 1 Month"
WARN_MULTI_MONTH      = "Multiple Months Pending"

# Return types we care about for monthly compliance
_MONTHLY_RETURNS = {"GSTR1", "GSTR3B"}


# ── Status check ──────────────────────────────────────────────────────────────

def check_gst_status(vendor_gstin: str, api_key: str) -> Dict[str, Any]:
    """
    Call the gstincheck.co.in status API and return a normalised result dict.

    Returns keys:
        success       bool
        gst_status    str  (Active / Cancelled / Suspended / Unknown)
        legal_name    str
        trade_name    str
        gst_type      str  (Regular / Composition / etc.)
        reg_date      str
        last_updated  str
        constitution  str
        cancel_date   str
        address       str
        warning       str
        raw           dict  (full API response)
        error         str | None
    """
    result: Dict[str, Any] = {
        "success":      False,
        "gst_status":   "Unknown",
        "legal_name":   "",
        "trade_name":   "",
        "gst_type":     "",
        "reg_date":     "",
        "last_updated": "",
        "constitution": "",
        "cancel_date":  "",
        "address":      "",
        "warning":      WARN_API_ERROR,
        "raw":          {},
        "error":        None,
    }

    if not vendor_gstin or not vendor_gstin.strip():
        result["warning"] = WARN_NO_GSTIN
        result["error"]   = "GSTIN is blank"
        return result

    if not api_key:
        result["error"]   = "GSTINCHECK_API_KEY not configured"
        result["warning"] = WARN_API_ERROR
        return result

    try:
        import config
        url  = config.GSTINCHECK_STATUS_URL.format(
            api_key=api_key, gstin=vendor_gstin.strip().upper()
        )
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        result["raw"] = data
    except requests.exceptions.Timeout:
        result["error"]   = "API timeout"
        return result
    except requests.exceptions.RequestException as exc:
        result["error"]   = str(exc)
        return result
    except Exception as exc:
        result["error"]   = f"Unexpected error: {exc}"
        return result

    if not data.get("flag"):
        result["error"]   = data.get("message") or "API returned flag=false"
        result["warning"] = WARN_API_ERROR
        return result

    d = data.get("data") or {}

    sts         = str(d.get("sts") or "").strip()
    cancel_date = str(d.get("cxdt") or "").strip()

    result.update({
        "success":      True,
        "gst_status":   sts or "Unknown",
        "legal_name":   str(d.get("lgnm")  or "").strip(),
        "trade_name":   str(d.get("tradeNam") or "").strip(),
        "gst_type":     str(d.get("dty")   or "").strip(),
        "reg_date":     str(d.get("rgdt")  or "").strip(),
        "last_updated": str(d.get("lstupdt") or "").strip(),
        "constitution": str(d.get("ctb")   or "").strip(),
        "cancel_date":  cancel_date,
        "address":      str((d.get("pradr") or {}).get("addr") or "").strip(),
    })

    # Determine warning
    if sts.lower() == "active" and not cancel_date:
        result["warning"] = WARN_OK
    elif sts.lower() in ("cancelled", "inactive") or cancel_date:
        result["warning"] = WARN_CANCELLED
    elif sts.lower() == "suspended":
        result["warning"] = WARN_SUSPENDED
    else:
        result["warning"] = WARN_API_ERROR

    return result


# ── Return filing check ───────────────────────────────────────────────────────

def check_return_filing(vendor_gstin: str, api_key: str,
                        months: int = 6) -> Dict[str, Any]:
    """
    Call the gstincheck.co.in return-filing API and return normalised result.

    Returns keys:
        success           bool
        filing_rows       list of dicts  (one per fy/period/return_type)
        pending_months    list of str    (e.g. ["032024/GSTR1"])
        warning           str
        raw               dict
        error             str | None
    """
    result: Dict[str, Any] = {
        "success":        False,
        "filing_rows":    [],
        "pending_months": [],
        "warning":        WARN_RETURN_API_FAIL,
        "raw":            {},
        "error":          None,
    }

    if not vendor_gstin or not vendor_gstin.strip():
        result["warning"] = WARN_NO_GSTIN
        return result

    if not api_key:
        result["error"]   = "GSTINCHECK_API_KEY not configured"
        return result

    try:
        import config
        url  = config.GSTINCHECK_RETURN_URL.format(
            api_key=api_key, gstin=vendor_gstin.strip().upper()
        )
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        result["raw"] = data
    except requests.exceptions.Timeout:
        result["error"] = "API timeout"
        return result
    except requests.exceptions.RequestException as exc:
        result["error"] = str(exc)
        return result
    except Exception as exc:
        result["error"] = f"Unexpected error: {exc}"
        return result

    if not data.get("flag"):
        msg = data.get("message") or "API returned flag=false"
        if "no records" in msg.lower():
            result["warning"] = WARN_NO_DATA
        else:
            result["error"]   = msg
        return result

    filing_status = data.get("data", {}).get("filingStatus") or []
    if not filing_status:
        result["warning"] = WARN_NO_DATA
        return result

    # Flatten and filter to monthly returns only
    rows = []
    for entry in filing_status:
        rtype = str(entry.get("rtntype") or "").strip().upper()
        if rtype not in _MONTHLY_RETURNS:
            continue
        rows.append({
            "financial_year": str(entry.get("fy")   or "").strip(),
            "tax_period":     str(entry.get("taxp") or "").strip(),
            "return_type":    rtype,
            "filing_status":  str(entry.get("status") or "").strip(),
            "filing_date":    str(entry.get("dof")   or "").strip(),
        })

    result["filing_rows"] = rows
    result["success"]     = True

    # Identify pending months in the last `months` window
    cutoff = _period_months_ago(months)
    pending = []
    for row in rows:
        period = _normalise_period(row["tax_period"])
        if period and period >= cutoff and row["filing_status"].lower() != "filed":
            pending.append(f"{period}/{row['return_type']}")

    result["pending_months"] = pending

    if not pending:
        result["warning"] = WARN_OK
    elif len(pending) <= 2:          # 1 return or same month both missing
        result["warning"] = WARN_1_MONTH
    else:
        result["warning"] = WARN_MULTI_MONTH

    return result


# ── Scheduler jobs ────────────────────────────────────────────────────────────

def run_gst_status_check_job(company_gstin: str = None,
                             task_setter=None, task_id: str = None,
                             force: bool = False):
    """
    Background job: check GST status for all vendors.
    Skips vendors already checked within VENDOR_GST_CACHE_HOURS unless force=True.
    """
    import config
    db      = get_db()
    api_key = config.GSTINCHECK_API_KEY
    vendors = db.get_distinct_vendors(company_gstin)

    total   = len(vendors)
    done    = 0
    errors  = 0
    skipped = 0
    cache_hours = config.VENDOR_GST_CACHE_HOURS

    def _msg():
        return (f"GST Status: {done}/{total} checked, "
                f"{skipped} skipped (cache), {errors} errors")

    if task_setter and task_id:
        task_setter(task_id, "running", _msg())

    for v in vendors:
        gstin = (v.get("vendor_gstin") or "").strip().upper()
        if not gstin:
            done += 1
            # Still log it as "Not Available"
            db.insert_vendor_gst_status({
                "org_id":        v.get("org_id"),
                "company_gstin": v.get("company_gstin"),
                "vendor_id":     v.get("vendor_id"),
                "vendor_name":   v.get("vendor_name"),
                "vendor_gstin":  v.get("vendor_name") or "UNKNOWN",
                "gst_status":    "Not Available",
                "legal_name":    "",
                "trade_name":    "",
                "gst_type":      "",
                "reg_date":      "",
                "last_updated":  "",
                "constitution":  "",
                "cancel_date":   "",
                "address":       "",
                "warning":       WARN_NO_GSTIN,
                "api_response":  "{}",
            })
            continue

        # Cache check — skip only if not forced
        if not force:
            latest = db.get_latest_vendor_gst_status(gstin)
            if latest:
                checked = datetime.fromisoformat(latest["checked_at"])
                if datetime.utcnow() - checked < timedelta(hours=cache_hours):
                    skipped += 1
                    done    += 1
                    continue

        res = check_gst_status(gstin, api_key)
        db.insert_vendor_gst_status({
            "org_id":        v.get("org_id"),
            "company_gstin": v.get("company_gstin"),
            "vendor_id":     v.get("vendor_id"),
            "vendor_name":   v.get("vendor_name"),
            "vendor_gstin":  gstin,
            "gst_status":    res["gst_status"],
            "legal_name":    res["legal_name"],
            "trade_name":    res["trade_name"],
            "gst_type":      res["gst_type"],
            "reg_date":      res["reg_date"],
            "last_updated":  res["last_updated"],
            "constitution":  res["constitution"],
            "cancel_date":   res["cancel_date"],
            "address":       res["address"],
            "warning":       res["warning"],
            "api_response":  json.dumps(res["raw"]),
        })

        if res.get("error"):
            errors += 1
        done += 1

        if task_setter and task_id:
            task_setter(task_id, "running", _msg())

        time.sleep(0.3)   # ~3 req/sec to stay within rate limits

    msg = f"Done. GST Status checked for {done} vendors ({skipped} from cache, {errors} errors)."
    logger.info(msg)
    if task_setter and task_id:
        task_setter(task_id, "done", msg)


def run_return_filing_check_job(company_gstin: str = None,
                                task_setter=None, task_id: str = None):
    """
    Background job: check return filing status for all vendors with active GSTIN.
    """
    import config
    db      = get_db()
    api_key = config.GSTINCHECK_API_KEY
    vendors = db.get_distinct_vendors(company_gstin)

    # Only check vendors that have a GSTIN and whose GST status is Active (or unknown)
    eligible = [
        v for v in vendors
        if (v.get("vendor_gstin") or "").strip()
    ]

    total  = len(eligible)
    done   = 0
    errors = 0

    def _msg():
        return f"Return Filing: {done}/{total} vendors checked, {errors} errors"

    if task_setter and task_id:
        task_setter(task_id, "running", _msg())

    for v in eligible:
        gstin = v["vendor_gstin"].strip().upper()
        res   = check_return_filing(gstin, api_key, config.VENDOR_RETURN_MONTHS)

        if res["success"] and res["filing_rows"]:
            rows = [
                {
                    "org_id":         v.get("org_id"),
                    "company_gstin":  v.get("company_gstin"),
                    "vendor_id":      v.get("vendor_id"),
                    "vendor_gstin":   gstin,
                    "financial_year": fr["financial_year"],
                    "tax_period":     fr["tax_period"],
                    "return_type":    fr["return_type"],
                    "filing_status":  fr["filing_status"],
                    "filing_date":    fr["filing_date"],
                }
                for fr in res["filing_rows"]
            ]
            db.bulk_insert_vendor_return_log(rows)

        if res.get("error"):
            errors += 1
        done += 1

        if task_setter and task_id:
            task_setter(task_id, "running", _msg())

        time.sleep(0.3)

    msg = f"Done. Return filing checked for {done} vendors ({errors} errors)."
    logger.info(msg)
    if task_setter and task_id:
        task_setter(task_id, "done", msg)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _period_months_ago(n: int) -> str:
    """Return MMYYYY string for n months ago."""
    d = datetime.utcnow().replace(day=1) - timedelta(days=1)
    for _ in range(n - 1):
        d = d.replace(day=1) - timedelta(days=1)
    return d.strftime("%m%Y")


def _normalise_period(taxp: str) -> str:
    """
    Normalise Zoho/GST period strings to MMYYYY.
    Handles: 'March2024', 'Mar-24', '032024', '3-2024', etc.
    """
    if not taxp:
        return ""
    taxp = taxp.strip()
    # Already MMYYYY (6 digits)
    if taxp.isdigit() and len(taxp) == 6:
        return taxp
    # Try month name formats
    month_map = {
        "january": "01", "jan": "01",
        "february": "02", "feb": "02",
        "march": "03", "mar": "03",
        "april": "04", "apr": "04",
        "may": "05",
        "june": "06", "jun": "06",
        "july": "07", "jul": "07",
        "august": "08", "aug": "08",
        "september": "09", "sep": "09",
        "october": "10", "oct": "10",
        "november": "11", "nov": "11",
        "december": "12", "dec": "12",
    }
    lower = taxp.lower()
    for name, num in month_map.items():
        if lower.startswith(name):
            year_part = lower[len(name):].strip("-/ ")
            if len(year_part) == 2:
                year_part = "20" + year_part
            if len(year_part) == 4:
                return num + year_part
    return ""
