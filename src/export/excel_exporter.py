"""
Excel exporter for reconciliation results.

Produces a professionally formatted .xlsx workbook matching the
required output structure:

    Transaction Type | S.No. | Company GSTIN | PAN | GSTIN | Name of Party |
    Books Invoice No. | Books Invoice Date | Books Taxable Value |
    Books IGST | Books CGST | Books SGST | Books CESS | Books Invoice Value |
    2B - Invoice No. | 2B - Invoice Date | 2B - Taxable Value |
    2B - IGST | 2B - CGST | 2B - SGST | 2B - CESS | 2B - Invoice Value |
    Diff Taxable Value | Diff IGST | Diff CGST | Diff SGST | Diff CESS |
    Status | GSTR-2B Month

The workbook contains:
- Summary sheet  (counts by status and transaction type)
- Invoice sheet  (all invoice reconciliation rows)
- Credit Notes sheet (all credit note reconciliation rows)
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl import Workbook
from openpyxl.styles import (
    Alignment, Border, Font, PatternFill, Side
)
from openpyxl.utils import get_column_letter

from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── Colour palette ────────────────────────────────────────────────────────────
HEADER_BG       = "1F3864"   # dark navy
HEADER_FG       = "FFFFFF"
SUBHEADER_BG    = "2E75B6"   # mid-blue
SUBHEADER_FG    = "FFFFFF"
MATCHED_BG      = "E2EFDA"   # light green
MISMATCH_BG     = "FCE4D6"   # light orange
MISSING_2B_BG   = "FFF2CC"   # light yellow
MISSING_BK_BG   = "DDEBF7"   # light blue
PARTIAL_BG      = "EAD1DC"   # light pink
ALT_ROW_BG      = "F2F2F2"   # alternating grey
DIFF_COL_BG     = "FBE5D6"   # soft peach for diff columns
SUMMARY_HDR_BG  = "203864"
TOTAL_BG        = "D6E4BC"

STATUS_COLOURS = {
    "Matched":               MATCHED_BG,
    "Matched (Rounding)":    MATCHED_BG,
    "Value Mismatch":        MISMATCH_BG,
    "Invoice No. Mismatch":  MISMATCH_BG,
    "Date Mismatch":         MISMATCH_BG,
    "Missing in GSTR-2B":    MISSING_2B_BG,
    "Missing in Books":      MISSING_BK_BG,
    "Partial Match":         PARTIAL_BG,
    "Credit Note Mismatch":  MISMATCH_BG,
}


# ── Column definitions ────────────────────────────────────────────────────────
COLUMNS: List[Dict[str, Any]] = [
    {"header": "Transaction Type",    "key": "transaction_type",     "width": 18},
    {"header": "S.No.",               "key": "serial_no",            "width": 7},
    {"header": "Company GSTIN",       "key": "company_gstin",        "width": 18},
    {"header": "PAN",                 "key": "pan",                  "width": 12},
    {"header": "GSTIN",               "key": "supplier_gstin",       "width": 18},
    {"header": "Name of Party",       "key": "supplier_name",        "width": 30},
    # Books side
    {"header": "Books Invoice No.",   "key": "books_invoice_no",     "width": 20},
    {"header": "Books Invoice Date",  "key": "books_invoice_date",   "width": 16},
    {"header": "Books Taxable Value", "key": "books_taxable_value",  "width": 18, "num": True},
    {"header": "Books IGST",          "key": "books_igst",           "width": 13, "num": True},
    {"header": "Books CGST",          "key": "books_cgst",           "width": 13, "num": True},
    {"header": "Books SGST",          "key": "books_sgst",           "width": 13, "num": True},
    {"header": "Books CESS",          "key": "books_cess",           "width": 13, "num": True},
    {"header": "Books Invoice Value", "key": "books_total_value",    "width": 18, "num": True},
    # 2B side
    {"header": "2B - Invoice No.",    "key": "gstr2b_invoice_no",    "width": 20},
    {"header": "2B - Invoice Date",   "key": "gstr2b_invoice_date",  "width": 16},
    {"header": "2B - Taxable Value",  "key": "gstr2b_taxable_value", "width": 18, "num": True},
    {"header": "2B - IGST",           "key": "gstr2b_igst",          "width": 13, "num": True},
    {"header": "2B - CGST",           "key": "gstr2b_cgst",          "width": 13, "num": True},
    {"header": "2B - SGST",           "key": "gstr2b_sgst",          "width": 13, "num": True},
    {"header": "2B - CESS",           "key": "gstr2b_cess",          "width": 13, "num": True},
    {"header": "2B - Invoice Value",  "key": "gstr2b_total_value",   "width": 18, "num": True},
    # Diff columns
    {"header": "Diff Taxable Value",  "key": "diff_taxable_value",   "width": 18, "num": True, "diff": True},
    {"header": "Diff IGST",           "key": "diff_igst",            "width": 13, "num": True, "diff": True},
    {"header": "Diff CGST",           "key": "diff_cgst",            "width": 13, "num": True, "diff": True},
    {"header": "Diff SGST",           "key": "diff_sgst",            "width": 13, "num": True, "diff": True},
    {"header": "Diff CESS",           "key": "diff_cess",            "width": 13, "num": True, "diff": True},
    # Meta
    {"header": "Status",              "key": "status",               "width": 22},
    {"header": "GSTR-2B Month",       "key": "gstr2b_period",        "width": 15},
    {"header": "Remarks",             "key": "remarks",              "width": 45},
]


# ── Style factories ───────────────────────────────────────────────────────────

def _font(bold=False, size=10, colour="000000") -> Font:
    return Font(name="Calibri", bold=bold, size=size, color=colour)


def _fill(hex_colour: str) -> PatternFill:
    return PatternFill("solid", fgColor=hex_colour)


def _thin_border() -> Border:
    thin = Side(style="thin", color="D0D0D0")
    return Border(left=thin, right=thin, top=thin, bottom=thin)


def _centre() -> Alignment:
    return Alignment(horizontal="center", vertical="center", wrap_text=False)


def _left() -> Alignment:
    return Alignment(horizontal="left", vertical="center")


def _number_fmt() -> str:
    return '#,##0.00'


# ── Main exporter ─────────────────────────────────────────────────────────────

class ExcelExporter:
    """
    Build an Excel workbook from reconciliation result rows.

    Usage::

        exporter = ExcelExporter()
        path = exporter.export(
            rows          = db.get_recon_results(run_id=42),
            output_path   = "data/exports/reco_Mar2024.xlsx",
            company_gstin = "27AABCU9603R1ZX",
            ret_period    = "032024",
            run_summary   = {...},
        )
    """

    def export(
        self,
        rows: List[Dict],
        output_path: str,
        company_gstin: str,
        ret_period: str,
        run_summary: Optional[Dict] = None,
    ) -> str:
        """Generate the workbook and return the output file path."""
        wb = Workbook()
        wb.remove(wb.active)   # remove default sheet

        # Split by transaction type
        invoices     = [r for r in rows if (r.get("transaction_type") or "").lower() != "credit note"]
        credit_notes = [r for r in rows if (r.get("transaction_type") or "").lower() == "credit note"]

        # Build sheets
        self._build_summary_sheet(wb, rows, company_gstin, ret_period, run_summary)
        if invoices:
            self._build_data_sheet(wb, invoices,     "Invoices",     company_gstin, ret_period)
        if credit_notes:
            self._build_data_sheet(wb, credit_notes, "Credit Notes", company_gstin, ret_period)
        if not invoices and not credit_notes:
            self._build_data_sheet(wb, rows, "Reconciliation", company_gstin, ret_period)

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        wb.save(output_path)
        logger.info("Exported reconciliation to %s", output_path)
        return output_path

    # ── Summary sheet ─────────────────────────────────────────────────────────

    def _build_summary_sheet(
        self,
        wb: Workbook,
        rows: List[Dict],
        company_gstin: str,
        ret_period: str,
        run_summary: Optional[Dict],
    ):
        ws = wb.create_sheet("Summary", 0)
        ws.sheet_view.showGridLines = False

        # Title
        ws.merge_cells("A1:F1")
        c = ws["A1"]
        c.value = f"GSTR-2B Reconciliation Report – {company_gstin}"
        c.font  = _font(bold=True, size=14, colour=HEADER_FG)
        c.fill  = _fill(HEADER_BG)
        c.alignment = _centre()
        ws.row_dimensions[1].height = 28

        ws.merge_cells("A2:F2")
        period_display = _period_display(ret_period)
        c = ws["A2"]
        c.value = f"GSTR-2B Period: {period_display}  |  Generated: {datetime.now().strftime('%d-%b-%Y %H:%M')}"
        c.font  = _font(size=10, colour=SUBHEADER_FG)
        c.fill  = _fill(SUBHEADER_BG)
        c.alignment = _centre()
        ws.row_dimensions[2].height = 18

        # Status summary table
        row = 4
        headers = ["Status", "Invoices", "Credit Notes", "Total"]
        for ci, h in enumerate(headers, start=1):
            cell = ws.cell(row=row, column=ci, value=h)
            cell.font      = _font(bold=True, colour=HEADER_FG)
            cell.fill      = _fill(SUMMARY_HDR_BG)
            cell.alignment = _centre()
            cell.border    = _thin_border()

        all_statuses = sorted(set(r.get("status", "") for r in rows))
        row += 1
        for status in all_statuses:
            inv_count = sum(1 for r in rows
                            if r.get("status") == status and
                            (r.get("transaction_type") or "").lower() != "credit note")
            cdn_count = sum(1 for r in rows
                            if r.get("status") == status and
                            (r.get("transaction_type") or "").lower() == "credit note")
            total = inv_count + cdn_count
            for ci, val in enumerate([status, inv_count, cdn_count, total], start=1):
                cell = ws.cell(row=row, column=ci, value=val)
                cell.fill      = _fill(STATUS_COLOURS.get(status, ALT_ROW_BG))
                cell.border    = _thin_border()
                cell.alignment = _centre() if ci > 1 else _left()
                cell.font      = _font()
            row += 1

        # Totals row
        total_inv = sum(1 for r in rows if (r.get("transaction_type") or "").lower() != "credit note")
        total_cdn = sum(1 for r in rows if (r.get("transaction_type") or "").lower() == "credit note")
        for ci, val in enumerate(["TOTAL", total_inv, total_cdn, len(rows)], start=1):
            cell = ws.cell(row=row, column=ci, value=val)
            cell.fill      = _fill(TOTAL_BG)
            cell.font      = _font(bold=True)
            cell.border    = _thin_border()
            cell.alignment = _centre() if ci > 1 else _left()

        # Column widths
        ws.column_dimensions["A"].width = 28
        for col in ["B", "C", "D"]:
            ws.column_dimensions[col].width = 16

    # ── Data sheet ────────────────────────────────────────────────────────────

    def _build_data_sheet(
        self,
        wb: Workbook,
        rows: List[Dict],
        sheet_name: str,
        company_gstin: str,
        ret_period: str,
    ):
        ws = wb.create_sheet(sheet_name)
        ws.freeze_panes   = "A3"
        ws.sheet_view.showGridLines = False

        # Title row
        num_cols = len(COLUMNS)
        last_col = get_column_letter(num_cols)
        ws.merge_cells(f"A1:{last_col}1")
        c = ws["A1"]
        period_display = _period_display(ret_period)
        c.value = f"GSTR-2B Reconciliation – {sheet_name}  |  GSTIN: {company_gstin}  |  Period: {period_display}"
        c.font  = _font(bold=True, size=11, colour=HEADER_FG)
        c.fill  = _fill(HEADER_BG)
        c.alignment = _centre()
        ws.row_dimensions[1].height = 24

        # Header row
        for ci, col_def in enumerate(COLUMNS, start=1):
            cell = ws.cell(row=2, column=ci, value=col_def["header"])
            cell.font      = _font(bold=True, colour=HEADER_FG)
            cell.fill      = _fill(SUBHEADER_BG if not col_def.get("diff") else "8B3A62")
            cell.alignment = _centre()
            cell.border    = _thin_border()
            ws.column_dimensions[get_column_letter(ci)].width = col_def["width"]
        ws.row_dimensions[2].height = 36

        # Data rows
        for ri, row_data in enumerate(rows, start=3):
            status  = row_data.get("status", "")
            row_bg  = STATUS_COLOURS.get(status, (ALT_ROW_BG if ri % 2 == 0 else "FFFFFF"))

            for ci, col_def in enumerate(COLUMNS, start=1):
                key  = col_def["key"]
                val  = row_data.get(key)
                cell = ws.cell(row=ri, column=ci, value=val)
                cell.border = _thin_border()
                cell.font   = _font(size=9)

                if col_def.get("diff"):
                    cell.fill = _fill(DIFF_COL_BG)
                    # Colour negative diffs red
                    if isinstance(val, (int, float)) and val < 0:
                        cell.font = _font(size=9, colour="C00000")
                    elif isinstance(val, (int, float)) and val > 0:
                        cell.font = _font(size=9, colour="375623")
                else:
                    cell.fill = _fill(row_bg)

                if col_def.get("num") and val is not None:
                    cell.number_format = _number_fmt()
                    cell.alignment     = Alignment(horizontal="right", vertical="center")
                elif key == "serial_no":
                    cell.alignment = _centre()
                else:
                    cell.alignment = _left()

        # Auto-filter on header row
        ws.auto_filter.ref = f"A2:{last_col}{len(rows) + 2}"

        # Summary totals at bottom
        if rows:
            summary_row = len(rows) + 4
            ws.cell(row=summary_row, column=1, value="TOTALS").font = _font(bold=True)
            ws.cell(row=summary_row, column=1).fill = _fill(TOTAL_BG)

            num_col_indices = [ci for ci, c in enumerate(COLUMNS, start=1) if c.get("num")]
            for ci in num_col_indices:
                data_col   = get_column_letter(ci)
                total_cell = ws.cell(row=summary_row, column=ci)
                total_cell.value         = f"=SUM({data_col}3:{data_col}{len(rows)+2})"
                total_cell.number_format = _number_fmt()
                total_cell.font          = _font(bold=True)
                total_cell.fill          = _fill(TOTAL_BG)
                total_cell.alignment     = Alignment(horizontal="right", vertical="center")
                total_cell.border        = _thin_border()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _period_display(ret_period: str) -> str:
    """Convert '032024' → 'March 2024'."""
    try:
        return datetime.strptime(ret_period, "%m%Y").strftime("%B %Y")
    except Exception:
        return ret_period
