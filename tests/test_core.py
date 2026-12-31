import pytest, core

@pytest.fixture
def con(tmp_path):
    return core.build(tmp_path / "t.db", tmp_path / "data")

def count(c, t, where="1"): return c.execute(f"SELECT COUNT(*) FROM {t} WHERE {where}").fetchone()[0]

def test_ingestion_and_volumes(con):
    assert count(con, "erp_orders") >= 50 and count(con, "tracking_events") >= 150 and count(con, "invoices") >= 50
    assert count(con, "duplicate_evidence", "source='tracking'") == 10

def test_idempotent(tmp_path):
    tables = ["erp_orders", "tracking_events", "invoices", "quarantine_records", "duplicate_evidence", "exceptions"]
    snap = lambda: [count(core.build(tmp_path / "t.db", tmp_path / "d"), t) for t in tables]
    assert snap() == snap()

def test_quarantine(con):
    reasons = " ".join(r[0] for r in con.execute("SELECT error_reason FROM quarantine_records"))
    for word in ("unrecognised date", "missing carrier", "invalid or negative"): assert word in reasons

def test_normalisation():
    assert core.parse_date("05/12/2026") == core.parse_date("Dec 05, 2026") == core.parse_date("2026-12-05")
    assert core.to_cents("€100") == 10800 and core.to_cents("$1,234.50") == 123450
    with pytest.raises(ValueError): core.to_cents("-5")

def test_all_exception_types(con):
    for t in ("SLA breach", "Billing overcharge", "Stalled shipment", "Orphan or conflict"):
        assert count(con, "exceptions", f"exception_type='{t}'") > 0

def test_money_and_no_double_counting(con):
    assert not con.execute("SELECT ref FROM exceptions WHERE impact_kind='overcharge' GROUP BY ref HAVING COUNT(*)>1").fetchall()
    dup = con.execute("SELECT e.impact_cents, v.amount_cents FROM exceptions e JOIN invoices v ON v.invoice_id=e.ref WHERE cause='Duplicate invoice'").fetchall()
    assert dup and all(a == b for a, b in dup)
    both = "exception_type='Stalled shipment' AND impact_cents>0 AND order_id IN (SELECT order_id FROM exceptions WHERE exception_type='SLA breach')"
    assert count(con, "exceptions", both) == 0

def test_tolerance(con):
    core.reconcile(con, 1000)
    assert count(con, "exceptions", "cause='Rate overcharge'") == 0

def test_email_validation(con):
    drafts = core.emails(con)
    assert len(drafts) == 2
    for exc, text in drafts.values():
        assert core.validate_email(con, exc, text) == []
        assert core.validate_email(con, exc, text + " ORD-7777 $1.23") == ["ORD-7777", "$1.23"]

def test_bad_files(tmp_path):
    c = core.connect()
    for name, text in (("a.json", "{broken"), ("b.json", "{}"), ("c.csv", 'a,b\n"x,1\n')):
        (tmp_path / name).write_text(text)
        assert core.ingest_file(c, "tracking", tmp_path / name) == (0, 0, 1)
    assert core.ingest_file(c, "erp", tmp_path / "none.csv") == (0, 0, 1)
    assert count(c, "quarantine_records") == 4

def test_bad_records():
    c = core.connect()
    ok = dict(event_id="E1", order_id="O1", event_type="PickedUp", event_timestamp="2026-12-01", carrier="DHL")
    bad = [{**ok, None: ["extra"]}, {**ok, "event_id": ["x"]}, "junk", {**ok, "carrier": "UPSN"}]
    assert core.ingest_records(c, "tracking", [ok] + bad) == (1, 0, 4)
    with pytest.raises(ValueError): core.to_cents("$5", "EUR")

def order(c, status):
    core.ingest_records(c, "erp", [dict(order_id="O1", customer_tier="Standard", order_date="2026-12-01",
        promised_delivery_date="2026-12-30", carrier="DHL", contracted_rate="100", shipment_status=status)])

def test_cancelled_but_delivered():
    c = core.connect(); order(c, "Cancelled")
    core.ingest_records(c, "tracking", [dict(event_id="E1", order_id="O1", event_type="Delivered", event_timestamp="2026-12-05", carrier="DHL")])
    core.reconcile(c)
    assert count(c, "exceptions", "cause='Status conflict'") == 1

def test_stalled_without_scans():
    c = core.connect(); order(c, "InTransit"); core.reconcile(c)
    assert count(c, "exceptions", "exception_type='Stalled shipment'") == 1

def test_tolerance_boundary():
    c = core.connect(); order(c, "Delivered")
    core.ingest_records(c, "invoice", [dict(invoice_id="I1", order_id="O1", carrier="DHL", invoice_date="2026-12-10", invoice_amount="102.00")])
    core.reconcile(c); assert count(c, "exceptions", "cause='Rate overcharge'") == 0
    core.reconcile(c, 1); assert count(c, "exceptions", "cause='Rate overcharge'") == 1
