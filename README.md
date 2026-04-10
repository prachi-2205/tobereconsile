# GST Reconciliation

A Flask web application for reconciling GSTR-2B data against Zoho Books purchase records.

## Features
- Fetch purchase bills and vendor credits from Zoho Books
- Upload or live-fetch GSTR-2B JSON from GST Portal
- Automated reconciliation with field-level matching (Invoice No, Basic Amount, IGST, CGST, SGST, Bill Amount)
- Partial Match detection with detailed remarks
- Export reconciliation reports to Excel
- Zoho Books Records and GSTR-2B Records viewer tabs

## Setup
1. Install dependencies: `pip install -r requirements.txt`
2. Configure credentials in `env` file
3. Run: `python app.py`
4. Open: http://127.0.0.1:5000
