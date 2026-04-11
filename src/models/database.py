"""
SQLite database layer.

Schema
------
zoho_orgs         – Registered Zoho Books organisations (encrypted tokens).
gst_gstin         – GST portal credentials per GSTIN (encrypted).
purchase_bills    – Raw purchase-bill rows fetched from Zoho.
vendor_credits    – Raw vendor-credit-note rows fetched from Zoho.
gstr2b_invoices   – Parsed GSTR-2B B2B invoices.
gstr2b_cdnr       – Parsed GSTR-2B credit / debit notes received.
recon_results     – Final reconciliation output rows.
fetch_logs        – Audit trail for every data-fetch run.
"""

import sqlite3
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── DDL ───────────────────────────────────────────────────────────────────────

DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS zoho_orgs (
    org_id          TEXT PRIMARY KEY,
    org_name        TEXT NOT NULL,
    gstin           TEXT NOT NULL,
    state_code      TEXT,
    client_id_enc   TEXT NOT NULL,
    client_secret_enc TEXT NOT NULL,
    refresh_token_enc TEXT NOT NULL,
    access_token_enc  TEXT,
    token_expires_at  TEXT,
    is_active       INTEGER DEFAULT 1,
    created_at      TEXT DEFAULT (datetime('now')),
    updated_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS gst_gstin (
    gstin           TEXT PRIMARY KEY,
    trade_name      TEXT,
    state_code      TEXT,
    username_enc    TEXT,
    password_enc    TEXT,
    notes           TEXT,
    is_active       INTEGER DEFAULT 1,
    created_at      TEXT DEFAULT (datetime('now')),
    updated_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS purchase_bills (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id          TEXT NOT NULL,
    company_gstin   TEXT NOT NULL,
    bill_id         TEXT NOT NULL,
    bill_number     TEXT,
    bill_date       TEXT,
    vendor_id       TEXT,
    vendor_name     TEXT,
    vendor_gstin    TEXT,
    taxable_value   REAL DEFAULT 0,
    igst            REAL DEFAULT 0,
    cgst            REAL DEFAULT 0,
    sgst            REAL DEFAULT 0,
    cess            REAL DEFAULT 0,
    total_value     REAL DEFAULT 0,
    status          TEXT,
    currency_code   TEXT DEFAULT 'INR',
    raw_json        TEXT,
    fetch_run_id    INTEGER,
    fetched_at      TEXT DEFAULT (datetime('now')),
    UNIQUE(org_id, bill_id)
);

CREATE TABLE IF NOT EXISTS vendor_credits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id          TEXT NOT NULL,
    company_gstin   TEXT NOT NULL,
    credit_id       TEXT NOT NULL,
    credit_number   TEXT,
    credit_date     TEXT,
    vendor_id       TEXT,
    vendor_name     TEXT,
    vendor_gstin    TEXT,
    taxable_value   REAL DEFAULT 0,
    igst            REAL DEFAULT 0,
    cgst            REAL DEFAULT 0,
    sgst            REAL DEFAULT 0,
    cess            REAL DEFAULT 0,
    total_value     REAL DEFAULT 0,
    status          TEXT,
    currency_code   TEXT DEFAULT 'INR',
    raw_json        TEXT,
    fetch_run_id    INTEGER,
    fetched_at      TEXT DEFAULT (datetime('now')),
    UNIQUE(org_id, credit_id)
);

CREATE TABLE IF NOT EXISTS gstr2b_invoices (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_gstin   TEXT NOT NULL,
    ret_period      TEXT NOT NULL,
    supplier_gstin  TEXT NOT NULL,
    supplier_name   TEXT,
    invoice_number  TEXT,
    invoice_date    TEXT,
    invoice_type    TEXT,
    taxable_value   REAL DEFAULT 0,
    igst            REAL DEFAULT 0,
    cgst            REAL DEFAULT 0,
    sgst            REAL DEFAULT 0,
    cess            REAL DEFAULT 0,
    total_value     REAL DEFAULT 0,
    pos             TEXT,
    rev_charge      TEXT,
    itc_available   TEXT,
    source_type     TEXT,
    upload_run_id   INTEGER,
    uploaded_at     TEXT DEFAULT (datetime('now')),
    UNIQUE(company_gstin, ret_period, supplier_gstin, invoice_number)
);

CREATE TABLE IF NOT EXISTS gstr2b_cdnr (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_gstin   TEXT NOT NULL,
    ret_period      TEXT NOT NULL,
    supplier_gstin  TEXT NOT NULL,
    supplier_name   TEXT,
    note_type       TEXT,
    note_number     TEXT,
    note_date       TEXT,
    taxable_value   REAL DEFAULT 0,
    igst            REAL DEFAULT 0,
    cgst            REAL DEFAULT 0,
    sgst            REAL DEFAULT 0,
    cess            REAL DEFAULT 0,
    total_value     REAL DEFAULT 0,
    pos             TEXT,
    rev_charge      TEXT,
    itc_available   TEXT,
    source_type     TEXT,
    upload_run_id   INTEGER,
    uploaded_at     TEXT DEFAULT (datetime('now')),
    UNIQUE(company_gstin, ret_period, supplier_gstin, note_number)
);

CREATE TABLE IF NOT EXISTS recon_results (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              INTEGER NOT NULL,
    company_gstin       TEXT NOT NULL,
    gstr2b_period       TEXT,
    transaction_type    TEXT,
    serial_no           INTEGER,
    pan                 TEXT,
    supplier_gstin      TEXT,
    supplier_name       TEXT,

    books_invoice_no    TEXT,
    books_invoice_date  TEXT,
    books_taxable_value REAL,
    books_igst          REAL,
    books_cgst          REAL,
    books_sgst          REAL,
    books_cess          REAL,
    books_total_value   REAL,

    gstr2b_invoice_no   TEXT,
    gstr2b_invoice_date TEXT,
    gstr2b_taxable_value REAL,
    gstr2b_igst         REAL,
    gstr2b_cgst         REAL,
    gstr2b_sgst         REAL,
    gstr2b_cess         REAL,
    gstr2b_total_value  REAL,

    diff_taxable_value  REAL,
    diff_igst           REAL,
    diff_cgst           REAL,
    diff_sgst           REAL,
    diff_cess           REAL,

    status              TEXT,
    remarks             TEXT,
    created_at          TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS recon_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_gstin   TEXT NOT NULL,
    ret_period      TEXT NOT NULL,
    total_bills     INTEGER DEFAULT 0,
    total_credits   INTEGER DEFAULT 0,
    total_2b        INTEGER DEFAULT 0,
    matched         INTEGER DEFAULT 0,
    missing_in_2b   INTEGER DEFAULT 0,
    missing_in_books INTEGER DEFAULT 0,
    mismatched      INTEGER DEFAULT 0,
    export_path     TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS fetch_logs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    log_type        TEXT NOT NULL,   -- 'zoho_fetch' | 'gstr2b_upload'
    org_id          TEXT,
    company_gstin   TEXT,
    period_from     TEXT,
    period_to       TEXT,
    ret_period      TEXT,
    records_fetched INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'success',
    error_message   TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS vendor_gst_status_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id          TEXT,
    company_gstin   TEXT,
    vendor_id       TEXT,
    vendor_name     TEXT,
    vendor_gstin    TEXT NOT NULL,
    gst_status      TEXT,
    legal_name      TEXT,
    trade_name      TEXT,
    gst_type        TEXT,
    reg_date        TEXT,
    last_updated    TEXT,
    constitution    TEXT,
    cancel_date     TEXT,
    address         TEXT,
    warning         TEXT,
    api_response    TEXT,
    checked_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS vendor_return_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id          TEXT,
    company_gstin   TEXT,
    vendor_id       TEXT,
    vendor_gstin    TEXT NOT NULL,
    financial_year  TEXT,
    tax_period      TEXT,
    return_type     TEXT,
    filing_status   TEXT,
    filing_date     TEXT,
    checked_at      TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_bills_gstin      ON purchase_bills(company_gstin);
CREATE INDEX IF NOT EXISTS idx_bills_vendor     ON purchase_bills(vendor_gstin);
CREATE INDEX IF NOT EXISTS idx_credits_gstin    ON vendor_credits(company_gstin);
CREATE INDEX IF NOT EXISTS idx_2b_inv_gstin     ON gstr2b_invoices(company_gstin, ret_period);
CREATE INDEX IF NOT EXISTS idx_2b_cdn_gstin     ON gstr2b_cdnr(company_gstin, ret_period);
CREATE INDEX IF NOT EXISTS idx_recon_run        ON recon_results(run_id);
CREATE INDEX IF NOT EXISTS idx_vgsl_gstin       ON vendor_gst_status_log(vendor_gstin, checked_at);
CREATE INDEX IF NOT EXISTS idx_vrl_gstin        ON vendor_return_log(vendor_gstin, checked_at);
"""


# ── Database manager ──────────────────────────────────────────────────────────

class DatabaseManager:
    """Thin wrapper around sqlite3 with helper methods."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ── Internal ───────────────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(DDL)
        logger.debug("Database schema verified at %s", self.db_path)

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._connect() as conn:
            return conn.execute(sql, params)

    def execute_many(self, sql: str, rows: List[tuple]):
        with self._connect() as conn:
            conn.executemany(sql, rows)

    def fetchall(self, sql: str, params: tuple = ()) -> List[Dict]:
        with self._connect() as conn:
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def fetchone(self, sql: str, params: tuple = ()) -> Optional[Dict]:
        with self._connect() as conn:
            cur = conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    # ── Zoho Orgs ──────────────────────────────────────────────────────────────

    def upsert_zoho_org(self, data: Dict[str, Any]):
        sql = """
        INSERT INTO zoho_orgs
            (org_id, org_name, gstin, state_code,
             client_id_enc, client_secret_enc, refresh_token_enc,
             access_token_enc, token_expires_at, is_active, updated_at)
        VALUES
            (:org_id, :org_name, :gstin, :state_code,
             :client_id_enc, :client_secret_enc, :refresh_token_enc,
             :access_token_enc, :token_expires_at, 1, datetime('now'))
        ON CONFLICT(org_id) DO UPDATE SET
            org_name=excluded.org_name,
            gstin=excluded.gstin,
            state_code=excluded.state_code,
            client_id_enc=excluded.client_id_enc,
            client_secret_enc=excluded.client_secret_enc,
            refresh_token_enc=excluded.refresh_token_enc,
            access_token_enc=excluded.access_token_enc,
            token_expires_at=excluded.token_expires_at,
            is_active=1,
            updated_at=datetime('now')
        """
        with self._connect() as conn:
            conn.execute(sql, data)

    def get_zoho_orgs(self) -> List[Dict]:
        return self.fetchall("SELECT * FROM zoho_orgs WHERE is_active=1 ORDER BY org_name")

    def get_zoho_org(self, org_id: str) -> Optional[Dict]:
        return self.fetchone("SELECT * FROM zoho_orgs WHERE org_id=?", (org_id,))

    def update_zoho_tokens(self, org_id: str, access_token_enc: str, expires_at: str):
        sql = """
        UPDATE zoho_orgs
        SET access_token_enc=?, token_expires_at=?, updated_at=datetime('now')
        WHERE org_id=?
        """
        with self._connect() as conn:
            conn.execute(sql, (access_token_enc, expires_at, org_id))

    # ── GST GSTINs ────────────────────────────────────────────────────────────

    def upsert_gst_gstin(self, data: Dict[str, Any]):
        sql = """
        INSERT INTO gst_gstin
            (gstin, trade_name, state_code, username_enc, password_enc, notes, is_active, updated_at)
        VALUES
            (:gstin, :trade_name, :state_code, :username_enc, :password_enc, :notes, 1, datetime('now'))
        ON CONFLICT(gstin) DO UPDATE SET
            trade_name=excluded.trade_name,
            state_code=excluded.state_code,
            username_enc=excluded.username_enc,
            password_enc=excluded.password_enc,
            notes=excluded.notes,
            is_active=1,
            updated_at=datetime('now')
        """
        with self._connect() as conn:
            conn.execute(sql, data)

    def get_gst_gstins(self) -> List[Dict]:
        return self.fetchall("SELECT * FROM gst_gstin WHERE is_active=1 ORDER BY gstin")

    def get_gst_gstin(self, gstin: str) -> Optional[Dict]:
        return self.fetchone("SELECT * FROM gst_gstin WHERE gstin=?", (gstin,))

    # ── Purchase Bills ────────────────────────────────────────────────────────

    def upsert_purchase_bill(self, data: Dict[str, Any]):
        sql = """
        INSERT INTO purchase_bills
            (org_id, company_gstin, bill_id, bill_number, bill_date,
             vendor_id, vendor_name, vendor_gstin,
             taxable_value, igst, cgst, sgst, cess, total_value,
             status, currency_code, raw_json, fetch_run_id, fetched_at)
        VALUES
            (:org_id, :company_gstin, :bill_id, :bill_number, :bill_date,
             :vendor_id, :vendor_name, :vendor_gstin,
             :taxable_value, :igst, :cgst, :sgst, :cess, :total_value,
             :status, :currency_code, :raw_json, :fetch_run_id, datetime('now'))
        ON CONFLICT(org_id, bill_id) DO UPDATE SET
            bill_number=excluded.bill_number,
            bill_date=excluded.bill_date,
            vendor_gstin=excluded.vendor_gstin,
            taxable_value=excluded.taxable_value,
            igst=excluded.igst, cgst=excluded.cgst,
            sgst=excluded.sgst, cess=excluded.cess,
            total_value=excluded.total_value,
            status=excluded.status,
            raw_json=excluded.raw_json,
            fetch_run_id=excluded.fetch_run_id,
            fetched_at=datetime('now')
        """
        with self._connect() as conn:
            conn.execute(sql, data)

    def get_purchase_bills(self, company_gstin: str,
                           date_from: str = None, date_to: str = None) -> List[Dict]:
        sql = "SELECT * FROM purchase_bills WHERE company_gstin=?"
        params: List[Any] = [company_gstin]
        if date_from:
            sql += " AND bill_date >= ?"
            params.append(date_from)
        if date_to:
            sql += " AND bill_date <= ?"
            params.append(date_to)
        sql += " ORDER BY bill_date"
        return self.fetchall(sql, tuple(params))

    # ── Vendor Credits ────────────────────────────────────────────────────────

    def upsert_vendor_credit(self, data: Dict[str, Any]):
        sql = """
        INSERT INTO vendor_credits
            (org_id, company_gstin, credit_id, credit_number, credit_date,
             vendor_id, vendor_name, vendor_gstin,
             taxable_value, igst, cgst, sgst, cess, total_value,
             status, currency_code, raw_json, fetch_run_id, fetched_at)
        VALUES
            (:org_id, :company_gstin, :credit_id, :credit_number, :credit_date,
             :vendor_id, :vendor_name, :vendor_gstin,
             :taxable_value, :igst, :cgst, :sgst, :cess, :total_value,
             :status, :currency_code, :raw_json, :fetch_run_id, datetime('now'))
        ON CONFLICT(org_id, credit_id) DO UPDATE SET
            credit_number=excluded.credit_number,
            credit_date=excluded.credit_date,
            vendor_gstin=excluded.vendor_gstin,
            taxable_value=excluded.taxable_value,
            igst=excluded.igst, cgst=excluded.cgst,
            sgst=excluded.sgst, cess=excluded.cess,
            total_value=excluded.total_value,
            status=excluded.status,
            raw_json=excluded.raw_json,
            fetch_run_id=excluded.fetch_run_id,
            fetched_at=datetime('now')
        """
        with self._connect() as conn:
            conn.execute(sql, data)

    def get_vendor_credits(self, company_gstin: str,
                           date_from: str = None, date_to: str = None) -> List[Dict]:
        sql = "SELECT * FROM vendor_credits WHERE company_gstin=?"
        params: List[Any] = [company_gstin]
        if date_from:
            sql += " AND credit_date >= ?"
            params.append(date_from)
        if date_to:
            sql += " AND credit_date <= ?"
            params.append(date_to)
        sql += " ORDER BY credit_date"
        return self.fetchall(sql, tuple(params))

    # ── GSTR-2B ───────────────────────────────────────────────────────────────

    def delete_gstr2b_period(self, company_gstin: str, ret_period: str):
        """Remove existing 2B data for a period before re-uploading."""
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM gstr2b_invoices WHERE company_gstin=? AND ret_period=?",
                (company_gstin, ret_period))
            conn.execute(
                "DELETE FROM gstr2b_cdnr WHERE company_gstin=? AND ret_period=?",
                (company_gstin, ret_period))

    def bulk_insert_gstr2b_invoices(self, rows: List[Dict]):
        if not rows:
            return
        cols = ("company_gstin", "ret_period", "supplier_gstin", "supplier_name",
                "invoice_number", "invoice_date", "invoice_type",
                "taxable_value", "igst", "cgst", "sgst", "cess", "total_value",
                "pos", "rev_charge", "itc_available", "source_type", "upload_run_id")
        placeholders = ",".join(["?"] * len(cols))
        sql = f"INSERT OR IGNORE INTO gstr2b_invoices ({','.join(cols)}) VALUES ({placeholders})"
        with self._connect() as conn:
            conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])

    def bulk_insert_gstr2b_cdnr(self, rows: List[Dict]):
        if not rows:
            return
        cols = ("company_gstin", "ret_period", "supplier_gstin", "supplier_name",
                "note_type", "note_number", "note_date",
                "taxable_value", "igst", "cgst", "sgst", "cess", "total_value",
                "pos", "rev_charge", "itc_available", "source_type", "upload_run_id")
        placeholders = ",".join(["?"] * len(cols))
        sql = f"INSERT OR IGNORE INTO gstr2b_cdnr ({','.join(cols)}) VALUES ({placeholders})"
        with self._connect() as conn:
            conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])

    def get_gstr2b_invoices(self, company_gstin: str, ret_period: str) -> List[Dict]:
        return self.fetchall(
            "SELECT * FROM gstr2b_invoices WHERE company_gstin=? AND ret_period=? ORDER BY supplier_gstin",
            (company_gstin, ret_period))

    def get_gstr2b_cdnr(self, company_gstin: str, ret_period: str) -> List[Dict]:
        return self.fetchall(
            "SELECT * FROM gstr2b_cdnr WHERE company_gstin=? AND ret_period=? ORDER BY supplier_gstin",
            (company_gstin, ret_period))

    def get_available_periods(self, company_gstin: str) -> List[str]:
        rows = self.fetchall(
            "SELECT DISTINCT ret_period FROM gstr2b_invoices WHERE company_gstin=? "
            "UNION SELECT DISTINCT ret_period FROM gstr2b_cdnr WHERE company_gstin=? "
            "ORDER BY ret_period DESC",
            (company_gstin, company_gstin))
        return [r["ret_period"] for r in rows]

    # ── Reconciliation ────────────────────────────────────────────────────────

    def create_recon_run(self, data: Dict[str, Any]) -> int:
        sql = """
        INSERT INTO recon_runs
            (company_gstin, ret_period, total_bills, total_credits, total_2b,
             matched, missing_in_2b, missing_in_books, mismatched)
        VALUES
            (:company_gstin, :ret_period, :total_bills, :total_credits, :total_2b,
             :matched, :missing_in_2b, :missing_in_books, :mismatched)
        """
        with self._connect() as conn:
            cur = conn.execute(sql, data)
            return cur.lastrowid

    def update_recon_run_export(self, run_id: int, export_path: str):
        with self._connect() as conn:
            conn.execute(
                "UPDATE recon_runs SET export_path=? WHERE id=?",
                (export_path, run_id))

    def bulk_insert_recon_results(self, rows: List[Dict]):
        if not rows:
            return
        cols = [
            "run_id", "company_gstin", "gstr2b_period", "transaction_type", "serial_no",
            "pan", "supplier_gstin", "supplier_name",
            "books_invoice_no", "books_invoice_date",
            "books_taxable_value", "books_igst", "books_cgst", "books_sgst", "books_cess", "books_total_value",
            "gstr2b_invoice_no", "gstr2b_invoice_date",
            "gstr2b_taxable_value", "gstr2b_igst", "gstr2b_cgst", "gstr2b_sgst", "gstr2b_cess", "gstr2b_total_value",
            "diff_taxable_value", "diff_igst", "diff_cgst", "diff_sgst", "diff_cess",
            "status", "remarks",
        ]
        placeholders = ",".join(["?"] * len(cols))
        sql = f"INSERT INTO recon_results ({','.join(cols)}) VALUES ({placeholders})"
        with self._connect() as conn:
            conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])

    def get_recon_results(self, run_id: int) -> List[Dict]:
        return self.fetchall(
            "SELECT * FROM recon_results WHERE run_id=? ORDER BY transaction_type, serial_no",
            (run_id,))

    def get_recon_runs(self, company_gstin: str = None) -> List[Dict]:
        if company_gstin:
            return self.fetchall(
                "SELECT * FROM recon_runs WHERE company_gstin=? ORDER BY created_at DESC",
                (company_gstin,))
        return self.fetchall("SELECT * FROM recon_runs ORDER BY created_at DESC")

    # ── Vendor Insights – GST Status ─────────────────────────────────────────

    def insert_vendor_gst_status(self, data: Dict[str, Any]) -> int:
        sql = """
        INSERT INTO vendor_gst_status_log
            (org_id, company_gstin, vendor_id, vendor_name, vendor_gstin,
             gst_status, legal_name, trade_name, gst_type, reg_date,
             last_updated, constitution, cancel_date, address, warning, api_response)
        VALUES
            (:org_id, :company_gstin, :vendor_id, :vendor_name, :vendor_gstin,
             :gst_status, :legal_name, :trade_name, :gst_type, :reg_date,
             :last_updated, :constitution, :cancel_date, :address, :warning, :api_response)
        """
        with self._connect() as conn:
            cur = conn.execute(sql, data)
            return cur.lastrowid

    def get_latest_vendor_gst_status(self, vendor_gstin: str) -> Optional[Dict]:
        return self.fetchone(
            "SELECT * FROM vendor_gst_status_log WHERE vendor_gstin=? ORDER BY checked_at DESC LIMIT 1",
            (vendor_gstin,))

    def get_vendor_gst_status_dashboard(self, company_gstin: str = None) -> List[Dict]:
        """Return latest GST status per unique vendor_gstin for a given company."""
        where = "WHERE l.company_gstin=?" if company_gstin else ""
        params = (company_gstin,) if company_gstin else ()
        sql = f"""
        SELECT l.*
        FROM vendor_gst_status_log l
        INNER JOIN (
            SELECT vendor_gstin, MAX(checked_at) AS latest
            FROM vendor_gst_status_log
            {where}
            GROUP BY vendor_gstin
        ) m ON l.vendor_gstin = m.vendor_gstin AND l.checked_at = m.latest
        ORDER BY l.vendor_name
        """
        return self.fetchall(sql, params)

    def get_distinct_vendors(self, company_gstin: str = None) -> List[Dict]:
        """Aggregate unique vendors from purchase_bills."""
        where = "WHERE company_gstin=?" if company_gstin else ""
        params = (company_gstin,) if company_gstin else ()
        sql = f"""
        SELECT org_id, company_gstin, vendor_id, vendor_name, vendor_gstin,
               COUNT(*) AS bill_count,
               SUM(total_value) AS total_amount,
               MAX(bill_date) AS last_bill_date
        FROM purchase_bills
        {where}
        GROUP BY vendor_gstin, vendor_name, vendor_id
        ORDER BY vendor_name
        """
        return self.fetchall(sql, params)

    # ── Vendor Insights – Return Filing ───────────────────────────────────────

    def bulk_insert_vendor_return_log(self, rows: List[Dict]):
        if not rows:
            return
        cols = ("org_id", "company_gstin", "vendor_id", "vendor_gstin",
                "financial_year", "tax_period", "return_type", "filing_status", "filing_date")
        placeholders = ",".join(["?"] * len(cols))
        sql = f"INSERT INTO vendor_return_log ({','.join(cols)}) VALUES ({placeholders})"
        with self._connect() as conn:
            conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])

    def get_latest_vendor_return_log(self, vendor_gstin: str) -> List[Dict]:
        return self.fetchall(
            """SELECT * FROM vendor_return_log WHERE vendor_gstin=?
               ORDER BY financial_year DESC, tax_period DESC, return_type""",
            (vendor_gstin,))

    def get_vendor_return_summary(self, company_gstin: str = None) -> List[Dict]:
        """Return filing summary per vendor: how many months pending."""
        where = "AND company_gstin=?" if company_gstin else ""
        params = (company_gstin,) if company_gstin else ()
        sql = f"""
        SELECT vendor_gstin,
               SUM(CASE WHEN filing_status != 'Filed' THEN 1 ELSE 0 END) AS pending_count,
               GROUP_CONCAT(
                   CASE WHEN filing_status != 'Filed'
                        THEN tax_period || '/' || return_type END, ', '
               ) AS pending_detail,
               MAX(checked_at) AS last_checked
        FROM vendor_return_log
        WHERE checked_at >= datetime('now', '-30 days')
        {where}
        GROUP BY vendor_gstin
        """
        return self.fetchall(sql, params)

    # ── Fetch logs ────────────────────────────────────────────────────────────

    def log_fetch(self, data: Dict[str, Any]) -> int:
        sql = """
        INSERT INTO fetch_logs
            (log_type, org_id, company_gstin, period_from, period_to,
             ret_period, records_fetched, status, error_message)
        VALUES
            (:log_type, :org_id, :company_gstin, :period_from, :period_to,
             :ret_period, :records_fetched, :status, :error_message)
        """
        with self._connect() as conn:
            cur = conn.execute(sql, data)
            return cur.lastrowid

    def get_fetch_logs(self, limit: int = 100) -> List[Dict]:
        return self.fetchall(
            "SELECT * FROM fetch_logs ORDER BY created_at DESC LIMIT ?", (limit,))


# ── Singleton ─────────────────────────────────────────────────────────────────

_db_instance: Optional[DatabaseManager] = None


def get_db() -> DatabaseManager:
    global _db_instance
    if _db_instance is None:
        import config
        _db_instance = DatabaseManager(config.DATABASE_PATH)
    return _db_instance
