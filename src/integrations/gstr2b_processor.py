"""
GSTR-2B JSON processor.

Parses the JSON file downloaded from the GST Portal and normalises it
into the two tables: gstr2b_invoices (B2B) and gstr2b_cdnr (credit/debit notes).

Expected JSON structure (GST Portal standard):
{
  "data": {
    "gstin":      "27AABCU9603R1ZX",
    "ret_period": "022024",           // MMYYYY
    "docdata": {
      "b2b":  [ { "ctin": ..., "trdnm": ..., "inv": [...] } ],
      "cdnr": [ { "ctin": ..., "trdnm": ..., "nt":  [...] } ]
    }
  }
}
"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.models.database import get_db
from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── Date helpers ──────────────────────────────────────────────────────────────

def _parse_gst_date(date_str: str) -> str:
    """
    Convert GST portal date string to ISO YYYY-MM-DD.
    Portal uses DD/MM/YYYY.
    """
    if not date_str:
        return ""
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    logger.warning("Unrecognised date format: %s", date_str)
    return date_str.strip()


def _ret_period_to_display(ret_period: str) -> str:
    """Convert '022024' → 'Feb 2024' for display purposes."""
    try:
        return datetime.strptime(ret_period, "%m%Y").strftime("%b %Y")
    except Exception:
        return ret_period


# ── Item aggregation ──────────────────────────────────────────────────────────

def _sum_items(items: List[Dict]) -> Dict[str, float]:
    """
    Sum taxable value and tax amounts across all line items of an invoice/note.
    Items may appear as a single dict (no list) in some exports.
    """
    if not items:
        return {"txval": 0.0, "igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}

    if isinstance(items, dict):
        items = [items]

    txval = igst = cgst = sgst = cess = 0.0
    for it in items:
        txval += float(it.get("txval") or 0)
        igst  += float(it.get("igst")  or 0)
        cgst  += float(it.get("cgst")  or 0)
        sgst  += float(it.get("sgst")  or 0)
        cess  += float(it.get("cess")  or 0)
    return {
        "txval": round(txval, 2),
        "igst":  round(igst, 2),
        "cgst":  round(cgst, 2),
        "sgst":  round(sgst, 2),
        "cess":  round(cess, 2),
    }


def _invoice_total(sums: Dict[str, float]) -> float:
    return round(sums["txval"] + sums["igst"] + sums["cgst"] + sums["sgst"] + sums["cess"], 2)


# ── Core parser ───────────────────────────────────────────────────────────────

class GSTR2BProcessor:
    """
    Parse a GSTR-2B JSON file and persist the records to the database.

    Usage::

        proc = GSTR2BProcessor()
        inv_count, cdn_count = proc.process_file(
            file_path     = "/path/to/GSTR2B_022024.json",
            company_gstin = "27AABCU9603R1ZX",
        )
    """

    def __init__(self):
        self.db = get_db()

    # ── Public API ────────────────────────────────────────────────────────────

    def process_file(
        self,
        file_path: str,
        company_gstin: str,
        overwrite: bool = True,
    ) -> Tuple[int, int]:
        """
        Load and parse a GSTR-2B JSON file.

        Returns:
            (b2b_count, cdnr_count) – records inserted.
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"GSTR-2B file not found: {file_path}")

        with path.open(encoding="utf-8") as fh:
            payload = json.load(fh)

        return self._process_payload(payload, company_gstin, overwrite)

    def process_json_bytes(
        self,
        raw_bytes: bytes,
        company_gstin: str,
        overwrite: bool = True,
    ) -> Tuple[int, int]:
        """Parse GSTR-2B from raw bytes (e.g., an uploaded file)."""
        payload = json.loads(raw_bytes.decode("utf-8"))
        return self._process_payload(payload, company_gstin, overwrite)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _process_payload(
        self,
        payload: Dict,
        company_gstin: str,
        overwrite: bool,
    ) -> Tuple[int, int]:
        # Navigate to the data object (some exports wrap differently)
        data = payload.get("data") or payload
        if "data" in data:
            data = data["data"]

        ret_period = str(
            data.get("ret_period") or
            data.get("fp") or           # GST portal uses "fp" (filing period)
            data.get("rtnprd") or       # alternate field name seen in some exports
            data.get("retPeriod") or
            ""
        ).strip()
        if not ret_period:
            raise ValueError(
                "GSTR-2B JSON is missing period field. "
                "Expected one of: ret_period, fp, rtnprd. "
                f"Keys found: {list(data.keys())[:20]}"
            )

        file_gstin = str(data.get("gstin") or "").upper().strip()
        if file_gstin and file_gstin != company_gstin.upper().strip():
            logger.warning(
                "File GSTIN %s does not match selected GSTIN %s – proceeding anyway",
                file_gstin, company_gstin,
            )

        # docdata may be nested under "docdata" key, or b2b may be directly on data
        docdata = data.get("docdata") or data.get("data", {}).get("docdata") or {}
        if not docdata and "b2b" in data:
            docdata = data   # b2b/cdnr are at the top level of data

        if overwrite:
            self.db.delete_gstr2b_period(company_gstin, ret_period)
            logger.info("Cleared existing 2B data for %s / %s", company_gstin, ret_period)

        # Log the upload
        run_id = self.db.log_fetch({
            "log_type":       "gstr2b_upload",
            "org_id":         None,
            "company_gstin":  company_gstin,
            "period_from":    None,
            "period_to":      None,
            "ret_period":     ret_period,
            "records_fetched": 0,
            "status":         "processing",
            "error_message":  None,
        })

        try:
            b2b_rows  = self._parse_b2b(docdata, company_gstin, ret_period, run_id)
            cdnr_rows = self._parse_cdnr(docdata, company_gstin, ret_period, run_id)

            self.db.bulk_insert_gstr2b_invoices(b2b_rows)
            self.db.bulk_insert_gstr2b_cdnr(cdnr_rows)

            total = len(b2b_rows) + len(cdnr_rows)
            self.db.execute(
                "UPDATE fetch_logs SET records_fetched=?, status='success' WHERE id=?",
                (total, run_id),
            )
            logger.info(
                "GSTR-2B processed for %s / %s: %d B2B + %d CDNR",
                company_gstin, ret_period, len(b2b_rows), len(cdnr_rows),
            )
            return len(b2b_rows), len(cdnr_rows)

        except Exception as exc:
            self.db.execute(
                "UPDATE fetch_logs SET status='error', error_message=? WHERE id=?",
                (str(exc), run_id),
            )
            raise

    def _parse_b2b(
        self,
        docdata: Dict,
        company_gstin: str,
        ret_period: str,
        run_id: int,
    ) -> List[Dict]:
        """Parse the b2b section and return normalised rows."""
        rows: List[Dict] = []
        b2b_list = docdata.get("b2b") or []

        for supplier in b2b_list:
            sup_gstin = str(supplier.get("ctin") or "").upper().strip()
            sup_name  = str(supplier.get("trdnm") or "")
            invoices  = supplier.get("inv") or []

            if isinstance(invoices, dict):
                invoices = [invoices]

            for inv in invoices:
                items = inv.get("items")
                if items:
                    sums = _sum_items(items)
                else:
                    sums = {
                        "txval": round(float(inv.get("txval") or 0), 2),
                        "igst":  round(float(inv.get("igst")  or 0), 2),
                        "cgst":  round(float(inv.get("cgst")  or 0), 2),
                        "sgst":  round(float(inv.get("sgst")  or 0), 2),
                        "cess":  round(float(inv.get("cess")  or 0), 2),
                    }
                rows.append({
                    "company_gstin":  company_gstin,
                    "ret_period":     ret_period,
                    "supplier_gstin": sup_gstin,
                    "supplier_name":  sup_name,
                    "invoice_number": str(inv.get("inum") or "").strip(),
                    "invoice_date":   _parse_gst_date(inv.get("dt") or ""),
                    "invoice_type":   str(inv.get("typ") or "R"),
                    "taxable_value":  sums["txval"],
                    "igst":           sums["igst"],
                    "cgst":           sums["cgst"],
                    "sgst":           sums["sgst"],
                    "cess":           sums["cess"],
                    "total_value":    _invoice_total(sums),
                    "pos":            str(inv.get("pos") or ""),
                    "rev_charge":     str(inv.get("rev") or "N"),
                    "itc_available":  str(inv.get("itcavl") or "Y"),
                    "source_type":    str(inv.get("srctyp") or "GSTR1"),
                    "upload_run_id":  run_id,
                })

        # Also handle b2ba (amendments)
        b2ba_list = docdata.get("b2ba") or []
        for supplier in b2ba_list:
            sup_gstin = str(supplier.get("ctin") or "").upper().strip()
            sup_name  = str(supplier.get("trdnm") or "")
            for inv in (supplier.get("inv") or []):
                items = inv.get("items")
                if items:
                    sums = _sum_items(items)
                else:
                    sums = {
                        "txval": round(float(inv.get("txval") or 0), 2),
                        "igst":  round(float(inv.get("igst")  or 0), 2),
                        "cgst":  round(float(inv.get("cgst")  or 0), 2),
                        "sgst":  round(float(inv.get("sgst")  or 0), 2),
                        "cess":  round(float(inv.get("cess")  or 0), 2),
                    }
                rows.append({
                    "company_gstin":  company_gstin,
                    "ret_period":     ret_period,
                    "supplier_gstin": sup_gstin,
                    "supplier_name":  sup_name,
                    "invoice_number": str(inv.get("inum") or "").strip(),
                    "invoice_date":   _parse_gst_date(inv.get("dt") or ""),
                    "invoice_type":   "AMEND",
                    "taxable_value":  sums["txval"],
                    "igst":           sums["igst"],
                    "cgst":           sums["cgst"],
                    "sgst":           sums["sgst"],
                    "cess":           sums["cess"],
                    "total_value":    _invoice_total(sums),
                    "pos":            str(inv.get("pos") or ""),
                    "rev_charge":     str(inv.get("rev") or "N"),
                    "itc_available":  str(inv.get("itcavl") or "Y"),
                    "source_type":    "GSTR1-AMEND",
                    "upload_run_id":  run_id,
                })

        return rows

    def _parse_cdnr(
        self,
        docdata: Dict,
        company_gstin: str,
        ret_period: str,
        run_id: int,
    ) -> List[Dict]:
        """Parse the cdnr section (credit and debit notes)."""
        rows: List[Dict] = []
        cdnr_list = docdata.get("cdnr") or []

        for supplier in cdnr_list:
            sup_gstin = str(supplier.get("ctin") or "").upper().strip()
            sup_name  = str(supplier.get("trdnm") or "")
            notes     = supplier.get("nt") or []

            if isinstance(notes, dict):
                notes = [notes]

            for nt in notes:
                items = nt.get("items")
                if items:
                    sums = _sum_items(items)
                else:
                    sums = {
                        "txval": round(float(nt.get("txval") or 0), 2),
                        "igst":  round(float(nt.get("igst")  or 0), 2),
                        "cgst":  round(float(nt.get("cgst")  or 0), 2),
                        "sgst":  round(float(nt.get("sgst")  or 0), 2),
                        "cess":  round(float(nt.get("cess")  or 0), 2),
                    }
                rows.append({
                    "company_gstin":  company_gstin,
                    "ret_period":     ret_period,
                    "supplier_gstin": sup_gstin,
                    "supplier_name":  sup_name,
                    "note_type":      str(nt.get("ntty") or nt.get("typ") or "C"),  # C=Credit, D=Debit
                    "note_number":    str(nt.get("ntnum") or nt.get("nt_num") or "").strip(),
                    "note_date":      _parse_gst_date(nt.get("dt") or ""),
                    "taxable_value":  sums["txval"],
                    "igst":           sums["igst"],
                    "cgst":           sums["cgst"],
                    "sgst":           sums["sgst"],
                    "cess":           sums["cess"],
                    "total_value":    _invoice_total(sums),
                    "pos":            str(nt.get("pos") or ""),
                    "rev_charge":     str(nt.get("rev") or "N"),
                    "itc_available":  str(nt.get("itcavl") or "Y"),
                    "source_type":    str(nt.get("srctyp") or "GSTR1"),
                    "upload_run_id":  run_id,
                })

        # Also cdnra (amendments)
        cdnra_list = docdata.get("cdnra") or []
        for supplier in cdnra_list:
            sup_gstin = str(supplier.get("ctin") or "").upper().strip()
            sup_name  = str(supplier.get("trdnm") or "")
            for nt in (supplier.get("nt") or []):
                items = nt.get("items")
                if items:
                    sums = _sum_items(items)
                else:
                    sums = {
                        "txval": round(float(nt.get("txval") or 0), 2),
                        "igst":  round(float(nt.get("igst")  or 0), 2),
                        "cgst":  round(float(nt.get("cgst")  or 0), 2),
                        "sgst":  round(float(nt.get("sgst")  or 0), 2),
                        "cess":  round(float(nt.get("cess")  or 0), 2),
                    }
                rows.append({
                    "company_gstin":  company_gstin,
                    "ret_period":     ret_period,
                    "supplier_gstin": sup_gstin,
                    "supplier_name":  sup_name,
                    "note_type":      str(nt.get("ntty") or nt.get("typ") or "C") + "-AMEND",
                    "note_number":    str(nt.get("ntnum") or nt.get("nt_num") or "").strip(),
                    "note_date":      _parse_gst_date(nt.get("dt") or ""),
                    "taxable_value":  sums["txval"],
                    "igst":           sums["igst"],
                    "cgst":           sums["cgst"],
                    "sgst":           sums["sgst"],
                    "cess":           sums["cess"],
                    "total_value":    _invoice_total(sums),
                    "pos":            str(nt.get("pos") or ""),
                    "rev_charge":     str(nt.get("rev") or "N"),
                    "itc_available":  str(nt.get("itcavl") or "Y"),
                    "source_type":    "GSTR1-AMEND",
                    "upload_run_id":  run_id,
                })

        return rows
