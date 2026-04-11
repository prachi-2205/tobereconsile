"""
GST Reconciliation – Flask web application.

Provides a browser-based UI for:
  - Managing Zoho Books organisations (per-GSTIN)
  - Managing GST portal credentials
  - Fetching data from Zoho Books
  - Uploading GSTR-2B JSON files
  - Running reconciliation
  - Exporting results to Excel
"""

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from flask import (
    Flask, flash, jsonify, redirect, render_template,
    request, send_file, session, url_for,
)

import config
from src.auth.credential_manager import get_credential_manager
from src.export.excel_exporter import ExcelExporter
from src.integrations.gst_compliance import (
    run_gst_status_check_job,
    run_return_filing_check_job,
)
from src.integrations.gst_portal import (
    GSTPortalClient,
    initiate_gst_login,
    verify_gst_otp,
    fetch_and_store_gstr2b,
)
from src.integrations.gstr2b_processor import GSTR2BProcessor
from src.integrations.zoho_books import ZohoBooksClient
from src.models.database import get_db
from src.reconciliation.engine import ReconciliationEngine
from src.utils.logger import get_logger, setup_logger

# ── App setup ─────────────────────────────────────────────────────────────────

app = Flask(__name__)
app.secret_key        = config.SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH

logger = setup_logger("app", log_file=config.LOG_FILE)

# ── Background task registry ──────────────────────────────────────────────────
# Maps task_id → {"status": str, "message": str, "result": any}
_tasks: dict = {}
_tasks_lock = threading.Lock()


def _set_task(task_id: str, status: str, message: str, result=None):
    with _tasks_lock:
        _tasks[task_id] = {"status": status, "message": message, "result": result}


# ════════════════════════════════════════════════════════════════════════════
# Dashboard
# ════════════════════════════════════════════════════════════════════════════

@app.route("/")
def index():
    db   = get_db()
    orgs = db.get_zoho_orgs()
    gst  = db.get_gst_gstins()
    runs = db.get_recon_runs()[:10]

    stats = {
        "orgs":       len(orgs),
        "gstins":     len(gst),
        "recon_runs": len(runs),
    }
    return render_template("index.html", orgs=orgs, gst_gstins=gst,
                           recent_runs=runs, stats=stats)


# ════════════════════════════════════════════════════════════════════════════
# Settings – Zoho Organisations
# ════════════════════════════════════════════════════════════════════════════

@app.route("/settings")
def settings():
    db   = get_db()
    orgs = db.get_zoho_orgs()
    gst  = db.get_gst_gstins()
    return render_template("settings.html", zoho_orgs=orgs, gst_gstins=gst)


@app.route("/settings/zoho-org", methods=["POST"])
def save_zoho_org():
    """Add or update a Zoho Books organisation."""
    cm = get_credential_manager()
    db = get_db()

    org_id        = request.form.get("org_id", "").strip()
    org_name      = request.form.get("org_name", "").strip()
    gstin         = request.form.get("gstin", "").upper().strip()
    state_code    = request.form.get("state_code", "").strip()
    client_id     = request.form.get("client_id", "").strip()
    client_secret = request.form.get("client_secret", "").strip()
    refresh_token = request.form.get("refresh_token", "").strip()

    existing = db.get_zoho_org(org_id)
    is_edit  = existing is not None

    # For new orgs all credential fields are required; for edits they can be blank (keep existing)
    if not all([org_id, org_name, gstin]):
        flash("Org ID, name, and GSTIN are required.", "danger")
        return redirect(url_for("settings"))
    if not is_edit and not all([client_id, client_secret, refresh_token]):
        flash("Client ID, Client Secret, and Refresh Token are required for new organisations.", "danger")
        return redirect(url_for("settings"))

    # If editing and secrets are blank, keep existing encrypted values
    if is_edit:
        if not client_id:
            client_id_enc = existing["client_id_enc"]
        else:
            client_id_enc = cm.encrypt(client_id)
        if not client_secret:
            client_secret_enc = existing["client_secret_enc"]
        else:
            client_secret_enc = cm.encrypt(client_secret)
        if not refresh_token:
            refresh_token_enc = existing["refresh_token_enc"]
        else:
            refresh_token_enc = cm.encrypt(refresh_token)
    else:
        client_id_enc     = cm.encrypt(client_id)
        client_secret_enc = cm.encrypt(client_secret)
        refresh_token_enc = cm.encrypt(refresh_token)

    db.upsert_zoho_org({
        "org_id":             org_id,
        "org_name":           org_name,
        "gstin":              gstin,
        "state_code":         state_code,
        "client_id_enc":      client_id_enc,
        "client_secret_enc":  client_secret_enc,
        "refresh_token_enc":  refresh_token_enc,
        "access_token_enc":   existing.get("access_token_enc") if existing else None,
        "token_expires_at":   existing.get("token_expires_at") if existing else None,
    })

    flash(f"Zoho organisation '{org_name}' saved successfully.", "success")
    return redirect(url_for("settings"))


@app.route("/settings/zoho-org/import-env", methods=["POST"])
def import_zoho_from_env():
    """Import the default Zoho org from the env/environment variables."""
    if not all([config.DEFAULT_ZOHO_CLIENT_ID, config.DEFAULT_ZOHO_ORG_ID,
                config.DEFAULT_ZOHO_REFRESH_TOKEN]):
        flash("Environment variables ZOHO_CLIENT_ID / ZOHO_ORG_ID / ZOHO_REFRESH_TOKEN not set.", "danger")
        return redirect(url_for("settings"))

    # Fetch org details from Zoho to get the name and GSTIN
    try:
        client = ZohoBooksClient.from_env()
        details = client.get_organisation_details()
        org_name = details.get("name") or details.get("organization_name") or "Primary Org"
        gstin    = (
            details.get("gst_no") or
            (details.get("tax_info") or {}).get("tax_id") or
            ""
        ).upper().strip()
    except Exception as exc:
        logger.warning("Could not fetch org details from Zoho: %s", exc)
        org_name = "Primary Org"
        gstin    = ""

    cm = get_credential_manager()
    db = get_db()
    db.upsert_zoho_org({
        "org_id":             config.DEFAULT_ZOHO_ORG_ID,
        "org_name":           org_name,
        "gstin":              gstin,
        "state_code":         gstin[:2] if len(gstin) >= 2 else "",
        "client_id_enc":      cm.encrypt(config.DEFAULT_ZOHO_CLIENT_ID),
        "client_secret_enc":  cm.encrypt(config.DEFAULT_ZOHO_CLIENT_SECRET),
        "refresh_token_enc":  cm.encrypt(config.DEFAULT_ZOHO_REFRESH_TOKEN),
        "access_token_enc":   None,
        "token_expires_at":   None,
    })
    flash(f"Imported Zoho org '{org_name}' from environment variables.", "success")
    return redirect(url_for("settings"))


@app.route("/settings/zoho-org/delete/<org_id>", methods=["POST"])
def delete_zoho_org(org_id):
    db = get_db()
    db.execute("UPDATE zoho_orgs SET is_active=0 WHERE org_id=?", (org_id,))
    flash("Organisation removed.", "info")
    return redirect(url_for("settings"))


# ════════════════════════════════════════════════════════════════════════════
# Settings – GST Portal Credentials
# ════════════════════════════════════════════════════════════════════════════

@app.route("/settings/gst-gstin", methods=["POST"])
def save_gst_gstin():
    cm = get_credential_manager()
    db = get_db()

    gstin      = request.form.get("gstin", "").upper().strip()
    trade_name = request.form.get("trade_name", "").strip()
    state_code = request.form.get("state_code", gstin[:2] if len(gstin) >= 2 else "").strip()
    username   = request.form.get("username", "").strip()
    password   = request.form.get("password", "").strip()
    notes      = request.form.get("notes", "").strip()

    if not gstin:
        flash("GSTIN is required.", "danger")
        return redirect(url_for("settings"))

    existing = db.get_gst_gstin(gstin)
    if existing:
        username_enc = cm.encrypt(username) if username else existing.get("username_enc", "")
        password_enc = cm.encrypt(password) if password else existing.get("password_enc", "")
    else:
        username_enc = cm.encrypt(username)
        password_enc = cm.encrypt(password)

    db.upsert_gst_gstin({
        "gstin":        gstin,
        "trade_name":   trade_name,
        "state_code":   state_code,
        "username_enc": username_enc,
        "password_enc": password_enc,
        "notes":        notes,
    })

    flash(f"GST GSTIN '{gstin}' saved.", "success")
    return redirect(url_for("settings"))


@app.route("/settings/gst-gstin/delete/<gstin>", methods=["POST"])
def delete_gst_gstin(gstin):
    db = get_db()
    db.execute("UPDATE gst_gstin SET is_active=0 WHERE gstin=?", (gstin,))
    flash("GSTIN removed.", "info")
    return redirect(url_for("settings"))


# ════════════════════════════════════════════════════════════════════════════
# Data – Fetch from Zoho
# ════════════════════════════════════════════════════════════════════════════

@app.route("/data")
def data_page():
    db   = get_db()
    orgs = db.get_zoho_orgs()
    gst  = db.get_gst_gstins()
    logs = db.get_fetch_logs(50)
    return render_template("data.html", zoho_orgs=orgs, gst_gstins=gst, fetch_logs=logs)


@app.route("/data/fetch-zoho", methods=["POST"])
def fetch_zoho():
    """Start a background Zoho data fetch."""
    org_id    = request.form.get("org_id", "").strip()
    date_from = request.form.get("date_from", "").strip()
    date_to   = request.form.get("date_to",   "").strip()

    if not org_id:
        flash("Select an organisation.", "danger")
        return redirect(url_for("data_page"))

    task_id = f"zoho_{org_id}_{datetime.now().strftime('%H%M%S')}"
    _set_task(task_id, "running", "Fetching data from Zoho Books…")

    def _run():
        db = get_db()
        try:
            client = ZohoBooksClient.from_db(org_id)

            run_id = db.log_fetch({
                "log_type":       "zoho_fetch",
                "org_id":         org_id,
                "company_gstin":  client.company_gstin,
                "period_from":    date_from,
                "period_to":      date_to,
                "ret_period":     None,
                "records_fetched": 0,
                "status":         "running",
                "error_message":  None,
            })

            bills   = client.fetch_all_purchase_bills(date_from, date_to, run_id=run_id)
            credits = client.fetch_all_vendor_credits(date_from, date_to, run_id=run_id)

            for b in bills:
                db.upsert_purchase_bill(b)
            for c in credits:
                db.upsert_vendor_credit(c)

            total = len(bills) + len(credits)
            db.execute(
                "UPDATE fetch_logs SET records_fetched=?, status='success' WHERE id=?",
                (total, run_id),
            )
            _set_task(task_id, "done",
                      f"Fetched {len(bills)} bills and {len(credits)} vendor credits.",
                      result={"bills": len(bills), "credits": len(credits)})

        except Exception as exc:
            logger.exception("Zoho fetch failed for org %s", org_id)
            _set_task(task_id, "error", str(exc))

    threading.Thread(target=_run, daemon=True).start()

    flash(f"Zoho data fetch started (task {task_id}). Refresh page to see progress.", "info")
    session["last_task_id"] = task_id
    return redirect(url_for("data_page"))


@app.route("/data/gst-login", methods=["POST"])
def gst_initiate_login():
    """JSON endpoint: initiate GST portal login for a GSTIN (sends OTP to mobile)."""
    data  = request.get_json(silent=True) or {}
    gstin = (data.get("gstin") or "").upper().strip()
    if not gstin:
        return jsonify({"success": False, "message": "GSTIN is required."})
    result = initiate_gst_login(gstin)
    return jsonify(result)


@app.route("/data/gst-otp", methods=["POST"])
def gst_verify_otp_route():
    """JSON endpoint: verify OTP and establish GST portal session."""
    data  = request.get_json(silent=True) or {}
    gstin = (data.get("gstin") or "").upper().strip()
    otp   = (data.get("otp") or "").strip()
    if not gstin or not otp:
        return jsonify({"success": False, "message": "GSTIN and OTP are required."})
    result = verify_gst_otp(gstin, otp)
    return jsonify(result)


@app.route("/data/fetch-gstr2b-live", methods=["POST"])
def fetch_gstr2b_live():
    """
    JSON endpoint: fetch GSTR-2B from the GST portal in a background thread,
    then auto-trigger reconciliation once the data is stored.
    """
    data       = request.get_json(silent=True) or {}
    gstin      = (data.get("gstin") or "").upper().strip()
    ret_period = (data.get("ret_period") or "").strip()
    date_from  = data.get("date_from") or None
    date_to    = data.get("date_to")   or None

    if not gstin or not ret_period:
        return jsonify({"success": False, "message": "GSTIN and return period are required."})

    task_id = f"gstr2b_{gstin}_{ret_period}_{datetime.now().strftime('%H%M%S')}"
    _set_task(task_id, "running", f"Fetching GSTR-2B for {gstin} / {ret_period}…")

    def _run():
        db = get_db()
        try:
            b2b_cnt, cdn_cnt = fetch_and_store_gstr2b(gstin, ret_period)
            db.log_fetch({
                "log_type":        "gstr2b_fetch",
                "org_id":          None,
                "company_gstin":   gstin,
                "period_from":     None,
                "period_to":       None,
                "ret_period":      ret_period,
                "records_fetched": b2b_cnt + cdn_cnt,
                "status":          "success",
                "error_message":   None,
            })
            _set_task(task_id, "reconciling",
                      f"GSTR-2B fetched ({b2b_cnt} invoices, {cdn_cnt} CDN). "
                      f"Starting auto-reconciliation…")

            # Auto-reconcile immediately after fetch
            engine = ReconciliationEngine()
            run_id = engine.run(gstin, ret_period, date_from, date_to)
            _set_task(task_id, "done",
                      f"Done! {b2b_cnt} invoices, {cdn_cnt} credit notes fetched. "
                      f"Reconciliation run #{run_id} complete.",
                      result={"run_id": run_id, "b2b": b2b_cnt, "cdn": cdn_cnt})

        except RuntimeError as exc:
            msg = str(exc)
            if "No valid session" in msg or "login" in msg.lower():
                _set_task(task_id, "auth_error",
                          f"Session expired – please login again. ({msg})")
            else:
                _set_task(task_id, "error", msg)
            logger.error("GSTR-2B live fetch failed for %s: %s", gstin, exc)
        except Exception as exc:
            logger.exception("GSTR-2B live fetch failed for %s", gstin)
            _set_task(task_id, "error", str(exc))

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id,
                    "message": "Fetch started. Reconciliation will run automatically."})


@app.route("/api/gst-sessions")
def api_gst_sessions():
    """Return active-session status for every registered GSTIN."""
    db     = get_db()
    gstins = db.get_gst_gstins()
    result = {}
    for g in gstins:
        try:
            client = GSTPortalClient.from_db(g["gstin"])
            result[g["gstin"]] = {"has_session": client.has_valid_session()}
        except Exception:
            result[g["gstin"]] = {"has_session": False}
    return jsonify(result)


@app.route("/data/import-gst-credentials", methods=["POST"])
def import_gst_credentials_web():
    """Import GST credentials from the GST Credentials.xlsx in the project root."""
    from tools.import_gst_credentials import import_from_excel
    excel_path = str(config.BASE_DIR / "GST Credentials.xlsx")
    if not os.path.exists(excel_path):
        flash(f"GST Credentials.xlsx not found at project root.", "danger")
        return redirect(url_for("settings"))
    try:
        count = import_from_excel(excel_path)
        flash(f"Imported {count} GSTINs from GST Credentials.xlsx.", "success")
    except Exception as exc:
        logger.exception("GST credentials import failed")
        flash(f"Import failed: {exc}", "danger")
    return redirect(url_for("settings"))


@app.route("/data/fetch-bill-details", methods=["POST"])
def fetch_bill_details_job():
    """
    Background job: call Zoho detail API for every stored bill and update
    taxable_value + individual tax components (IGST/CGST/SGST/CESS).
    Returns task_id for progress polling.
    """
    from src.integrations.zoho_books import (
        ZohoBooksClient, _extract_taxes_from_bill, _extract_taxable_value
    )
    import time as _time

    data   = request.get_json(silent=True) or {}
    org_id = (data.get("org_id") or "").strip()
    if not org_id:
        return jsonify({"success": False, "message": "org_id is required"})

    task_id = f"billdetail_{org_id}_{datetime.now().strftime('%H%M%S')}"
    _set_task(task_id, "running", "Starting bill detail fetch…")

    def _run():
        db = get_db()
        try:
            client = ZohoBooksClient.from_db(org_id)
            bills  = db.fetchall(
                "SELECT id, bill_id FROM purchase_bills WHERE org_id=?", (org_id,)
            )
            total   = len(bills)
            updated = 0
            errors  = 0

            for idx, b in enumerate(bills, start=1):
                try:
                    detail   = client.fetch_bill_detail(b["bill_id"])
                    taxes    = _extract_taxes_from_bill(detail)
                    taxval   = _extract_taxable_value(detail)
                    total_v  = float(detail.get("total") or 0)
                    ven_gst  = (detail.get("gst_no") or "").upper().strip()

                    db.execute(
                        """UPDATE purchase_bills
                           SET taxable_value=?, igst=?, cgst=?, sgst=?, cess=?,
                               total_value=?, vendor_gstin=?, raw_json=?
                           WHERE id=?""",
                        (round(taxval, 2), round(taxes["igst"], 2),
                         round(taxes["cgst"], 2), round(taxes["sgst"], 2),
                         round(taxes["cess"], 2), round(total_v, 2),
                         ven_gst, json.dumps(detail), b["id"])
                    )
                    updated += 1
                except Exception as exc:
                    errors += 1
                    logger.warning("fetch_bill_detail failed for %s: %s", b["bill_id"], exc)

                if idx % 10 == 0 or idx == total:
                    _set_task(task_id, "running",
                              f"Updated {updated} / {total} bills… ({errors} errors)")
                _time.sleep(0.15)   # ~6 req/s — well within Zoho's 100 req/min

            _set_task(task_id, "done",
                      f"Done! Updated {updated} bills with full tax details. "
                      f"Errors: {errors}. Reload the page to see updated amounts.",
                      result={"updated": updated, "errors": errors, "total": total})

        except Exception as exc:
            logger.exception("fetch_bill_details_job failed for org %s", org_id)
            _set_task(task_id, "error", str(exc))

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id,
                    "message": f"Fetching details for bills in org {org_id}…"})


@app.route("/data/reprocess-zoho-bills", methods=["POST"])
def reprocess_zoho_bills():
    """
    Re-extract amounts from the raw_json already stored for each bill/credit.
    Fixes zero amounts without requiring a new Zoho API call.
    """
    from src.integrations.zoho_books import _extract_taxes_from_bill, _extract_taxable_value

    db = get_db()
    bills   = db.fetchall("SELECT id, raw_json FROM purchase_bills")
    credits = db.fetchall("SELECT id, raw_json FROM vendor_credits")

    updated_bills = 0
    for b in bills:
        try:
            raw = json.loads(b.get("raw_json") or "{}")
            if not raw:
                continue
            taxes  = _extract_taxes_from_bill(raw)
            taxval = _extract_taxable_value(raw)
            total  = float(raw.get("total") or raw.get("bill_total") or
                           raw.get("total_amount") or 0)
            db.execute(
                """UPDATE purchase_bills
                   SET taxable_value=?, igst=?, cgst=?, sgst=?, cess=?, total_value=?
                   WHERE id=?""",
                (round(taxval, 2), round(taxes["igst"], 2), round(taxes["cgst"], 2),
                 round(taxes["sgst"], 2), round(taxes["cess"], 2), round(total, 2), b["id"])
            )
            updated_bills += 1
        except Exception as exc:
            logger.warning("re-process bill id=%s failed: %s", b.get("id"), exc)

    updated_credits = 0
    for c in credits:
        try:
            raw = json.loads(c.get("raw_json") or "{}")
            if not raw:
                continue
            taxes  = _extract_taxes_from_bill(raw)
            taxval = _extract_taxable_value(raw)
            total  = float(raw.get("total") or raw.get("creditnote_total") or 0)
            db.execute(
                """UPDATE vendor_credits
                   SET taxable_value=?, igst=?, cgst=?, sgst=?, cess=?, total_value=?
                   WHERE id=?""",
                (round(taxval, 2), round(taxes["igst"], 2), round(taxes["cgst"], 2),
                 round(taxes["sgst"], 2), round(taxes["cess"], 2), round(total, 2), c["id"])
            )
            updated_credits += 1
        except Exception as exc:
            logger.warning("re-process credit id=%s failed: %s", c.get("id"), exc)

    flash(
        f"Re-processed {updated_bills} bills and {updated_credits} vendor credits. "
        f"Run reconciliation again to see updated amounts.",
        "success",
    )
    return redirect(url_for("zoho_records"))


@app.route("/data/upload-gstr2b", methods=["POST"])
def upload_gstr2b():
    """Upload and process a GSTR-2B JSON file."""
    company_gstin = request.form.get("company_gstin", "").upper().strip()
    overwrite     = request.form.get("overwrite", "true").lower() == "true"
    f             = request.files.get("gstr2b_file")

    if not company_gstin:
        flash("Select a GSTIN.", "danger")
        return redirect(url_for("data_page"))
    if not f or not f.filename:
        flash("No file selected.", "danger")
        return redirect(url_for("data_page"))
    if not f.filename.lower().endswith(".json"):
        flash("Only JSON files are accepted.", "danger")
        return redirect(url_for("data_page"))

    raw = f.read()
    try:
        proc = GSTR2BProcessor()
        b2b_cnt, cdn_cnt = proc.process_json_bytes(raw, company_gstin, overwrite=overwrite)
        flash(
            f"GSTR-2B processed: {b2b_cnt} invoices, {cdn_cnt} credit/debit notes.",
            "success",
        )
    except Exception as exc:
        logger.exception("GSTR-2B upload failed")
        flash(f"Error processing file: {exc}", "danger")

    return redirect(url_for("data_page"))


@app.route("/api/task-status/<task_id>")
def task_status(task_id):
    with _tasks_lock:
        task = _tasks.get(task_id, {"status": "unknown", "message": "Task not found"})
    return jsonify(task)


# ════════════════════════════════════════════════════════════════════════════
# Reconciliation
# ════════════════════════════════════════════════════════════════════════════

@app.route("/reconcile")
def reconcile_page():
    db   = get_db()
    orgs = db.get_zoho_orgs()
    gst  = db.get_gst_gstins()
    runs = db.get_recon_runs()

    # Build available periods per GSTIN
    periods_map = {}
    for g in gst:
        periods_map[g["gstin"]] = db.get_available_periods(g["gstin"])
    for o in orgs:
        if o["gstin"] and o["gstin"] not in periods_map:
            periods_map[o["gstin"]] = db.get_available_periods(o["gstin"])

    return render_template(
        "reconciliation.html",
        zoho_orgs=orgs,
        gst_gstins=gst,
        recon_runs=runs,
        periods_map=json.dumps(periods_map),
    )


@app.route("/reconcile/run", methods=["POST"])
def run_reconciliation():
    company_gstin = request.form.get("company_gstin", "").upper().strip()
    ret_periods   = [p.strip() for p in request.form.getlist("ret_period") if p.strip()]
    date_from     = request.form.get("date_from", "").strip() or None
    date_to       = request.form.get("date_to",   "").strip() or None

    if not company_gstin or not ret_periods:
        flash("Company GSTIN and at least one GSTR-2B period are required.", "danger")
        return redirect(url_for("reconcile_page"))

    periods_label = "_".join(ret_periods)
    task_id = f"reco_{company_gstin}_{periods_label}_{datetime.now().strftime('%H%M%S')}"
    total   = len(ret_periods)
    _set_task(task_id, "running", f"Running reconciliation for {total} period(s)…")

    def _run():
        try:
            engine = ReconciliationEngine()
            if len(ret_periods) == 1:
                run_id = engine.run(company_gstin, ret_periods[0], date_from, date_to)
                _set_task(task_id, "done",
                          f"Reconciliation complete – run #{run_id}",
                          result={"run_ids": [run_id]})
            else:
                _set_task(task_id, "running",
                          f"Pooling GSTR-2B from {total} periods and reconciling…")
                run_id = engine.run_multi(company_gstin, ret_periods, date_from, date_to)
                _set_task(task_id, "done",
                          f"Multi-period reconciliation complete – {total} periods combined, run #{run_id}",
                          result={"run_ids": [run_id]})
        except Exception as exc:
            logger.exception("Reconciliation failed")
            _set_task(task_id, "error", str(exc))

    threading.Thread(target=_run, daemon=True).start()
    flash(f"Reconciliation started for {total} period(s) (task {task_id}).", "info")
    session["last_recon_task"] = task_id
    return redirect(url_for("reconcile_page"))


# ════════════════════════════════════════════════════════════════════════════
# Reports & Export
# ════════════════════════════════════════════════════════════════════════════

@app.route("/reports")
def reports_page():
    db   = get_db()
    runs = db.get_recon_runs()
    return render_template("reports.html", recon_runs=runs)


@app.route("/reports/view/<int:run_id>")
def view_report(run_id: int):
    db      = get_db()
    rows    = db.get_recon_results(run_id)
    run_row = db.fetchone("SELECT * FROM recon_runs WHERE id=?", (run_id,))

    if not run_row:
        flash("Reconciliation run not found.", "danger")
        return redirect(url_for("reports_page"))

    # Compute status summary
    summary: dict = {}
    for r in rows:
        s = r.get("status", "")
        summary[s] = summary.get(s, 0) + 1

    invoices     = [r for r in rows if (r.get("transaction_type") or "") != "Credit Note"]
    credit_notes = [r for r in rows if (r.get("transaction_type") or "") == "Credit Note"]

    return render_template(
        "report_view.html",
        run=run_row,
        invoices=invoices,
        credit_notes=credit_notes,
        summary=summary,
    )


@app.route("/reports/export/<int:run_id>")
def export_report(run_id: int):
    db      = get_db()
    rows    = db.get_recon_results(run_id)
    run_row = db.fetchone("SELECT * FROM recon_runs WHERE id=?", (run_id,))

    if not run_row:
        flash("Reconciliation run not found.", "danger")
        return redirect(url_for("reports_page"))

    period_display = _period_str(run_row.get("ret_period") or "")
    fname = f"GSTR2B_Reco_{run_row['company_gstin']}_{period_display}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    output_path = str(config.EXPORTS_DIR / fname)

    exporter = ExcelExporter()
    exporter.export(
        rows          = rows,
        output_path   = output_path,
        company_gstin = run_row.get("company_gstin", ""),
        ret_period    = run_row.get("ret_period", ""),
        run_summary   = run_row,
    )
    db.update_recon_run_export(run_id, output_path)

    return send_file(output_path, as_attachment=True, download_name=fname)


# ════════════════════════════════════════════════════════════════════════════
# Zoho Books Records
# ════════════════════════════════════════════════════════════════════════════

@app.route("/zoho-records")
def zoho_records():
    db        = get_db()
    orgs      = db.get_zoho_orgs()
    gstin     = request.args.get("gstin", "").upper().strip()
    date_from = request.args.get("date_from", "").strip()
    date_to   = request.args.get("date_to",   "").strip()

    # Build SQL with optional filters
    def _bills(gstin, df, dt):
        sql    = "SELECT * FROM purchase_bills WHERE 1=1"
        params = []
        if gstin:
            sql += " AND company_gstin=?"
            params.append(gstin)
        if df:
            sql += " AND bill_date >= ?"
            params.append(df)
        if dt:
            sql += " AND bill_date <= ?"
            params.append(dt)
        sql += " ORDER BY bill_date DESC, bill_number"
        return db.fetchall(sql, tuple(params))

    def _credits(gstin, df, dt):
        sql    = "SELECT * FROM vendor_credits WHERE 1=1"
        params = []
        if gstin:
            sql += " AND company_gstin=?"
            params.append(gstin)
        if df:
            sql += " AND credit_date >= ?"
            params.append(df)
        if dt:
            sql += " AND credit_date <= ?"
            params.append(dt)
        sql += " ORDER BY credit_date DESC, credit_number"
        return db.fetchall(sql, tuple(params))

    bills   = _bills(gstin, date_from, date_to)
    credits = _credits(gstin, date_from, date_to)

    # Totals
    def _sum(rows, key):
        return round(sum(float(r.get(key) or 0) for r in rows), 2)

    bill_totals = {
        "count":   len(bills),
        "taxable": _sum(bills, "taxable_value"),
        "igst":    _sum(bills, "igst"),
        "cgst":    _sum(bills, "cgst"),
        "sgst":    _sum(bills, "sgst"),
        "cess":    _sum(bills, "cess"),
        "total":   _sum(bills, "total_value"),
    }
    credit_totals = {
        "count":   len(credits),
        "taxable": _sum(credits, "taxable_value"),
        "igst":    _sum(credits, "igst"),
        "cgst":    _sum(credits, "cgst"),
        "sgst":    _sum(credits, "sgst"),
        "cess":    _sum(credits, "cess"),
        "total":   _sum(credits, "total_value"),
    }

    return render_template(
        "zoho_records.html",
        zoho_orgs     = orgs,
        bills         = bills,
        credits       = credits,
        bill_totals   = bill_totals,
        credit_totals = credit_totals,
        sel_gstin     = gstin,
        sel_date_from = date_from,
        sel_date_to   = date_to,
    )


# ════════════════════════════════════════════════════════════════════════════
# GSTR-2B Records
# ════════════════════════════════════════════════════════════════════════════

@app.route("/gstr2b-records")
def gstr2b_records():
    db     = get_db()
    gstins = db.get_gst_gstins()
    orgs   = db.get_zoho_orgs()

    # Merge all known GSTINs (from both tables)
    all_gstins = {g["gstin"]: g.get("trade_name") or g.get("gstin") for g in gstins}
    for o in orgs:
        if o["gstin"] and o["gstin"] not in all_gstins:
            all_gstins[o["gstin"]] = o.get("org_name") or o["gstin"]

    sel_gstin  = request.args.get("gstin",  "").upper().strip()
    sel_period = request.args.get("period", "").strip()

    # Available periods for the dropdown
    if sel_gstin:
        periods = db.get_available_periods(sel_gstin)
    else:
        rows = db.fetchall(
            "SELECT DISTINCT ret_period FROM gstr2b_invoices "
            "UNION SELECT DISTINCT ret_period FROM gstr2b_cdnr "
            "ORDER BY ret_period DESC"
        )
        periods = [r["ret_period"] for r in rows]

    invoices = []
    cdnr     = []

    if sel_gstin and sel_period:
        invoices = db.get_gstr2b_invoices(sel_gstin, sel_period)
        cdnr     = db.get_gstr2b_cdnr(sel_gstin, sel_period)
    elif sel_gstin:
        # Show all periods for this GSTIN
        invoices = db.fetchall(
            "SELECT * FROM gstr2b_invoices WHERE company_gstin=? ORDER BY ret_period DESC, supplier_gstin",
            (sel_gstin,)
        )
        cdnr = db.fetchall(
            "SELECT * FROM gstr2b_cdnr WHERE company_gstin=? ORDER BY ret_period DESC, supplier_gstin",
            (sel_gstin,)
        )

    def _sum(rows, key):
        return round(sum(float(r.get(key) or 0) for r in rows), 2)

    inv_totals = {
        "count":   len(invoices),
        "taxable": _sum(invoices, "taxable_value"),
        "igst":    _sum(invoices, "igst"),
        "cgst":    _sum(invoices, "cgst"),
        "sgst":    _sum(invoices, "sgst"),
        "cess":    _sum(invoices, "cess"),
        "total":   _sum(invoices, "total_value"),
    }
    cdn_totals = {
        "count":   len(cdnr),
        "taxable": _sum(cdnr, "taxable_value"),
        "igst":    _sum(cdnr, "igst"),
        "cgst":    _sum(cdnr, "cgst"),
        "sgst":    _sum(cdnr, "sgst"),
        "cess":    _sum(cdnr, "cess"),
        "total":   _sum(cdnr, "total_value"),
    }

    return render_template(
        "gstr2b_records.html",
        all_gstins = all_gstins,
        periods    = periods,
        invoices   = invoices,
        cdnr       = cdnr,
        inv_totals = inv_totals,
        cdn_totals = cdn_totals,
        sel_gstin  = sel_gstin,
        sel_period = sel_period,
    )


# ════════════════════════════════════════════════════════════════════════════
# Vendor Insights
# ════════════════════════════════════════════════════════════════════════════

@app.route("/vendor-insights")
def vendor_insights():
    db        = get_db()
    orgs      = db.get_zoho_orgs()
    sel_gstin = request.args.get("gstin", "").upper().strip()

    # All unique vendors from purchase_bills
    vendors = db.get_distinct_vendors(sel_gstin or None)

    # Latest GST status per vendor
    gst_status_rows = db.get_vendor_gst_status_dashboard(sel_gstin or None)
    gst_map = {r["vendor_gstin"]: r for r in gst_status_rows}

    # Return filing summary
    return_rows = db.get_vendor_return_summary(sel_gstin or None)
    return_map  = {r["vendor_gstin"]: r for r in return_rows}

    # Build dashboard rows
    dashboard = []
    for v in vendors:
        gstin = (v.get("vendor_gstin") or "").strip().upper()
        gs    = gst_map.get(gstin, {})
        rs    = return_map.get(gstin, {})

        # Determine combined warning
        gst_warn    = gs.get("warning", "")
        return_warn = rs.get("pending_count", 0)

        if not gstin:
            combined_warn = "GST Not Available"
            warn_level    = "danger"
        elif gst_warn in ("GST Cancelled",):
            combined_warn = "GST Cancelled"
            warn_level    = "danger"
        elif gst_warn == "GST Suspended":
            combined_warn = "GST Suspended"
            warn_level    = "warning"
        elif gst_warn == "GST API Failed":
            combined_warn = "GST API Failed"
            warn_level    = "secondary"
        elif return_warn and int(return_warn) > 2:
            combined_warn = f"Multiple Months Pending ({return_warn})"
            warn_level    = "danger"
        elif return_warn and int(return_warn) > 0:
            combined_warn = f"Return Not Filed – {return_warn} Month(s)"
            warn_level    = "warning"
        elif gst_warn == "Compliant":
            combined_warn = "Compliant"
            warn_level    = "success"
        else:
            combined_warn = "Not Checked"
            warn_level    = "secondary"

        dashboard.append({
            "vendor_id":          v.get("vendor_id") or "—",
            "vendor_name":        v.get("vendor_name") or "—",
            "vendor_gstin":       gstin or "—",
            "bill_count":         v.get("bill_count", 0),
            "total_amount":       round(float(v.get("total_amount") or 0), 2),
            "last_bill_date":     v.get("last_bill_date") or "—",
            "gst_status":         gs.get("gst_status") or ("Not Available" if not gstin else "Not Checked"),
            "legal_name":         gs.get("legal_name") or "—",
            "trade_name":         gs.get("trade_name") or "—",
            "gst_type":           gs.get("gst_type") or "—",
            "last_gst_check":     gs.get("checked_at") or "—",
            "pending_months":     rs.get("pending_detail") or "—",
            "last_return_check":  rs.get("last_checked") or "—",
            "warning":            combined_warn,
            "warn_level":         warn_level,
        })

    # Summary counts
    summary = {
        "total":       len(dashboard),
        "compliant":   sum(1 for d in dashboard if d["warn_level"] == "success"),
        "warning":     sum(1 for d in dashboard if d["warn_level"] == "warning"),
        "danger":      sum(1 for d in dashboard if d["warn_level"] == "danger"),
        "suspended":   sum(1 for d in dashboard if d["gst_status"] == "Suspended"),
        "not_checked": sum(1 for d in dashboard if d["warn_level"] == "secondary"),
    }

    import config as _cfg
    api_key_set = bool(_cfg.GSTINCHECK_API_KEY)

    from src.scheduler import get_scheduled_jobs
    scheduled_jobs = get_scheduled_jobs()

    return render_template(
        "vendor_insights.html",
        zoho_orgs      = orgs,
        sel_gstin      = sel_gstin,
        dashboard      = dashboard,
        summary        = summary,
        api_key_set    = api_key_set,
        scheduled_jobs = scheduled_jobs,
    )


@app.route("/vendor-insights/check-gst-status", methods=["POST"])
def vi_check_gst_status():
    body      = request.json or {}
    sel_gstin = body.get("company_gstin", "").upper().strip()
    force     = bool(body.get("force", False))
    task_id   = f"vi_gst_{datetime.now().strftime('%H%M%S')}"
    _set_task(task_id, "running", "Starting GST status check…")

    def _run():
        run_gst_status_check_job(
            company_gstin = sel_gstin or None,
            task_setter   = _set_task,
            task_id       = task_id,
            force         = force,
        )

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/vendor-insights/check-return-filing", methods=["POST"])
def vi_check_return_filing():
    sel_gstin = request.json.get("company_gstin", "").upper().strip() if request.is_json else ""
    task_id   = f"vi_returns_{datetime.now().strftime('%H%M%S')}"
    _set_task(task_id, "running", "Starting return filing check…")

    def _run():
        run_return_filing_check_job(
            company_gstin = sel_gstin or None,
            task_setter   = _set_task,
            task_id       = task_id,
        )

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/vendor-insights/save-api-key", methods=["POST"])
def vi_save_api_key():
    key = (request.form.get("api_key") or "").strip()
    if not key:
        flash("API key cannot be empty.", "danger")
        return redirect(url_for("vendor_insights"))
    _update_env_value("GSTINCHECK_API_KEY", key)
    import config as _cfg
    _cfg.GSTINCHECK_API_KEY = key
    flash("gstincheck.co.in API key saved successfully.", "success")
    return redirect(url_for("vendor_insights"))


# ════════════════════════════════════════════════════════════════════════════
# API helpers
# ════════════════════════════════════════════════════════════════════════════

@app.route("/api/periods/<company_gstin>")
def api_periods(company_gstin: str):
    db = get_db()
    periods = db.get_available_periods(company_gstin.upper())
    return jsonify(periods)


@app.route("/api/recon-summary/<int:run_id>")
def api_recon_summary(run_id: int):
    db  = get_db()
    row = db.fetchone("SELECT * FROM recon_runs WHERE id=?", (run_id,))
    if not row:
        return jsonify({"error": "not found"}), 404
    return jsonify(row)


@app.route("/api/logs")
def api_logs():
    db   = get_db()
    logs = db.get_fetch_logs(50)
    return jsonify(logs)


# ════════════════════════════════════════════════════════════════════════════
# Zoho OAuth callback – exchanges auth code for refresh token automatically
# ════════════════════════════════════════════════════════════════════════════

@app.route("/oauth/callback")
def zoho_oauth_callback():
    """
    Zoho redirects here after user approves access.
    Exchanges the one-time code for access + refresh tokens and saves them.
    """
    code          = request.args.get("code", "")
    error         = request.args.get("error", "")
    accounts_server = request.args.get("accounts-server", "https://accounts.zoho.in")

    if error:
        flash(f"Zoho OAuth error: {error}", "danger")
        return redirect(url_for("settings"))

    if not code:
        flash("No authorization code received from Zoho.", "danger")
        return redirect(url_for("settings"))

    # Exchange code for tokens
    import requests as _req
    token_url = f"{accounts_server}/oauth/v2/token"
    resp = _req.post(token_url, data={
        "grant_type":    "authorization_code",
        "client_id":     config.DEFAULT_ZOHO_CLIENT_ID,
        "client_secret": config.DEFAULT_ZOHO_CLIENT_SECRET,
        "redirect_uri":  "http://127.0.0.1:5000/oauth/callback",
        "code":          code,
    }, timeout=15)

    data = resp.json()
    refresh_token = data.get("refresh_token", "")
    access_token  = data.get("access_token", "")

    if not refresh_token:
        flash(f"Token exchange failed: {data.get('error', data)}", "danger")
        return redirect(url_for("settings"))

    # Save refresh token to env file
    _update_env_value("ZOHO_REFRESH_TOKEN", refresh_token)

    # Update in-memory config so the running app uses it immediately
    config.DEFAULT_ZOHO_REFRESH_TOKEN = refresh_token

    # Also update the stored org record if it exists
    db = get_db()
    cm = get_credential_manager()
    org = db.get_zoho_org(config.DEFAULT_ZOHO_ORG_ID)
    if org:
        db.upsert_zoho_org({**org,
            "refresh_token_enc": cm.encrypt(refresh_token),
            "access_token_enc":  cm.encrypt(access_token) if access_token else org.get("access_token_enc"),
        })

    flash(
        "Zoho OAuth successful! Refresh token saved to env file and database.",
        "success",
    )
    return redirect(url_for("settings"))


def _update_env_value(key: str, value: str):
    """Update or append a key=value line in the env file."""
    env_path = config.BASE_DIR / "env"
    if not env_path.exists():
        env_path = config.BASE_DIR / ".env"

    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    found = False
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}\n"
            found = True
            break
    if not found:
        lines.append(f"{key}={value}\n")

    env_path.write_text("".join(lines), encoding="utf-8")


# ════════════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════════════

def _period_str(ret_period: str) -> str:
    try:
        return datetime.strptime(ret_period, "%m%Y").strftime("%b%Y")
    except Exception:
        return ret_period


# ════════════════════════════════════════════════════════════════════════════
# Bootstrap – seed default org from env on first run
# ════════════════════════════════════════════════════════════════════════════

def _seed_default_org():
    """If env has Zoho creds and no org is saved yet, auto-import it."""
    if not config.DEFAULT_ZOHO_ORG_ID:
        return
    db  = get_db()
    org = db.get_zoho_org(config.DEFAULT_ZOHO_ORG_ID)
    if org:
        return  # already imported
    try:
        cm = get_credential_manager()
        db.upsert_zoho_org({
            "org_id":             config.DEFAULT_ZOHO_ORG_ID,
            "org_name":           "Primary Org (from env)",
            "gstin":              "",
            "state_code":         "",
            "client_id_enc":      cm.encrypt(config.DEFAULT_ZOHO_CLIENT_ID),
            "client_secret_enc":  cm.encrypt(config.DEFAULT_ZOHO_CLIENT_SECRET),
            "refresh_token_enc":  cm.encrypt(config.DEFAULT_ZOHO_REFRESH_TOKEN),
            "access_token_enc":   None,
            "token_expires_at":   None,
        })
        logger.info("Auto-imported default Zoho org %s from environment.", config.DEFAULT_ZOHO_ORG_ID)
    except Exception as exc:
        logger.warning("Could not auto-import default org: %s", exc)


# ════════════════════════════════════════════════════════════════════════════
# Entry point
# ════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    _seed_default_org()
    # Start scheduler (skip in debug reload worker)
    if not config.DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        from src.scheduler import init_scheduler
        init_scheduler(_tasks, _tasks_lock)
    app.run(host=config.HOST, port=config.PORT, debug=config.DEBUG)
