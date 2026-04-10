"""
Data normalisation utilities for the reconciliation engine.

Responsibilities:
- Normalise invoice/note numbers for fuzzy matching
- Standardise date strings to ISO format
- Extract PAN from GSTIN
- Clean supplier names for display
"""

import re
from datetime import datetime, timedelta
from typing import Optional


# ── GSTIN / PAN helpers ───────────────────────────────────────────────────────

_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")


def is_valid_gstin(gstin: str) -> bool:
    return bool(_GSTIN_RE.match((gstin or "").upper().strip()))


def pan_from_gstin(gstin: str) -> str:
    """Extract the 10-character PAN from a 15-character GSTIN (positions 3-12)."""
    g = (gstin or "").upper().strip()
    if len(g) == 15:
        return g[2:12]
    return ""


def state_code_from_gstin(gstin: str) -> str:
    g = (gstin or "").upper().strip()
    return g[:2] if len(g) >= 2 else ""


# ── Invoice number normalisation ──────────────────────────────────────────────

# Common prefixes that suppliers use before the actual number
_INV_PREFIX_RE = re.compile(
    r"^(INV|BILL|PINV|PI|PB|GSTINV|TAX|TAX\s*INV|PURCHASE|PUR|VENDOR|SINV|SI)[/\-\s]*",
    re.IGNORECASE,
)
# Credit / Debit note prefixes
_CDN_PREFIX_RE = re.compile(
    r"^(CN|DN|CDN|CR|DR|CREDIT|DEBIT|CRNOTE|DRNOTE|NOTE)[/\-\s]*",
    re.IGNORECASE,
)
# Non-alphanumeric characters (keep / and - for splitting)
_NON_ALNUM_RE = re.compile(r"[^A-Z0-9/\-]")


def normalize_invoice_no(inv_no: str, is_credit_note: bool = False) -> str:
    """
    Return a canonical form of the invoice / note number for matching.

    Steps:
    1. Upper-case and strip
    2. Remove common document-type prefixes
    3. Strip non-alphanumeric chars (except / -)
    4. Strip leading zeros from each numeric segment
    5. Collapse multiple separators
    """
    if not inv_no:
        return ""

    s = str(inv_no).upper().strip()

    if is_credit_note:
        s = _CDN_PREFIX_RE.sub("", s)
    else:
        s = _INV_PREFIX_RE.sub("", s)

    # Remove non-useful characters
    s = _NON_ALNUM_RE.sub("", s)

    # Strip leading zeros from each slash/dash-separated segment
    parts = re.split(r"[/\-]", s)
    cleaned = []
    for p in parts:
        if p.isdigit():
            cleaned.append(p.lstrip("0") or "0")
        else:
            cleaned.append(p.lstrip("0") or p)
    s = "/".join(filter(None, cleaned))

    return s


def invoice_match_score(a: str, b: str, is_credit_note: bool = False) -> float:
    """
    Return a similarity score 0..100 between two invoice numbers.
    Uses exact match first, then token-based comparison.
    """
    na = normalize_invoice_no(a, is_credit_note)
    nb = normalize_invoice_no(b, is_credit_note)

    if na == nb:
        return 100.0

    if not na or not nb:
        return 0.0

    try:
        from thefuzz import fuzz  # type: ignore
        # Use token_set_ratio to handle prefix/suffix differences
        return float(fuzz.token_set_ratio(na, nb))
    except ImportError:
        # Fallback: character overlap
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if shorter in longer:
            return 90.0
        overlap = sum(c in longer for c in shorter)
        return round(100 * overlap / max(len(shorter), 1), 1)


# ── Date helpers ──────────────────────────────────────────────────────────────

_DATE_FMTS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y"]


def parse_date(date_str: str) -> Optional[datetime]:
    """Return a datetime object from various date string formats."""
    if not date_str:
        return None
    for fmt in _DATE_FMTS:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            pass
    return None


def dates_within(a: str, b: str, days: int = 5) -> bool:
    """Return True if two date strings are within *days* of each other."""
    da = parse_date(a)
    db = parse_date(b)
    if da is None or db is None:
        return False
    return abs((da - db).days) <= days


def format_date_display(date_str: str) -> str:
    """Convert ISO date to DD-Mon-YYYY display format."""
    d = parse_date(date_str)
    if d is None:
        return date_str or ""
    return d.strftime("%d-%b-%Y")


# ── Value helpers ─────────────────────────────────────────────────────────────

def values_match(a: float, b: float, tolerance: float = 1.0) -> bool:
    """Return True if two monetary values are within *tolerance* rupees."""
    return abs((a or 0) - (b or 0)) <= tolerance


def round2(v) -> float:
    return round(float(v or 0), 2)
