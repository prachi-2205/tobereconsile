# Workflow: GSTR-2B Reconciliation

## Objective
Reconcile Purchase Bills and Vendor Credits from Zoho Books with GSTR-2B data from the GST portal, produce a line-by-line comparison, and export to Excel for CA/compliance review.

## Prerequisites
- Python 3.10+ installed
- Zoho Books API credentials (Client ID, Client Secret, Refresh Token)
- GSTR-2B JSON file(s) downloaded from the GST portal
- `requirements.txt` dependencies installed (`pip install -r requirements.txt`)

## Tools Used
| Tool | Location | Purpose |
|------|----------|---------|
| `app.py` | root | Flask web UI (primary interface) |
| `tools/zoho_auth.py` | tools/ | One-time OAuth setup |
| `tools/fetch_zoho_data.py` | tools/ | CLI Zoho data fetch |
| `tools/process_gstr2b.py` | tools/ | CLI GSTR-2B JSON import |
| `tools/run_reconciliation.py` | tools/ | CLI reconciliation runner |

## Phase 1 Scope
- B2B Purchase Invoices (Zoho Bills ↔ GSTR-2B B2B section)
- Vendor Credit Notes (Zoho Vendor Credits ↔ GSTR-2B CDNR section)
- Multiple GSTINs / Zoho organisations

## Step-by-Step Instructions

### Step 1: First-Time Setup

1. **Install Python dependencies**
   ```
   pip install -r requirements.txt
   ```

2. **Configure Zoho credentials** (if not already in `env` file)
   - Run: `python tools/zoho_auth.py`
   - Follow the prompts to get Client ID, Client Secret, and Refresh Token
   - Add them to the `env` file

3. **Start the web application**
   - Double-click `run.bat`  OR  run `python app.py`
   - Open `http://127.0.0.1:5000` in your browser

### Step 2: Configure Organisations & GSTINs (Web UI)

1. Go to **Settings & Credentials**
2. **Zoho Organisations tab**:
   - Click "Import from Environment Variables" (uses the `env` file automatically)
   - OR manually fill in Org ID, GSTIN, Client ID, Client Secret, Refresh Token
   - Add one entry per GST registration / Zoho organisation
3. **GST Registrations tab**:
   - Add each company GSTIN with its trade name
   - Optionally save GST portal username/password for reference

### Step 3: Fetch Zoho Books Data

**Via Web UI:**
1. Go to **Fetch / Upload Data**
2. Select the Zoho organisation
3. Set the date range (or leave blank for all data)
4. Click "Start Fetch" — runs in the background

**Via CLI (alternative):**
```bash
python tools/fetch_zoho_data.py --from-env --from 2024-04-01 --to 2024-03-31
# or for a specific org:
python tools/fetch_zoho_data.py --org-id 60027116474 --from 2024-04-01 --to 2024-03-31
```

### Step 4: Upload GSTR-2B JSON

**Download from GST Portal:**
1. Log in to `https://www.gst.gov.in`
2. Returns → GSTR-2B → Select period → View → Download JSON

**Via Web UI:**
1. Go to **Fetch / Upload Data**
2. Select the company GSTIN
3. Upload the downloaded JSON file
4. System auto-detects the return period from the file

**Via CLI:**
```bash
python tools/process_gstr2b.py --gstin 27AABCU9603R1ZX --file /path/to/GSTR2B_032024.json
```

### Step 5: Run Reconciliation

**Via Web UI:**
1. Go to **Reconciliation**
2. Select Company GSTIN
3. Select GSTR-2B period (auto-populated from uploaded files)
4. Optionally set Books date range
5. Click "Run Reconciliation"

**Via CLI:**
```bash
python tools/run_reconciliation.py --gstin 27AABCU9603R1ZX --period 032024
python tools/run_reconciliation.py --gstin 27AABCU9603R1ZX --period 032024 --export
```

### Step 6: Export Report

1. Go to **Reports & Export**
2. Find the reconciliation run
3. Click **Excel** button to download

The Excel file contains:
- **Summary sheet** – status counts by category
- **Invoices sheet** – all bill reconciliation rows
- **Credit Notes sheet** – all credit note reconciliation rows

---

## Reconciliation Logic

### Matching Algorithm (priority order)

1. **Exact Match** – Same Supplier GSTIN + normalised invoice number
2. **Fuzzy Match** – Same Supplier GSTIN + invoice number similarity ≥ 85%
3. **Value+Date Match** – Same Supplier GSTIN + taxable value within ₹1 + date within 5 days
4. **Unmatched** → flagged as Missing in GSTR-2B or Missing in Books

### Invoice Number Normalisation
- Common prefixes stripped: INV/, BILL/, PINV/, etc.
- Leading zeros removed from numeric segments
- Case-insensitive matching

### Status Codes
| Status | Meaning |
|--------|---------|
| `Matched` | Exact match, all values agree |
| `Matched (Rounding)` | Match with ≤ ₹1 rounding difference |
| `Value Mismatch` | Invoice found in both, but tax values differ |
| `Invoice No. Mismatch` | Likely same invoice, number formatted differently |
| `Missing in GSTR-2B` | In Zoho Books but not in GSTR-2B |
| `Missing in Books` | In GSTR-2B but not in Zoho Books |
| `Partial Match` | Some fields match |

---

## Multi-GSTIN Support

The system is designed for multiple GSTINs:
- Each Zoho Books organisation maps to one GSTIN
- Add multiple organisations in Settings
- Fetch and reconcile each GSTIN independently
- Results are isolated per GSTIN and period

---

## Data Storage

All data is stored in `data/gst_reco.db` (SQLite):
- `purchase_bills` – fetched from Zoho
- `vendor_credits` – fetched from Zoho
- `gstr2b_invoices` – parsed from uploaded JSON
- `gstr2b_cdnr` – parsed from uploaded JSON
- `recon_results` – reconciliation output
- `fetch_logs` – audit trail

---

## Troubleshooting

| Issue | Resolution |
|-------|-----------|
| "Token refresh failed" | Refresh token may have expired. Re-run `tools/zoho_auth.py` |
| "No periods available" | Upload a GSTR-2B JSON file first |
| "File GSTIN does not match" | Check you selected the correct GSTIN for the uploaded file |
| Tax breakdown shows all zeros | The bill may use a non-standard tax naming. Check raw JSON |
| Many "Missing in Books" | Verify date range covers the GSTR-2B period |

---

## Security Notes

- All API credentials are encrypted at rest using Fernet symmetric encryption
- The master key is stored at `~/.gst_reco/master.key` (user home directory)
- Never commit the `env` file, `data/gst_reco.db`, or `~/.gst_reco/master.key` to version control
- GST portal credentials are for reference storage; API automation is Phase 2

---

## Phase 2 Roadmap

- [ ] Direct GST portal API integration (via GSP)
- [ ] Import/Debit Note reconciliation (Section 9.3)
- [ ] ISD reconciliation
- [ ] Import of goods (IGST) reconciliation
- [ ] Automated email delivery of reports
- [ ] Month-over-month trend analysis
