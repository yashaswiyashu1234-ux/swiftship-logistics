# SwiftShip handover: evidence pack and outline (rewrite in your own words)

Synthetic data, snapshot 2026-12-20. Figures cover this dataset, not a proven monthly saving.

## 1. Diagnosis
Invoice overcharges:
- Total: $17,307.00
Estimated risk (assumed penalties and unverified orphan invoices):
- Late delivery: $2,009.40
- Orphan invoice: $1,526.00
- Overdue, undelivered: $1,710.40
Top fixes:
1. Cancelled shipment billed: $11,050.00, 5 orders. Send cancellations to billing and auto-hold those invoices.
2. Duplicate invoice: $5,135.00, 3 orders. Block a second invoice per order before payment.
3. Late delivery: $2,009.40, 10 orders. Alert on at-risk orders before the promised date; review carrier lanes.

## 2. Day 1
Note: file ingestion, quarantine, 4 exception types, dashboard, 2 email drafts.

## 3. Next 30 days
Note: live carrier webhooks, real penalty terms, FX source, authentication. State dependencies.

## 4. Weeks 2-4: needs SwiftShip IT
Note: ERP export/API access, carrier credentials, billing approval hook.

## 5. Runbook
Note: carrier feed down (who to call, how to replay files); quarantine growing (who reviews, how often).
Current quarantine count: 4

## 6. 30-day KPIs
Note: set targets for SLA breach rate, overcharge dollars, quarantine age, orders silent over 48 h.

## Facts to use in your draft (delete this section afterwards)
- Baseline SLA breach rate: 32.7% (18 of 55 non-cancelled orders)
- Baseline invoice overcharges: $17,307.00
- Baseline stalled shipments: 8
- Baseline quarantined records: 4
- Broken or missing feed file: the pipeline quarantines it as "unreadable file" and loads the other sources. Replay: restore the file, run `python core.py`, restart the app.
- A silent but valid feed raises no file alert; it only shows as stalled shipments after 48 h.
- Quarantine has no edit or resolve screen: correct the source file and re-run. The old row stays.
