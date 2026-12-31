import pandas as pd, plotly.express as px, streamlit as st
import core

st.set_page_config(page_title="SwiftShip Reconciliation", layout="wide")

@st.cache_resource
def load(tol):
    disk, mem = core.build(), core.connect()
    disk.backup(mem); disk.close()          # per-tolerance copy, visitors don't clash
    core.reconcile(mem, tol); return mem

st.sidebar.title("SwiftShip Logistics")
page = st.sidebar.radio("Page", ["Overview", "Exceptions", "Quarantine", "Communications"])
con = load(st.sidebar.slider("Billing tolerance (%)", 0, 20, 2))
df = pd.read_sql("SELECT * FROM exceptions", con)
orders = pd.read_sql("SELECT * FROM erp_orders", con)
pick = lambda label, col: st.sidebar.multiselect(label, sorted(df[col].unique()))
car, tier, kind = pick("Carrier", "carrier"), pick("Customer tier", "customer_tier"), pick("Exception type", "exception_type")
for col, sel in (("carrier", car), ("customer_tier", tier)):
    if sel: df, orders = df[df[col].isin(sel)], orders[orders[col].isin(sel)]
all_types = df
if kind: df = df[df.exception_type.isin(kind)]
df = df.assign(usd=df.impact_cents / 100)   # display only; totals are summed in cents

st.title(page)
if page == "Overview":
    active = orders[orders.shipment_status != "Cancelled"]
    late = all_types[all_types.exception_type == "SLA breach"].order_id.nunique()
    k = st.columns(4)
    k[0].metric("Total financial exposure", core.usd(int(df.impact_cents.sum())))
    k[1].metric("SLA breach rate", f"{100 * late / max(len(active), 1):.1f}%")
    k[2].metric("Overcharges found", core.usd(int(df[df.impact_kind == "overcharge"].impact_cents.sum())))
    k[3].metric("Quarantined records", con.execute("SELECT COUNT(*) FROM quarantine_records").fetchone()[0])
    st.caption("Exposure = invoice overcharges + estimated risk (assumed SLA penalties, unverified orphan invoices). SLA rate ignores the exception type filter; quarantine count ignores all filters.")
    total = lambda t: core.usd(con.execute(f"SELECT COALESCE(SUM({t[0]}),0) FROM {t[1]}").fetchone()[0])
    st.write(f"All records: invoiced {total(('amount_cents', 'invoices'))}, contracted {total(('contracted_cents', 'erp_orders'))}".replace("$", "\\$"))
    a, b = st.columns(2)
    a.plotly_chart(px.bar(df.groupby("exception_type", as_index=False).usd.sum(), x="exception_type", y="usd", title="Exposure by exception type"))
    b.plotly_chart(px.bar(df.groupby("carrier", as_index=False).usd.sum(), x="carrier", y="usd", title="Exposure by carrier"))
    a.plotly_chart(px.pie(df, names="exception_type", title="Exception count", hole=.5))
    b.plotly_chart(px.bar(df.groupby(["customer_tier", "impact_kind"], as_index=False).usd.sum(), x="customer_tier", y="usd", color="impact_kind", title="Exposure by customer tier"))
    a.plotly_chart(px.histogram(orders, x="shipment_status", title="Shipment status"))
    st.subheader("Top three fixes (all records)")
    st.table(pd.DataFrame([{"Rank": n, "Problem and root cause": r["cause"], "Orders": r["orders"], "Impact": core.usd(r["cents"]), "Fix": core.FIX[r["cause"]]} for n, r in enumerate(core.top_fixes(con), 1)]))
elif page == "Exceptions":
    df = df.sort_values("impact_cents", ascending=False).reset_index(drop=True)
    sel = st.dataframe(df[["order_id", "exception_type", "cause", "carrier", "customer_tier", "usd"]], on_select="rerun", selection_mode="single-row", hide_index=True)
    if df.empty: st.info("No exceptions match. Clear a filter.")
    else:
        e = df.iloc[sel.selection.rows[0] if sel.selection.rows and sel.selection.rows[0] < len(df) else 0]
        o, ev, inv = core.facts(con, e)
        st.info(core.diagnose(con, e).replace("$", "\\$").replace("\n", "  \n"))
        a, b, c = st.columns(3)
        a.subheader("ERP order")
        if o: a.json({"actual_delivery": next((x["event_timestamp"] for x in ev if x["event_type"] == "Delivered"), None), **{k: o[k] for k in o.keys() if k not in ("raw", "contracted_cents")}, "contracted_rate": core.usd(o["contracted_cents"])})
        else: a.write("No ERP order.")
        b.subheader("Tracking events")
        b.dataframe(pd.DataFrame([{k: x[k] for k in ("event_timestamp", "event_type", "location")} for x in ev]), hide_index=True)
        c.subheader("Invoices")
        for v in inv:
            c.json({"invoice_id": v["invoice_id"], "amount": core.usd(v["amount_cents"]), "difference": core.usd(v["amount_cents"] - o["contracted_cents"]) if o else None, "status": v["invoice_status"]})
elif page == "Quarantine":
    st.dataframe(pd.read_sql("SELECT * FROM quarantine_records", con), hide_index=True)
else:
    st.subheader("Three highest-impact exceptions")
    for e in con.execute("SELECT * FROM exceptions ORDER BY impact_cents DESC, exception_id LIMIT 3").fetchall():
        st.code(core.diagnose(con, e), language=None, wrap_lines=True)
    for name, (e, text) in core.emails(con).items():
        st.subheader(name)
        bad = core.validate_email(con, e, text)
        if bad: st.error(f"Unverified values: {bad}")
        else: st.code(text, language=None, wrap_lines=True)
