# SwiftShip reconciliation

Joins ERP, carrier tracking and billing data, finds exceptions, and shows them in Streamlit.

**Stack:** Python 3.11+, SQLite, pandas, Plotly, pytest. **Flow:** files → validate/normalise → SQLite (bad rows quarantined) → reconcile → dashboard. `core.py` is the pipeline, `app.py` the UI. Schema: `SCHEMA` in `core.py`.

## Run
    pip install -r requirements.txt
    python core.py        # builds data, database, handover outline (only if absent)
    pytest -q
    streamlit run app.py

## Deploy
Push this folder to GitHub, then on share.streamlit.io create an app from the repo with `app.py` as the main file. No API key needed.

## Rules
- Idempotency: primary keys on order, event and invoice IDs; unique quarantine rows.
- Billing: cancelled → full invoice; extra invoice → full invoice; else above tolerance → amount minus contract.
- SLA: delivered after, or still undelivered after, the promised day. Stalled: in transit, silent over 48 h.
- Exposure: overcharges plus risk (assumed penalty 20% Enterprise, 10% Standard; orphan invoice full value). Stalled adds nothing if SLA already counts it.

## Limitations
Synthetic data and FX rates, fixed snapshot date 2026-12-20, assumed penalties, no login, no live webhooks, no action buttons or quarantine replay. Emails are templates, not sent.

## Architecture
`data/` → `read_file` → `normalise` → `ingest_records` → SQLite → `reconcile` → `app.py`. Tables: erp_orders, tracking_events, invoices, exceptions, quarantine_records, duplicate_evidence, ingestion_batches, audit_log. No foreign keys, so orphans are kept.

## Testing
`pytest -q` runs `tests/test_core.py`, covering the pipeline, not the Streamlit UI.

## Ingestion and matching details
- Accepted dates: YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS (optional Z), DD/MM/YYYY, "Mon DD, YYYY". Slash dates are always day first. Other formats and UTC offsets are quarantined.
- Unreadable files are quarantined whole. Identical bad records share one quarantine row. A changed payload for an existing ID is quarantined and the first version kept.
- Any second invoice for an order counts as a duplicate (earliest date, then ID, is the original). Legitimate split or supplemental invoices would be flagged.
- FX: EUR 1.08, INR 0.012 (synthetic). Converted amounts can differ by a cent, so a 0% tolerance may flag rounding.
- A stalled shipment that is not yet late carries the assumed tier penalty as risk.
- The database is persistent: after editing existing source rows, delete `swiftship.db` to rebuild (quarantine history is lost). Restart the app to reload data.
