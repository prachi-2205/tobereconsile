"""
Reconciliation engine – the heart of the application.

Matching logic (applied in order):
  1. EXACT     – same supplier GSTIN + exact normalised invoice number
  2. FUZZY     – same supplier GSTIN + invoice score ≥ threshold
  3. VALUE     – same supplier GSTIN + date within tolerance + taxable value within tolerance
  4. MISSING   – present in one side only

Status codes:
  MATCHED                – exact values match on all heads
  MATCHED_ROUNDED        – matched but differ ≤ ₹1 (rounding)
  VALUE_MISMATCH         – invoice number matches but values differ
  INVOICE_NO_MISMATCH    – values & date match but invoice number differs
  MISSING_IN_2B          – in Books, not found in GSTR-2B
  MISSING_IN_BOOKS       – in GSTR-2B, not found in Books
  PARTIAL_MATCH          – fuzzy match with some field differences
  DUPLICATE_IN_BOOKS     – same invoice number seen twice in Books
  DUPLICATE_IN_2B        – same invoice number seen twice in GSTR-2B
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import pandas as pd

from src.models.database import get_db
from src.reconciliation.normalizer import (
    normalize_invoice_no,
    invoice_match_score,
    pan_from_gstin,
    state_code_from_gstin,
    dates_within,
    values_match,
    format_date_display,
    round2,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── Status constants ──────────────────────────────────────────────────────────

MATCHED            = "Matched"
MATCHED_ROUNDED    = "Matched (Rounding)"
VALUE_MISMATCH     = "Value Mismatch"
INVOICE_NO_MISMATCH = "Invoice No. Mismatch"
DATE_MISMATCH      = "Date Mismatch"
MISSING_IN_2B      = "Missing in GSTR-2B"
MISSING_IN_BOOKS   = "Missing in Books"
PARTIAL_MATCH      = "Partial Match"
DUPLICATE_BOOKS    = "Duplicate in Books"
DUPLICATE_2B       = "Duplicate in GSTR-2B"
CREDIT_NOTE_MISMATCH = "Credit Note Mismatch"


# ── Helper to build a canonical DataFrame ────────────────────────────────────

def _to_df(rows: List[Dict], number_col: str, date_col: str, is_cdn: bool = False) -> pd.DataFrame:
    """
    Convert DB row dicts to a normalised DataFrame.

    Adds derived columns:
      _norm_no   – normalised invoice/note number
      _txval, _igst, _cgst, _sgst, _cess  (float)
    """
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df["_norm_no"]  = df[number_col].fillna("").apply(
        lambda x: normalize_invoice_no(str(x), is_cdn)
    )
    df["r_txval"] = df["taxable_value"].fillna(0).astype(float)
    df["r_igst"]  = df["igst"].fillna(0).astype(float)
    df["r_cgst"]  = df["cgst"].fillna(0).astype(float)
    df["r_sgst"]  = df["sgst"].fillna(0).astype(float)
    df["r_cess"]  = df["cess"].fillna(0).astype(float)
    df["r_total"] = df["total_value"].fillna(0).astype(float)
    df["r_date"]  = df[date_col].fillna("")
    df["_used"]  = False  # sentinel to track matched rows

    return df


# ── Reconciliation engine ─────────────────────────────────────────────────────

class ReconciliationEngine:
    """
    Reconcile Books data against GSTR-2B for a single company GSTIN
    and return-period.

    Usage::

        engine = ReconciliationEngine()
        run_id = engine.run(
            company_gstin = "27AABCU9603R1ZX",
            ret_period    = "032024",          # MMYYYY
            date_from     = "2024-03-01",      # optional filter for Books data
            date_to       = "2024-03-31",
        )
    """

    def __init__(self):
        self.db = get_db()
        import config
        self._inv_threshold  = config.INV_FUZZY_THRESHOLD
        self._val_tolerance  = config.VALUE_TOLERANCE
        self._date_tolerance = config.DATE_TOLERANCE

    # ── Public ────────────────────────────────────────────────────────────────

    def run_multi(
        self,
        company_gstin: str,
        ret_periods: List[str],
        date_from: str = None,
        date_to: str   = None,
    ) -> int:
        """
        Cross-period reconciliation: pool GSTR-2B from all selected periods and
        match against ALL Zoho Books records for the GSTIN (no date restriction).

        This resolves the common scenario where a vendor's bill appears in GSTR-2B
        for Month-A but was booked in Zoho Books in Month-B (e.g. TDS delay, late
        booking).  Running Month-A and Month-B together produces a single combined
        run that can match across the boundary.

        The stored ret_period label is the periods joined with '+',
        e.g. "042025+052025+062025".
        """
        period_label = "+".join(ret_periods)
        logger.info(
            "Starting multi-period reconciliation: GSTIN=%s  Periods=%s",
            company_gstin, period_label,
        )

        # Books: no date restriction so cross-period bills are visible
        bills_rows   = self.db.get_purchase_bills(company_gstin, date_from, date_to)
        credits_rows = self.db.get_vendor_credits(company_gstin, date_from, date_to)

        # Pool GSTR-2B across all selected periods
        gstr2b_inv: List[Dict] = []
        gstr2b_cdn: List[Dict] = []
        for period in ret_periods:
            gstr2b_inv += self.db.get_gstr2b_invoices(company_gstin, period)
            gstr2b_cdn += self.db.get_gstr2b_cdnr(company_gstin, period)

        logger.info(
            "Loaded: %d bills, %d credits, %d 2B-inv (%d periods), %d 2B-cdn",
            len(bills_rows), len(credits_rows),
            len(gstr2b_inv), len(ret_periods), len(gstr2b_cdn),
        )

        df_bills   = _to_df(bills_rows,   "bill_number",   "bill_date",    is_cdn=False)
        df_credits = _to_df(credits_rows, "credit_number", "credit_date",  is_cdn=True)
        df_2b_inv  = _to_df(gstr2b_inv,   "invoice_number","invoice_date", is_cdn=False)
        df_2b_cdn  = _to_df(gstr2b_cdn,   "note_number",   "note_date",    is_cdn=True)

        results: List[Dict] = []
        results += self._flag_duplicates(df_bills,   "bill_number",    "Bills",        company_gstin, period_label)
        results += self._flag_duplicates(df_credits, "credit_number",  "Credit Notes", company_gstin, period_label)
        results += self._flag_duplicates(df_2b_inv,  "invoice_number", "2B-Invoices",  company_gstin, period_label)
        results += self._flag_duplicates(df_2b_cdn,  "note_number",    "2B-CDN",       company_gstin, period_label)

        results += self._reconcile(
            df_books=df_bills, df_2b=df_2b_inv,
            company_gstin=company_gstin, ret_period=period_label,
            trans_type="Invoice",
            books_no_col="bill_number",   books_date_col="bill_date",
            gstr2b_no_col="invoice_number", gstr2b_date_col="invoice_date",
            is_cdn=False,
        )
        results += self._reconcile(
            df_books=df_credits, df_2b=df_2b_cdn,
            company_gstin=company_gstin, ret_period=period_label,
            trans_type="Credit Note",
            books_no_col="credit_number",  books_date_col="credit_date",
            gstr2b_no_col="note_number",   gstr2b_date_col="note_date",
            is_cdn=True,
        )

        counters: Dict[str, int] = {}
        for row in results:
            tt = row.get("transaction_type", "")
            counters[tt] = counters.get(tt, 0) + 1
            row["serial_no"] = counters[tt]

        status_counts: Dict[str, int] = {}
        for r in results:
            s = r.get("status", "")
            status_counts[s] = status_counts.get(s, 0) + 1

        run_data = {
            "company_gstin":    company_gstin,
            "ret_period":       period_label,
            "total_bills":      len(bills_rows),
            "total_credits":    len(credits_rows),
            "total_2b":         len(gstr2b_inv) + len(gstr2b_cdn),
            "matched":          status_counts.get(MATCHED, 0) + status_counts.get(MATCHED_ROUNDED, 0),
            "missing_in_2b":    status_counts.get(MISSING_IN_2B, 0),
            "missing_in_books": status_counts.get(MISSING_IN_BOOKS, 0),
            "mismatched":       sum(
                v for k, v in status_counts.items()
                if k not in (MATCHED, MATCHED_ROUNDED, MISSING_IN_2B, MISSING_IN_BOOKS)
            ),
        }
        run_id = self.db.create_recon_run(run_data)
        for r in results:
            r["run_id"] = run_id
        self.db.bulk_insert_recon_results(results)
        logger.info("Multi-period reconciliation complete – run_id=%d, %d rows", run_id, len(results))
        return run_id

    def run(
        self,
        company_gstin: str,
        ret_period: str,
        date_from: str = None,
        date_to: str   = None,
    ) -> int:
        """
        Execute the reconciliation and persist results.
        Returns the recon_run id.
        """
        logger.info(
            "Starting reconciliation: GSTIN=%s  Period=%s  from=%s to=%s",
            company_gstin, ret_period, date_from, date_to,
        )

        # Load data
        bills_rows   = self.db.get_purchase_bills(company_gstin, date_from, date_to)
        credits_rows = self.db.get_vendor_credits(company_gstin, date_from, date_to)
        gstr2b_inv   = self.db.get_gstr2b_invoices(company_gstin, ret_period)
        gstr2b_cdn   = self.db.get_gstr2b_cdnr(company_gstin, ret_period)

        logger.info(
            "Loaded: %d bills, %d credits, %d 2B-inv, %d 2B-cdn",
            len(bills_rows), len(credits_rows), len(gstr2b_inv), len(gstr2b_cdn),
        )

        # Build DataFrames
        df_bills   = _to_df(bills_rows,   "bill_number",   "bill_date",   is_cdn=False)
        df_credits = _to_df(credits_rows, "credit_number", "credit_date", is_cdn=True)
        df_2b_inv  = _to_df(gstr2b_inv,   "invoice_number","invoice_date",is_cdn=False)
        df_2b_cdn  = _to_df(gstr2b_cdn,   "note_number",   "note_date",   is_cdn=True)

        # Mark duplicates
        results: List[Dict] = []
        results += self._flag_duplicates(df_bills,   "bill_number",   "Bills",       company_gstin, ret_period)
        results += self._flag_duplicates(df_credits, "credit_number", "Credit Notes",company_gstin, ret_period)
        results += self._flag_duplicates(df_2b_inv,  "invoice_number","2B-Invoices", company_gstin, ret_period)
        results += self._flag_duplicates(df_2b_cdn,  "note_number",   "2B-CDN",      company_gstin, ret_period)

        # Reconcile invoices (Bills vs 2B B2B)
        results += self._reconcile(
            df_books       = df_bills,
            df_2b          = df_2b_inv,
            company_gstin  = company_gstin,
            ret_period     = ret_period,
            trans_type     = "Invoice",
            books_no_col   = "bill_number",
            books_date_col = "bill_date",
            gstr2b_no_col  = "invoice_number",
            gstr2b_date_col= "invoice_date",
            is_cdn         = False,
        )

        # Reconcile credit notes (Vendor Credits vs 2B CDNR)
        results += self._reconcile(
            df_books       = df_credits,
            df_2b          = df_2b_cdn,
            company_gstin  = company_gstin,
            ret_period     = ret_period,
            trans_type     = "Credit Note",
            books_no_col   = "credit_number",
            books_date_col = "credit_date",
            gstr2b_no_col  = "note_number",
            gstr2b_date_col= "note_date",
            is_cdn         = True,
        )

        # Assign serial numbers per transaction type
        counters: Dict[str, int] = {}
        for row in results:
            tt = row.get("transaction_type", "")
            counters[tt] = counters.get(tt, 0) + 1
            row["serial_no"] = counters[tt]

        # Build summary
        status_counts = {}
        for r in results:
            s = r.get("status", "")
            status_counts[s] = status_counts.get(s, 0) + 1

        run_data = {
            "company_gstin":   company_gstin,
            "ret_period":      ret_period,
            "total_bills":     len(bills_rows),
            "total_credits":   len(credits_rows),
            "total_2b":        len(gstr2b_inv) + len(gstr2b_cdn),
            "matched":         status_counts.get(MATCHED, 0) + status_counts.get(MATCHED_ROUNDED, 0),
            "missing_in_2b":   status_counts.get(MISSING_IN_2B, 0),
            "missing_in_books":status_counts.get(MISSING_IN_BOOKS, 0),
            "mismatched":      sum(
                v for k, v in status_counts.items()
                if k not in (MATCHED, MATCHED_ROUNDED, MISSING_IN_2B, MISSING_IN_BOOKS)
            ),
        }
        run_id = self.db.create_recon_run(run_data)

        # Attach run_id and persist
        for r in results:
            r["run_id"] = run_id

        self.db.bulk_insert_recon_results(results)
        logger.info("Reconciliation complete – run_id=%d, %d rows", run_id, len(results))
        return run_id

    # ── Core matching logic ───────────────────────────────────────────────────

    def _reconcile(
        self,
        df_books: pd.DataFrame,
        df_2b: pd.DataFrame,
        company_gstin: str,
        ret_period: str,
        trans_type: str,
        books_no_col: str,
        books_date_col: str,
        gstr2b_no_col: str,
        gstr2b_date_col: str,
        is_cdn: bool,
    ) -> List[Dict]:
        rows: List[Dict] = []

        if df_books.empty and df_2b.empty:
            return rows

        # Group by supplier GSTIN
        books_gstins = set() if df_books.empty else set(df_books["vendor_gstin"].str.upper())
        gstr2b_gstins = set() if df_2b.empty else set(df_2b["supplier_gstin"].str.upper())
        all_gstins = books_gstins | gstr2b_gstins

        for sup_gstin in sorted(all_gstins):
            b_grp = df_books[df_books["vendor_gstin"].str.upper() == sup_gstin].copy() if not df_books.empty else pd.DataFrame()
            g_grp = df_2b[df_2b["supplier_gstin"].str.upper() == sup_gstin].copy() if not df_2b.empty else pd.DataFrame()

            sup_name = ""
            if not g_grp.empty:
                sup_name = g_grp.iloc[0].get("supplier_name") or ""
            elif not b_grp.empty:
                sup_name = b_grp.iloc[0].get("vendor_name") or ""

            rows += self._match_group(
                b_grp, g_grp,
                sup_gstin, sup_name,
                company_gstin, ret_period, trans_type,
                books_no_col, books_date_col,
                gstr2b_no_col, gstr2b_date_col,
                is_cdn,
            )

        return rows

    def _match_group(
        self,
        b_grp: pd.DataFrame,
        g_grp: pd.DataFrame,
        sup_gstin: str,
        sup_name: str,
        company_gstin: str,
        ret_period: str,
        trans_type: str,
        books_no_col: str,
        books_date_col: str,
        gstr2b_no_col: str,
        gstr2b_date_col: str,
        is_cdn: bool,
    ) -> List[Dict]:
        rows: List[Dict] = []
        pan = pan_from_gstin(sup_gstin)

        b_used = [False] * len(b_grp)
        g_used = [False] * len(g_grp)

        b_norms = list(b_grp["_norm_no"]) if not b_grp.empty else []
        g_norms = list(g_grp["_norm_no"]) if not g_grp.empty else []

        # ── Pass 1: exact invoice number match ────────────────────────────────
        for bi, b_row in enumerate(b_grp.itertuples(index=False)):
            for gi, g_row in enumerate(g_grp.itertuples(index=False)):
                if b_used[bi] or g_used[gi]:
                    continue
                if b_norms[bi] and b_norms[bi] == g_norms[gi]:
                    result = self._build_result(
                        b_row, g_row,
                        sup_gstin, sup_name, pan,
                        company_gstin, ret_period, trans_type,
                        books_no_col, books_date_col,
                        gstr2b_no_col, gstr2b_date_col,
                        inv_no_matched=True,
                    )
                    rows.append(result)
                    b_used[bi] = True
                    g_used[gi] = True

        # ── Pass 2: fuzzy invoice number match ────────────────────────────────
        for bi, b_row in enumerate(b_grp.itertuples(index=False)):
            if b_used[bi]:
                continue
            best_score = 0.0
            best_gi    = -1
            for gi, g_row in enumerate(g_grp.itertuples(index=False)):
                if g_used[gi]:
                    continue
                score = invoice_match_score(b_norms[bi], g_norms[gi], is_cdn)
                if score >= self._inv_threshold and score > best_score:
                    best_score = score
                    best_gi    = gi
            if best_gi >= 0:
                g_row          = g_grp.iloc[best_gi]
                inv_no_matched = (b_norms[bi] == g_norms[best_gi])
                result         = self._build_result(
                    b_row, g_row,
                    sup_gstin, sup_name, pan,
                    company_gstin, ret_period, trans_type,
                    books_no_col, books_date_col,
                    gstr2b_no_col, gstr2b_date_col,
                    inv_no_matched=inv_no_matched,
                    fuzzy_score=best_score,
                )
                rows.append(result)
                b_used[bi]      = True
                g_used[best_gi] = True

        # ── Pass 3: value + date match (no invoice match found) ───────────────
        for bi, b_row in enumerate(b_grp.itertuples(index=False)):
            if b_used[bi]:
                continue
            for gi, g_row in enumerate(g_grp.itertuples(index=False)):
                if g_used[gi]:
                    continue
                b_txval = float(getattr(b_row, "r_txval", 0))
                g_txval = float(getattr(g_row, "r_txval", 0))
                b_date  = getattr(b_row, "r_date", "")
                g_date  = getattr(g_row, "r_date", "")
                if (
                    values_match(b_txval, g_txval, self._val_tolerance) and
                    dates_within(b_date, g_date, self._date_tolerance)
                ):
                    result = self._build_result(
                        b_row, g_row,
                        sup_gstin, sup_name, pan,
                        company_gstin, ret_period, trans_type,
                        books_no_col, books_date_col,
                        gstr2b_no_col, gstr2b_date_col,
                        inv_no_matched=False,
                    )
                    rows.append(result)
                    b_used[bi] = True
                    g_used[gi] = True
                    break

        # ── Pass 4: unmatched → Missing ───────────────────────────────────────
        for bi, b_row in enumerate(b_grp.itertuples(index=False)):
            if b_used[bi]:
                continue
            rows.append(
                self._missing_in_2b(
                    b_row, sup_gstin, sup_name, pan,
                    company_gstin, ret_period, trans_type,
                    books_no_col, books_date_col,
                )
            )

        for gi, g_row in enumerate(g_grp.itertuples(index=False)):
            if g_used[gi]:
                continue
            rows.append(
                self._missing_in_books(
                    g_row, sup_gstin, sup_name, pan,
                    company_gstin, ret_period, trans_type,
                    gstr2b_no_col, gstr2b_date_col,
                )
            )

        return rows

    # ── Row builders ──────────────────────────────────────────────────────────

    def _build_result(
        self,
        b_row, g_row,
        sup_gstin, sup_name, pan,
        company_gstin, ret_period, trans_type,
        books_no_col, books_date_col,
        gstr2b_no_col, gstr2b_date_col,
        inv_no_matched: bool = True,
        fuzzy_score: float = 0.0,
    ) -> Dict:
        b_tx   = round2(getattr(b_row, "r_txval", 0))
        b_igst = round2(getattr(b_row, "r_igst",  0))
        b_cgst = round2(getattr(b_row, "r_cgst",  0))
        b_sgst = round2(getattr(b_row, "r_sgst",  0))
        b_cess = round2(getattr(b_row, "r_cess",  0))
        b_tot  = round2(getattr(b_row, "r_total", 0))

        g_tx   = round2(getattr(g_row, "r_txval", 0))
        g_igst = round2(getattr(g_row, "r_igst",  0))
        g_cgst = round2(getattr(g_row, "r_cgst",  0))
        g_sgst = round2(getattr(g_row, "r_sgst",  0))
        g_cess = round2(getattr(g_row, "r_cess",  0))
        g_tot  = round2(getattr(g_row, "r_total", 0))

        d_tx   = round2(b_tx   - g_tx)
        d_igst = round2(b_igst - g_igst)
        d_cgst = round2(b_cgst - g_cgst)
        d_sgst = round2(b_sgst - g_sgst)
        d_cess = round2(b_cess - g_cess)
        d_tot  = round2(b_tot  - g_tot)

        tol = self._val_tolerance

        b_inv_no = str(getattr(b_row, books_no_col,    "") or "")
        g_inv_no = str(getattr(g_row, gstr2b_no_col,   "") or "")

        # ── Field-by-field match (5 GST-critical fields, excluding Bill Amount) ──
        # Bill Amount (total_value) is excluded from status determination because
        # Zoho Books stores net-payable after TDS while GSTR-2B has gross invoice
        # total — they will systematically differ for TDS-subject vendors.
        gst_field_match = {
            "Invoice No":   inv_no_matched,
            "Basic Amount": abs(d_tx)   <= tol,
            "IGST":         abs(d_igst) <= tol,
            "CGST":         abs(d_cgst) <= tol,
            "SGST":         abs(d_sgst) <= tol,
        }

        matched_fields    = [f for f, v in gst_field_match.items() if v]
        mismatched_fields = [f for f, v in gst_field_match.items() if not v]
        match_count       = len(matched_fields)   # out of 5

        # ── Build detailed remarks ─────────────────────────────────────────────
        remarks_parts = []
        if matched_fields:
            remarks_parts.append("Matched: " + ", ".join(matched_fields))

        for field in mismatched_fields:
            if field == "Invoice No":
                if fuzzy_score:
                    remarks_parts.append(
                        f"Invoice No (fuzzy {fuzzy_score:.0f}%): "
                        f"Books '{b_inv_no}' vs 2B '{g_inv_no}'"
                    )
                else:
                    remarks_parts.append(
                        f"Invoice No: Books '{b_inv_no}' vs 2B '{g_inv_no}'"
                    )
            elif field == "Basic Amount":
                remarks_parts.append(
                    f"Basic Amount: Books \u20b9{b_tx:,.2f} vs 2B \u20b9{g_tx:,.2f} "
                    f"(diff \u20b9{d_tx:+,.2f})"
                )
            elif field == "IGST":
                remarks_parts.append(
                    f"IGST: Books \u20b9{b_igst:,.2f} vs 2B \u20b9{g_igst:,.2f} "
                    f"(diff \u20b9{d_igst:+,.2f})"
                )
            elif field == "CGST":
                remarks_parts.append(
                    f"CGST: Books \u20b9{b_cgst:,.2f} vs 2B \u20b9{g_cgst:,.2f} "
                    f"(diff \u20b9{d_cgst:+,.2f})"
                )
            elif field == "SGST":
                remarks_parts.append(
                    f"SGST: Books \u20b9{b_sgst:,.2f} vs 2B \u20b9{g_sgst:,.2f} "
                    f"(diff \u20b9{d_sgst:+,.2f})"
                )

        # Always note Bill Amount if it differs (informational)
        if abs(d_tot) > tol:
            remarks_parts.append(
                f"Bill Amount: Books \u20b9{b_tot:,.2f} vs 2B \u20b9{g_tot:,.2f} "
                f"(diff \u20b9{d_tot:+,.2f}, likely TDS/cess)"
            )

        remarks = " | ".join(remarks_parts)

        # ── Determine status based on 5 GST-critical fields ───────────────────
        # Check if the only diffs are rounding (> tol but ≤ ₹1)
        gst_diffs        = [abs(d_tx), abs(d_igst), abs(d_cgst), abs(d_sgst)]
        has_any_val_diff = any(v > tol for v in gst_diffs)
        all_rounding     = has_any_val_diff and all(v <= 1.0 for v in gst_diffs)

        if match_count == 5:
            status  = MATCHED
            if abs(d_tot) <= tol:
                remarks = "All fields match"
            else:
                remarks = (f"GST values match | Bill Amount: Books \u20b9{b_tot:,.2f} "
                           f"vs 2B \u20b9{g_tot:,.2f} (diff \u20b9{d_tot:+,.2f}, likely TDS/cess)")
        elif inv_no_matched and all_rounding:
            status  = MATCHED_ROUNDED
            remarks = "All GST values match within \u20b91 rounding | " + remarks
        elif match_count >= 3:
            # Majority match (3 or 4 of 5 GST fields match)
            status = PARTIAL_MATCH
        elif not inv_no_matched:
            status = INVOICE_NO_MISMATCH
        else:
            status = VALUE_MISMATCH

        b_date_str = format_date_display(getattr(b_row, books_date_col, "") or "")
        g_date_str = format_date_display(getattr(g_row, gstr2b_date_col, "") or "")

        return {
            "run_id":               None,
            "company_gstin":        company_gstin,
            "gstr2b_period":        ret_period,
            "transaction_type":     trans_type,
            "serial_no":            0,
            "pan":                  pan,
            "supplier_gstin":       sup_gstin,
            "supplier_name":        sup_name,
            "books_invoice_no":     b_inv_no,
            "books_invoice_date":   b_date_str,
            "books_taxable_value":  b_tx,
            "books_igst":           b_igst,
            "books_cgst":           b_cgst,
            "books_sgst":           b_sgst,
            "books_cess":           b_cess,
            "books_total_value":    b_tot,
            "gstr2b_invoice_no":    g_inv_no,
            "gstr2b_invoice_date":  g_date_str,
            "gstr2b_taxable_value": g_tx,
            "gstr2b_igst":          g_igst,
            "gstr2b_cgst":          g_cgst,
            "gstr2b_sgst":          g_sgst,
            "gstr2b_cess":          g_cess,
            "gstr2b_total_value":   g_tot,
            "diff_taxable_value":   d_tx,
            "diff_igst":            d_igst,
            "diff_cgst":            d_cgst,
            "diff_sgst":            d_sgst,
            "diff_cess":            d_cess,
            "status":               status,
            "remarks":              remarks,
        }

    def _missing_in_2b(
        self, b_row, sup_gstin, sup_name, pan,
        company_gstin, ret_period, trans_type,
        books_no_col, books_date_col,
    ) -> Dict:
        b_tx   = round2(getattr(b_row, "r_txval", 0))
        b_igst = round2(getattr(b_row, "r_igst",  0))
        b_cgst = round2(getattr(b_row, "r_cgst",  0))
        b_sgst = round2(getattr(b_row, "r_sgst",  0))
        b_cess = round2(getattr(b_row, "r_cess",  0))
        b_tot  = round2(getattr(b_row, "r_total", 0))
        b_date = format_date_display(getattr(b_row, books_date_col, "") or "")

        return {
            "run_id":               None,
            "company_gstin":        company_gstin,
            "gstr2b_period":        ret_period,
            "transaction_type":     trans_type,
            "serial_no":            0,
            "pan":                  pan,
            "supplier_gstin":       sup_gstin,
            "supplier_name":        sup_name,
            "books_invoice_no":     getattr(b_row, books_no_col, "") or "",
            "books_invoice_date":   b_date,
            "books_taxable_value":  b_tx,
            "books_igst":           b_igst,
            "books_cgst":           b_cgst,
            "books_sgst":           b_sgst,
            "books_cess":           b_cess,
            "books_total_value":    b_tot,
            "gstr2b_invoice_no":    None,
            "gstr2b_invoice_date":  None,
            "gstr2b_taxable_value": None,
            "gstr2b_igst":          None,
            "gstr2b_cgst":          None,
            "gstr2b_sgst":          None,
            "gstr2b_cess":          None,
            "gstr2b_total_value":   None,
            "diff_taxable_value":   b_tx,
            "diff_igst":            b_igst,
            "diff_cgst":            b_cgst,
            "diff_sgst":            b_sgst,
            "diff_cess":            b_cess,
            "status":               MISSING_IN_2B,
            "remarks":              "Invoice found in Books but not in GSTR-2B",
        }

    def _missing_in_books(
        self, g_row, sup_gstin, sup_name, pan,
        company_gstin, ret_period, trans_type,
        gstr2b_no_col, gstr2b_date_col,
    ) -> Dict:
        g_tx   = round2(getattr(g_row, "r_txval", 0))
        g_igst = round2(getattr(g_row, "r_igst",  0))
        g_cgst = round2(getattr(g_row, "r_cgst",  0))
        g_sgst = round2(getattr(g_row, "r_sgst",  0))
        g_cess = round2(getattr(g_row, "r_cess",  0))
        g_tot  = round2(getattr(g_row, "r_total", 0))
        g_date = format_date_display(getattr(g_row, gstr2b_date_col, "") or "")

        return {
            "run_id":               None,
            "company_gstin":        company_gstin,
            "gstr2b_period":        ret_period,
            "transaction_type":     trans_type,
            "serial_no":            0,
            "pan":                  pan,
            "supplier_gstin":       sup_gstin,
            "supplier_name":        sup_name,
            "books_invoice_no":     None,
            "books_invoice_date":   None,
            "books_taxable_value":  None,
            "books_igst":           None,
            "books_cgst":           None,
            "books_sgst":           None,
            "books_cess":           None,
            "books_total_value":    None,
            "gstr2b_invoice_no":    getattr(g_row, gstr2b_no_col, "") or "",
            "gstr2b_invoice_date":  g_date,
            "gstr2b_taxable_value": g_tx,
            "gstr2b_igst":          g_igst,
            "gstr2b_cgst":          g_cgst,
            "gstr2b_sgst":          g_sgst,
            "gstr2b_cess":          g_cess,
            "gstr2b_total_value":   g_tot,
            "diff_taxable_value":   -g_tx,
            "diff_igst":            -g_igst,
            "diff_cgst":            -g_cgst,
            "diff_sgst":            -g_sgst,
            "diff_cess":            -g_cess,
            "status":               MISSING_IN_BOOKS,
            "remarks":              "Invoice found in GSTR-2B but not in Books",
        }

    def _flag_duplicates(
        self,
        df: pd.DataFrame,
        number_col: str,
        source: str,
        company_gstin: str,
        ret_period: str,
    ) -> List[Dict]:
        """Return result rows for duplicate invoice numbers in a DataFrame."""
        if df.empty or number_col not in df.columns:
            return []
        dup_mask = df.duplicated(subset=["vendor_gstin" if "vendor_gstin" in df.columns else "supplier_gstin", "_norm_no"], keep=False)
        dup_df   = df[dup_mask & (df["_norm_no"] != "")]
        if dup_df.empty:
            return []
        logger.warning("Found %d duplicate invoice(s) in %s for %s", len(dup_df), source, company_gstin)
        return []  # Logged only; actual duplicate rows surface through normal matching

