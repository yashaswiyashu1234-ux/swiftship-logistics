"""Pipeline: synthetic data -> ingest -> reconcile -> report. All money is integer cents."""
import csv, hashlib, json, random, re, sqlite3
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).parent
AS_OF = datetime(2026, 12, 20)                      # fixed "now" keeps results reproducible
FX = {"USD": "1", "EUR": "1.08", "INR": "0.012"}    # synthetic rates
PENALTY = {"Enterprise": 20, "Standard": 10}        # ASSUMED SLA penalty, % of rate (not contractual)
FILES = {"erp": "erp_orders.csv", "tracking": "tracking_events.json", "invoice": "invoices.csv"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS erp_orders(order_id TEXT PRIMARY KEY, customer_id TEXT, customer_name TEXT,
 customer_tier TEXT, order_date TEXT, promised_delivery_date TEXT, origin TEXT, destination TEXT,
 carrier TEXT, contracted_cents INTEGER, shipment_status TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS tracking_events(event_id TEXT PRIMARY KEY, order_id TEXT, event_type TEXT,
 event_timestamp TEXT, carrier TEXT, location TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS invoices(invoice_id TEXT PRIMARY KEY, order_id TEXT, carrier TEXT,
 invoice_date TEXT, amount_cents INTEGER, currency TEXT, invoice_status TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS exceptions(exception_id TEXT PRIMARY KEY, order_id TEXT, ref TEXT,
 exception_type TEXT, cause TEXT, carrier TEXT, customer_tier TEXT, description TEXT,
 impact_cents INTEGER, impact_kind TEXT, detected_at TEXT, resolution_status TEXT DEFAULT 'Open');
CREATE TABLE IF NOT EXISTS quarantine_records(quarantine_id INTEGER PRIMARY KEY, source_system TEXT,
 raw_record TEXT, error_reason TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
 resolution_status TEXT DEFAULT 'Open', UNIQUE(source_system, raw_record));
CREATE TABLE IF NOT EXISTS duplicate_evidence(source TEXT, row_no INTEGER, record_id TEXT, raw TEXT,
 UNIQUE(source, row_no, raw));
CREATE TABLE IF NOT EXISTS ingestion_batches(batch_id INTEGER PRIMARY KEY, source TEXT, inserted INTEGER,
 duplicates INTEGER, quarantined INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, action TEXT, detail TEXT,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS i_ev ON tracking_events(order_id);
CREATE INDEX IF NOT EXISTS i_inv ON invoices(order_id);
"""

def generate(folder=ROOT / "data", seed=42):
    r = random.Random(seed); folder.mkdir(exist_ok=True)
    orders, events, invoices = [], [], []
    for n in range(1, 61):
        oid, car = f"ORD-{n:04}", r.choice(["DHL", "FEDX", "BLUD", "UPSN"])
        start = AS_OF - timedelta(days=r.randint(8, 25)); due = start + timedelta(days=5)
        status = "Cancelled" if n % 12 == 0 else "InTransit" if n % 7 == 0 else "Delivered"
        rate, cust = r.randint(400, 2500), r.randint(1, 12)
        orders.append(dict(order_id=oid, customer_id=f"C{cust:02}", customer_name=f"Customer {cust:02}",
            customer_tier="Enterprise" if cust <= 4 else "Standard",
            order_date=start.strftime("%d/%m/%Y"),
            promised_delivery_date=due.strftime(r.choice(["%Y-%m-%d", "%d/%m/%Y", "%b %d, %Y"])),
            origin=r.choice(["Dallas", "Chicago", "Newark"]), destination=r.choice(["Miami", "Seattle", "Denver"]),
            carrier=car, contracted_rate=f"${rate:,}.00", shipment_status=status))
        if status != "Cancelled":
            end = due - timedelta(hours=r.randint(2, 20)) if n % 5 else due + timedelta(days=r.randint(2, 4))
            steps = [("PickedUp", start + timedelta(hours=6)), ("InTransit", start + timedelta(days=1)),
                     ("InTransit", start + timedelta(days=2)), ("OutForDelivery", end - timedelta(hours=4)),
                     ("Delivered", end)]
            if status == "InTransit": steps = steps[:3]
            if n in (9, 18): steps = steps[:-1]          # ERP says Delivered, carrier disagrees
            for kind, ts in steps:
                events.append(dict(event_id=f"EVT-{len(events)+1:05}", order_id=oid, event_type=kind,
                    event_timestamp=ts.isoformat(), carrier=car, location=r.choice(["Hub A", "Hub B"])))
        amount = rate + (r.randint(80, 400) if n % 6 == 0 else 0)
        cur = "EUR" if n % 11 == 0 else "USD"
        money = f"€{amount / 1.08:.2f}" if cur == "EUR" else r.choice([f"${amount:,}.00", str(amount)])
        invoices.append(dict(invoice_id=f"INV-{n:04}", order_id=oid, carrier=car,
            invoice_date=(due + timedelta(days=2)).strftime("%Y-%m-%d"), invoice_amount=money,
            currency=cur, invoice_status="Pending"))
    # deliberate faults
    events += [dict(e) for e in r.sample(events, 10)]                       # duplicate webhooks
    r.shuffle(events)                                                       # out of order
    events += [dict(events[0], event_id=f"EVT-X{i}", order_id=f"ORD-99{i:02}") for i in range(3)]  # orphans
    events += [dict(events[0], event_id="EVT-BAD1", event_timestamp="not-a-date"),
               dict(events[0], event_id="EVT-BAD2", carrier="")]
    invoices += [dict(invoices[i], invoice_id=f"INV-D{i:03}") for i in (2, 16, 30)]   # duplicate billing
    invoices += [dict(invoices[0], invoice_id="INV-ORPH", order_id="ORD-9999"),
                 dict(invoices[0], invoice_id="INV-BAD1", invoice_amount="abc"),
                 dict(invoices[0], invoice_id="INV-BAD2", carrier="")]
    for name, rows in (("erp_orders.csv", orders), ("invoices.csv", invoices)):
        with open(folder / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, rows[0].keys()); w.writeheader(); w.writerows(rows)
    (folder / "tracking_events.json").write_text(json.dumps(events, indent=1))

def parse_date(s):
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%d/%m/%Y", "%b %d, %Y"):
        try: return datetime.strptime(str(s).strip(), fmt)
        except ValueError: pass
    raise ValueError(f"unrecognised date '{s}'")

def to_cents(text, currency="USD"):
    s = str(text).strip()
    for sym, code in (("€", "EUR"), ("₹", "INR"), ("$", "USD"), ("EUR", "EUR"), ("INR", "INR"), ("USD", "USD")):
        if sym in s:
            if currency != code and (currency != "USD" or sym == "$"): raise ValueError(f"currency conflict in '{text}'")
            currency, s = code, s.replace(sym, "")
    if currency not in FX: raise ValueError(f"unsupported currency '{currency}'")
    s = s.replace(",", "").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", s): raise ValueError(f"invalid or negative amount '{text}'")
    return int((Decimal(s) * Decimal(FX[currency]) * 100).quantize(Decimal(1), ROUND_HALF_UP))

def usd(cents): return f"${Decimal(cents) / 100:,.2f}"

def normalise(source, x):
    need = {"erp": "order_id customer_tier promised_delivery_date carrier contracted_rate shipment_status",
            "tracking": "event_id order_id event_type event_timestamp carrier",
            "invoice": "invoice_id order_id carrier invoice_date invoice_amount"}[source].split()
    missing = [k for k in need if not str(x.get(k) or "").strip()]
    if missing: raise ValueError("missing " + ", ".join(missing))
    if None in x: raise ValueError("more values than CSV columns")
    if any(isinstance(v, (list, dict)) for v in x.values()): raise ValueError("nested value in field")
    raw = json.dumps(x, sort_keys=True)
    iso = lambda k: parse_date(x[k]).isoformat()
    if source == "erp":
        if x["customer_tier"] not in PENALTY: raise ValueError("unknown customer tier")
        if x["shipment_status"] not in ("Delivered", "InTransit", "Cancelled"): raise ValueError("unknown status")
        due = parse_date(x["promised_delivery_date"]).replace(hour=23, minute=59, second=59)
        return (x["order_id"], x.get("customer_id"), x.get("customer_name"), x["customer_tier"],
                iso("order_date"), due.isoformat(), x.get("origin"), x.get("destination"), x["carrier"],
                to_cents(x["contracted_rate"]), x["shipment_status"], raw)
    if source == "tracking":
        if x["event_type"] not in ("PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"):
            raise ValueError("unknown event type")
        return (x["event_id"], x["order_id"], x["event_type"], iso("event_timestamp"), x["carrier"], x.get("location"), raw)
    return (x["invoice_id"], x["order_id"], x["carrier"], iso("invoice_date"),
            to_cents(x["invoice_amount"], x.get("currency") or "USD"), x.get("currency"), x.get("invoice_status"), raw)

def connect(path=":memory:"):
    con = sqlite3.connect(path, check_same_thread=False); con.row_factory = sqlite3.Row
    con.executescript(SCHEMA); return con

def ingest_records(con, source, records):
    table, key = {"erp": ("erp_orders", "order_id"), "tracking": ("tracking_events", "event_id"),
                  "invoice": ("invoices", "invoice_id")}[source]
    ins = dup = bad = 0
    seen = set()
    with con:
        for i, x in enumerate(records):
            try:
                row = normalise(source, x)
                old = con.execute(f"SELECT raw FROM {table} WHERE {key}=?", (row[0],)).fetchone()
                if old and old["raw"] != row[-1]: raise ValueError(f"conflicting payload for existing {key} {row[0]}")
                if old:
                    dup += 1   # evidence only; a re-run of the same row is ignored by UNIQUE
                    if row[-1] in seen:
                        con.execute("INSERT OR IGNORE INTO duplicate_evidence VALUES(?,?,?,?)", (source, i, row[0], row[-1]))
                else:
                    con.execute(f"INSERT INTO {table} VALUES({','.join('?' * len(row))})", row); ins += 1
                seen.add(row[-1])
            except (ValueError, TypeError, AttributeError, ArithmeticError, sqlite3.Error) as e:
                bad += con.execute("INSERT OR IGNORE INTO quarantine_records(source_system,raw_record,error_reason) VALUES(?,?,?)",
                                   (source, json.dumps({str(k): v for k, v in x.items()} if isinstance(x, dict) else x, sort_keys=True, default=str), str(e))).rowcount
        con.execute("INSERT INTO ingestion_batches(source,inserted,duplicates,quarantined) VALUES(?,?,?,?)", (source, ins, dup, bad))
        con.execute("INSERT INTO audit_log(action,detail) VALUES('ingest',?)", (f"{source}: {ins} new",))
    return ins, dup, bad

def read_file(path):
    if path.suffix == ".json":
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list): raise ValueError("JSON top level must be a list")
        return rows
    with open(path, newline="", encoding="utf-8-sig") as f: return list(csv.DictReader(f, strict=True))

def ingest_file(con, source, path):
    """A file that cannot be read is quarantined whole; other sources still load."""
    try: records = read_file(path)
    except (OSError, ValueError, csv.Error, RecursionError) as e:
        content = path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""
        with con:
            con.execute("INSERT OR IGNORE INTO quarantine_records(source_system,raw_record,error_reason) VALUES(?,?,?)",
                        (source, f"{path.name}\n{content}", f"unreadable file: {e}"))
        return 0, 0, 1
    return ingest_records(con, source, records)

def reconcile(con, tolerance_pct=2):
    found = []
    def add(kind, cause, order, ref, carrier, tier, text, cents, money):
        found.append((f"{kind}:{cause}:{ref}", order, ref, kind, cause, carrier, tier, text, cents, money, AS_OF.isoformat()))
    orders = {o["order_id"]: o for o in con.execute("SELECT * FROM erp_orders")}
    for oid, o in orders.items():
        ev = con.execute("SELECT * FROM tracking_events WHERE order_id=? ORDER BY event_timestamp", (oid,)).fetchall()
        done = next((e["event_timestamp"] for e in ev if e["event_type"] == "Delivered"), None)
        due, status = datetime.fromisoformat(o["promised_delivery_date"]), o["shipment_status"]
        common = (oid, oid, o["carrier"], o["customer_tier"])
        if status == "Cancelled":
            if done: add("Orphan or conflict", "Status conflict", *common, f"ERP says Cancelled; carrier delivery event: {done}.", 0, "risk")
            continue
        if (status == "Delivered") != bool(done):
            add("Orphan or conflict", "Status conflict", *common, f"ERP says {status}; carrier delivery event: {done or 'none'}.", 0, "risk")
        end = datetime.fromisoformat(done) if done else AS_OF
        late = end > due and (done or status == "InTransit")
        penalty = o["contracted_cents"] * PENALTY[o["customer_tier"]] + 50
        penalty //= 100
        if late:
            add("SLA breach", "Late delivery" if done else "Overdue, undelivered", *common,
                f"Promised {due.isoformat()}, {'delivered ' + done if done else 'undelivered at ' + end.isoformat()}; delay {(end - due).total_seconds() / 3600:.1f} h.", penalty, "risk")
        if status == "InTransit" and not done:
            last = ev[-1]["event_timestamp"] if ev else o["order_date"]
            gap = (AS_OF - datetime.fromisoformat(last)).total_seconds() / 3600
            if gap > 48:   # no extra money if the SLA penalty already counts it
                add("Stalled shipment", "No tracking update", *common, f"{'Last update' if ev else 'No scans since order date'} {last}; silent {gap:.0f} h.", 0 if late else penalty, "risk")
    billed = set()
    for v in con.execute("SELECT * FROM invoices ORDER BY invoice_date, invoice_id").fetchall():
        o, amt, iid = orders.get(v["order_id"]), v["amount_cents"], v["invoice_id"]
        base = (v["order_id"], iid, v["carrier"], o["customer_tier"] if o else "Unknown")
        if not o:
            add("Orphan or conflict", "Orphan invoice", *base, f"{iid} has no ERP order.", amt, "risk"); continue
        # elif chain: each invoice's dollars are counted once
        if o["shipment_status"] == "Cancelled":
            add("Billing overcharge", "Cancelled shipment billed", *base, f"{iid} bills a cancelled order.", amt, "overcharge")
        elif v["order_id"] in billed:
            add("Billing overcharge", "Duplicate invoice", *base, f"{iid} bills an already invoiced order.", amt, "overcharge")
        elif amt * 100 > o["contracted_cents"] * (100 + tolerance_pct):
            add("Billing overcharge", "Rate overcharge", *base, f"{iid}: {usd(amt)} vs contract {usd(o['contracted_cents'])}.", amt - o["contracted_cents"], "overcharge")
        billed.add(v["order_id"])
    for e in con.execute("SELECT * FROM tracking_events WHERE order_id NOT IN (SELECT order_id FROM erp_orders)").fetchall():
        add("Orphan or conflict", "Orphan tracking", e["order_id"], e["event_id"], e["carrier"], "Unknown", f"{e['event_id']} has no ERP order.", 0, "risk")
    with con:
        for f in found:
            con.execute("""INSERT INTO exceptions(exception_id,order_id,ref,exception_type,cause,carrier,customer_tier,description,impact_cents,impact_kind,detected_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(exception_id) DO UPDATE SET description=excluded.description, impact_cents=excluded.impact_cents""", f)
        ids = [f[0] for f in found]
        con.execute(f"DELETE FROM exceptions WHERE exception_id NOT IN ({','.join('?' * len(ids))})", ids)

def build(db=ROOT / "swiftship.db", data=ROOT / "data"):
    if not any((data / n).exists() for n in FILES.values()): generate(data)
    con = connect(str(db))
    for source, name in FILES.items(): ingest_file(con, source, data / name)
    reconcile(con); return con

FIX = {"Duplicate invoice": "Block a second invoice per order before payment.",
       "Cancelled shipment billed": "Send cancellations to billing and auto-hold those invoices.",
       "Rate overcharge": "Match every invoice to the contracted rate before approval.",
       "Late delivery": "Alert on at-risk orders before the promised date; review carrier lanes.",
       "Overdue, undelivered": "Escalate overdue shipments daily.",
       "Orphan invoice": "Hold invoices with no ERP order until verified.",
       "No tracking update": "Page the carrier after 48 h without a scan."}

def top_fixes(con, n=3):
    return con.execute("""SELECT cause, COUNT(DISTINCT order_id) orders, SUM(impact_cents) cents FROM exceptions
        GROUP BY cause HAVING cents>0 ORDER BY cents DESC, cause LIMIT ?""", (n,)).fetchall()

def facts(con, exc):
    o = con.execute("SELECT * FROM erp_orders WHERE order_id=?", (exc["order_id"],)).fetchone()
    ev = con.execute("SELECT * FROM tracking_events WHERE order_id=? ORDER BY event_timestamp", (exc["order_id"],)).fetchall()
    inv = con.execute("SELECT * FROM invoices WHERE order_id=? ORDER BY invoice_id", (exc["order_id"],)).fetchall()
    return o, ev, inv

def diagnose(con, exc):
    o, ev, inv = facts(con, exc)
    v = next((i for i in inv if i["invoice_id"] == exc["ref"]), inv[0] if inv else None)
    lines = [f"Order {exc['order_id']} | {exc['carrier']} | {exc['customer_tier']}", f"Root cause: {exc['cause']}. {exc['description']}"]
    if o: lines.append(f"Promised: {o['promised_delivery_date']}. Contracted: {usd(o['contracted_cents'])}.")
    if ev: lines.append("Events: " + "; ".join(f"{e['event_type']} {e['event_timestamp']}" for e in ev))
    if v: lines.append(f"Invoice {v['invoice_id']}: {usd(v['amount_cents'])}." + (f" Difference from contract: {usd(v['amount_cents'] - o['contracted_cents'])}." if o else ""))
    lines.append("Action: " + FIX.get(exc["cause"], "Verify both source systems and correct the wrong one."))
    return "\n".join(lines)

def emails(con):
    pick = lambda t: con.execute("SELECT * FROM exceptions WHERE exception_type=? AND customer_tier!='Unknown' ORDER BY impact_cents DESC, exception_id LIMIT 1", (t,)).fetchone()
    out = {}
    b = pick("Billing overcharge")
    if b:
        o = facts(con, b)[0]; v = con.execute("SELECT * FROM invoices WHERE invoice_id=?", (b["ref"],)).fetchone()
        out["Carrier dispute"] = (b, f"""Subject: Dispute of invoice {v['invoice_id']} for order {o['order_id']}

Hello {b['carrier']} billing team,

We dispute invoice {v['invoice_id']} for order {o['order_id']}.
Contracted amount: {usd(o['contracted_cents'])}
Invoiced amount: {usd(v['amount_cents'])}
Difference: {usd(v['amount_cents'] - o['contracted_cents'])}
Amount disputed: {usd(b['impact_cents'])}
Reason: {b['cause']}. {'This shipment was cancelled, so the full invoice is disputed.' if b['cause'] == 'Cancelled shipment billed' else ''}

Please send a credit note or corrected invoice and confirm in writing.

SwiftShip Operations""")
    s = pick("SLA breach")
    if s:
        o = facts(con, s)[0]
        out["Customer update"] = (s, f"""Subject: Update on your shipment {o['order_id']}

Hello {o['customer_name']},

Your shipment {o['order_id']} with {s['carrier']} missed its promised delivery time.
{s['description']}
We have logged this as a service exception for follow-up with the carrier.
Next, our operations team will review the cause and confirm the outcome with you.

SwiftShip Operations""")
    return out

def validate_email(con, exc, text):
    """Return every ID, amount or timestamp in the text that the database records don't support."""
    o, ev, inv = facts(con, exc)
    ids = {exc["order_id"]} | {i["invoice_id"] for i in inv}
    money = {usd(exc["impact_cents"])}
    if o:
        money.add(usd(o["contracted_cents"]))
        for i in inv: money |= {usd(i["amount_cents"]), usd(i["amount_cents"] - o["contracted_cents"])}
    times = {e["event_timestamp"] for e in ev} | {AS_OF.isoformat()} | ({o["promised_delivery_date"]} if o else set())
    return [t for pat, ok in ((r"(?:ORD|INV)-[A-Z0-9]+", ids), (r"\$-?[\d,]+\.\d\d", money), (r"\d{4}-\d\d-\d\dT[\d:]+", times))
            for t in re.findall(pat, text) if t not in ok]

def handover(con):
    q = lambda s: con.execute(s).fetchall()
    rows = lambda s: "\n".join(f"- {r[0]}: {usd(r[1])}" for r in q(s))
    text = f"""# SwiftShip handover: evidence pack and outline (rewrite in your own words)

Synthetic data, snapshot {AS_OF.date()}. Figures cover this dataset, not a proven monthly saving.

## 1. Diagnosis
Invoice overcharges:
{rows("SELECT 'Total', COALESCE(SUM(impact_cents),0) FROM exceptions WHERE impact_kind='overcharge'")}
Estimated risk (assumed penalties and unverified orphan invoices):
{rows("SELECT cause, SUM(impact_cents) FROM exceptions WHERE impact_kind='risk' GROUP BY cause HAVING SUM(impact_cents)>0")}
Top fixes:
""" + "\n".join(f"{n}. {r['cause']}: {usd(r['cents'])}, {r['orders']} orders. {FIX[r['cause']]}" for n, r in enumerate(top_fixes(con), 1)) + f"""

## 2. Day 1
Note: file ingestion, quarantine, 4 exception types, dashboard, 2 email drafts.

## 3. Next 30 days
Note: live carrier webhooks, real penalty terms, FX source, authentication. State dependencies.

## 4. Weeks 2-4: needs SwiftShip IT
Note: ERP export/API access, carrier credentials, billing approval hook.

## 5. Runbook
Note: carrier feed down (who to call, how to replay files); quarantine growing (who reviews, how often).
Current quarantine count: {q('SELECT COUNT(*) FROM quarantine_records')[0][0]}

## 6. 30-day KPIs
Note: set targets for SLA breach rate, overcharge dollars, quarantine age, orders silent over 48 h.
"""
    if not (ROOT / "CUSTOMER_HANDOVER.md").exists():   # never overwrite your edits
        (ROOT / "CUSTOMER_HANDOVER.md").write_text(text, encoding="utf-8")

if __name__ == "__main__":
    c = build(); handover(c)
    for t in ("erp_orders", "tracking_events", "invoices", "quarantine_records", "duplicate_evidence", "exceptions"):
        print(t, c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
    print([tuple(r) for r in top_fixes(c)])
    print({k: validate_email(c, *v) for k, v in emails(c).items()})
