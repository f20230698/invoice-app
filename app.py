import time
from datetime import datetime
from html import escape
from pathlib import Path

import streamlit as st

import engine
import reader
import store

st.set_page_config(page_title="Invoice Desk", page_icon=":material/receipt_long:", layout="wide")
SAMPLES = Path(__file__).parent / "sample_invoices"
PAUSE = 0.6   # short pause so people can follow each check on screen
PAGES = ["Process an invoice", "Review queue", "Dashboard"]
STEPS = ["Upload", "Read", "Validate", "Vendor", "Duplicate", "PO match", "Decide"]
WORD = {"Pass": "Passed", "Review": "Needs review", "Reject": "Rejected", "run": "Working", "wait": "Waiting",
        "Stop": "Stopped"}
MARK = {"Pass": "✓", "Review": "!", "Reject": "✕", "Stop": "✕"}
TONE = {"Approve": "Pass", "Needs review": "Review", "Reject": "Reject"}

st.markdown("""<style>
.block-container {padding-top: 2.2rem; max-width: 1240px;}
.track {display: grid; grid-template-columns: repeat(7, 1fr); gap: 8px; margin: 4px 0 12px;}
.track div {border: 1px solid #d9e0e8; border-top-width: 4px; border-radius: 8px; padding: 10px 12px; background: #fff;}
.track b {display: block; font-size: 15px;}
.track span {font-size: 13px; color: #56657a;}
.track .Pass {border-top-color: #2e7d4f;} .track .Pass span {color: #22633d;}
.track .Review {border-color: #c98a12; background: #fff8e8;} .track .Review span {color: #7c5200;}
.track .Reject, .track .Stop {border-color: #b3372f; background: #fdf0ef;} .track .Reject span, .track .Stop span {color: #942a23;}
.track .run {border-color: #1d4e89; background: #eef4fb;} .track .run span {color: #1d4e89;}
.verdict {border-radius: 10px; padding: 18px 22px; margin-bottom: 14px;}
.verdict h2 {padding: 0; margin: 0 0 6px; font-size: 26px;}
.verdict ul {margin: 0; padding-left: 20px;} .verdict p {margin: 0;}
.verdict.Pass {background: #eaf5ee; color: #184a2d;} .verdict.Pass h2 {color: #184a2d;}
.verdict.Review {background: #fff4d9; color: #5f3f00;} .verdict.Review h2 {color: #5f3f00;}
.verdict.Reject {background: #fbe6e4; color: #7a211b;} .verdict.Reject h2 {color: #7a211b;}
.brand {font-size: 30px; font-weight: 700; color: #1d4e89; line-height: 1.15; margin-bottom: 4px;}
.compare {width: 100%; border-collapse: collapse; margin-bottom: 20px; font-size: 15px;}
.compare th, .compare td {text-align: left; padding: 8px 10px; border: 0; border-bottom: 1px solid #d9e0e8;}
.compare thead th {color: #56657a; font-weight: 400;} .compare tbody th {font-weight: 400; color: #56657a; white-space: nowrap;}
.compare .diff th, .compare .diff td {background: #fff4d9; color: #5f3f00; font-weight: 600;}
@media (max-width: 760px) {.track {grid-template-columns: repeat(2, 1fr);}}
</style>""", unsafe_allow_html=True)


def api_key():
    try:
        return st.secrets["GEMINI_API_KEY"]
    except Exception:
        return None


def track(states):
    cells = ""
    for step in STEPS:
        state = states.get(step, "wait")
        cells += (f'<div class="{state}"><b>{step}</b>'
                  f'<span>{MARK.get(state, "")} {WORD[state]}</span></div>')
    return f'<div class="track">{cells}</div>'


def finished_track(run):
    states = {"Upload": "Pass", "Read": "Pass", "Decide": TONE[run["decision"]]}
    states.update({c["check"]: c["status"] for c in run["checks"]})
    return track(states)


def comparison(run):
    """Rows of (field, invoice, our records, differs) for the side-by-side table."""
    inv = run["invoice"]
    vendor = next((v for v in engine.load_csv("vendors.csv") if v["vendor_id"] == run["vendor_id"]), None)
    po = next((p for p in engine.load_csv("purchase_orders.csv") if p["po_number"] == run["po_number"]), None)
    line = (inv.get("line_items") or [{}])[0]
    money = lambda x: "Not printed" if x is None else engine.rupees(x)
    text = lambda x: x or "Not printed"
    status = {c["check"]: c["status"] for c in run["checks"]}
    price, amount = line.get("unit_price"), engine.before_tax(inv)
    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")

    seen = {"Reject": "Already received", "Review": "Similar one received"}.get(status.get("Duplicate"), "")
    acct = inv.get("bank_account")
    billed = run.get("billed_before") or 0
    po_text = "No record"
    if po:
        po_text = engine.rupees(po["amount_before_tax"])
        if billed:
            po_text += f" ordered, {engine.rupees(billed)} already billed"
    wrong_total = None not in (sub, tax, total) and abs(sub + tax - total) > engine.ROUNDING
    return [
        ("Vendor", text(inv.get("vendor_name")), vendor["name"] if vendor else "No record", vendor is None),
        ("Bank account", text(acct), vendor["bank_account"] if vendor else "No record",
         bool(vendor and acct and engine.compact(acct) != engine.compact(vendor["bank_account"]))),
        ("Invoice number", text(inv.get("invoice_number")), seen, bool(seen) or not inv.get("invoice_number")),
        ("Invoice date", text(inv.get("invoice_date")), "", not inv.get("invoice_date")),
        ("PO number", text(inv.get("po_number")), run["po_number"] or "No record",
         engine.compact(inv.get("po_number")) != engine.compact(run["po_number"]) or not run["po_number"]),
        ("Quantity", "Not printed" if line.get("quantity") is None else f"{line['quantity']:g}",
         f"{po['quantity']:g}" if po else "No record", False),
        ("Unit price", money(price), engine.rupees(po["unit_price"]) if po else "No record",
         bool(po and price and abs(price / po["unit_price"] - 1) > engine.TOLERANCE + 1e-9)),
        ("Before tax", money(sub), po_text,
         bool(po and amount and (billed + amount) / po["amount_before_tax"] - 1 > engine.TOLERANCE + 1e-9)),
        ("Tax", money(tax), "", False),
        ("Total", money(total), f"Should be {engine.rupees(sub + tax)}" if wrong_total else "",
         wrong_total or total is None),
    ]


def comparison_table(run):
    rows = "".join(
        f'<tr class="{"diff" if differs else ""}"><th>{field}</th><td>{escape(str(theirs))}</td>'
        f'<td>{escape(str(ours))}</td><td>{"Check" if differs else ""}</td></tr>'
        for field, theirs, ours, differs in comparison(run))
    return ('<table class="compare"><thead><tr><th></th><th>Invoice</th><th>Our records</th><th></th></tr></thead>'
            f"<tbody>{rows}</tbody></table>")


def show_run(run):
    st.markdown(finished_track(run), unsafe_allow_html=True)
    # Text from invoices is escaped, so a PDF can never inject code into the page
    why = "".join(f"<li>{escape(x)}</li>" for x in run["reasons"])
    why = f"<ul>{why}</ul>" if why else "<p>Every check passed, so no one needs to look at this invoice.</p>"
    st.markdown(f'<div class="verdict {TONE[run["decision"]]}"><h2>{run["decision"]}</h2>{why}</div>',
                unsafe_allow_html=True)
    for q in run["questions"]:
        st.info(f"**Question for the reviewer:** {q}", icon=":material/help:")
    left, right = st.columns([5, 7], gap="large")
    with left:
        st.markdown("##### The invoice")
        if run.get("picture"):
            st.image(run["picture"], width="stretch")
        else:
            st.caption("No preview is available for this file.")
    with right:
        st.markdown("##### Invoice compared with our records")
        st.markdown(comparison_table(run), unsafe_allow_html=True)
        st.markdown("##### What each check found")
        for c in run["checks"]:
            with st.expander(f"{c['check']}: {WORD[c['status']]}", expanded=c["status"] != "Pass"):
                for line in c["reasons"] + c["facts"]:
                    st.markdown(f"- {line}")
    st.caption(f"Case #{run['id']} · {run['created']} · {run['file']} · Read by {run['source']}")


def process(name, data, use_saved):
    """Run the whole process, updating the tracker as each step finishes. Returns the case number."""
    board, message = st.empty(), st.empty()
    states = {}

    def step(which, state, text):
        states[which] = state
        board.markdown(track(states), unsafe_allow_html=True)
        message.markdown(text)

    def stop(which, text):
        step(which, "Stop", "")
        st.error(text)

    step("Upload", "run", "Opening the PDF...")
    try:
        pages, scan = reader.open_pdf(data)
    except ValueError as e:
        return stop("Upload", f"{e} Please upload a new file.")
    states["Upload"] = "Pass"
    step("Read", "run", f"{pages} page(s), {'scanned image' if scan else 'readable text'}. Reading the details...")
    if use_saved:
        inv, source = reader.saved_reading(data), "saved reading (backup, not live AI)"
        if inv is None:
            return stop("Read", "The backup only works with the sample invoices.")
    else:
        if not api_key():
            return stop("Read", "No Gemini key found in .streamlit/secrets.toml.")
        try:
            inv, source = reader.read_invoice(data, api_key()), f"Gemini ({reader.MODEL})"
        except Exception as e:
            return stop("Read", "Gemini could not read this invoice, so no decision was made. Try again in a "
                                f"minute. Details: {type(e).__name__}: {str(e)[:300]}")
    states["Read"] = "Pass"
    checks, final = [], None
    todo = STEPS[2:]
    for r in engine.run_checks(inv, store.history()):
        step(todo[0], "run", f"Checking: {todo[0]}...")
        time.sleep(PAUSE)
        if "check" in r:
            checks.append(r)
            step(r["check"], r["status"], (r["reasons"] or r["facts"])[0])
            time.sleep(PAUSE)
        else:
            final = r
        todo = todo[1:]
    step("Decide", TONE[final["decision"]], f"**{final['decision']}**")
    time.sleep(PAUSE)
    return store.save(name, source, inv, checks, final, reader.picture(data))


def forget():
    st.session_state.pop("last", None)


runs = store.all_runs()
waiting = [r for r in runs if r["status"] == "Waiting for review"]

with st.sidebar:
    st.markdown('<div class="brand">Invoice Desk</div>', unsafe_allow_html=True)
    st.caption("AI reads the invoice. Fixed rules make the decision. A person settles anything unclear.")
    page = st.radio("Go to", PAGES, label_visibility="collapsed")
    st.divider()
    st.metric("Waiting for review", len(waiting))
    st.caption(f"PO limit: {engine.TOLERANCE:.1%} above or below")

st.markdown(f"# {page}")

if page == PAGES[0]:
    how = st.segmented_control("Invoice source", ["Use a sample", "Upload a PDF"], default="Use a sample",
                               label_visibility="collapsed", on_change=forget)
    name = data = None
    pick_col, button_col = st.columns([5, 1], vertical_alignment="bottom")
    with pick_col:
        if how == "Upload a PDF":
            up = st.file_uploader("Invoice PDF", type="pdf", on_change=forget)
            if up:
                name, data = up.name, up.getvalue()
        else:
            pick = st.selectbox("Sample invoice", sorted(SAMPLES.glob("*.pdf")),
                                format_func=lambda p: p.stem, on_change=forget)
            if pick:
                name, data = pick.name, pick.read_bytes()
    go = button_col.button("Run", type="primary", disabled=data is None, width="stretch")
    use_saved = st.toggle("Use saved reading (backup if Gemini is unavailable, samples only)")
    if go:
        forget()
        case = process(name, data, use_saved)
        if case:
            st.session_state.last = case
            st.rerun()
    else:
        last = next((r for r in runs if r["id"] == st.session_state.get("last")), None)
        if last:
            show_run(last)
        elif data:
            st.markdown(track({}), unsafe_allow_html=True)
            shown = reader.picture(data)
            if shown:
                st.image(shown, width=520, caption="Preview. Click Run to process this invoice.")

elif page == PAGES[1]:
    if not waiting:
        st.success("Nothing is waiting for review.")
    else:
        r = st.selectbox("Case", waiting, format_func=lambda r: (
            f"#{r['id']} · {r['invoice'].get('vendor_name') or 'Unknown vendor'} · "
            f"{engine.rupees(r['invoice'].get('total') or 0)}"))
        with st.form(f"review{r['id']}", clear_on_submit=False):
            a, b = st.columns([1, 2])
            who = a.text_input("Your name")
            note = b.text_input("What did you find out?")
            c, d, _ = st.columns([1, 1, 5])
            ok = c.form_submit_button("Approve", type="primary", width="stretch")
            no = d.form_submit_button("Reject", width="stretch")
        if ok or no:
            if who.strip() and note.strip():
                store.review(r["id"], ok, who.strip(), note.strip())
                st.rerun()
            st.error("Add your name and what you found out, so the decision can be traced.")
        show_run(r)

else:
    count = lambda s: sum(r["status"] == s for r in runs)
    held = sum(r["invoice"].get("total") or 0 for r in runs if r["status"] != "Approved")
    for col, (label, value) in zip(st.columns([1, 1, 1, 1, 2]), [
            ("Invoices", len(runs)), ("Approved", count("Approved")), ("Waiting", len(waiting)),
            ("Rejected", count("Rejected")), ("Value not approved", engine.rupees(held))]):
        col.metric(label, value, border=True)
    if not runs:
        st.info("No invoices yet. Process one to see it here.")
    else:
        st.markdown("##### Invoices stopped by each check")
        stops = {s: sum(c["status"] != "Pass" for r in runs for c in r["checks"] if c["check"] == s)
                 for s in STEPS[2:6]}
        st.bar_chart({"Check": list(stops), "Invoices": list(stops.values())}, x="Check", y="Invoices",
                     horizontal=True, height=210, color="#1d4e89", x_label="", y_label="", sort=False)
        st.markdown("##### All invoices")
        st.dataframe([{"Case": r["id"], "Vendor": r["invoice"].get("vendor_name"),
                       "Invoice": r["invoice"].get("invoice_number"), "PO": r["po_number"],
                       "Total": engine.rupees(r["invoice"].get("total") or 0), "Process decision": r["decision"],
                       "Status now": r["status"], "Reviewer": r["reviewer"] or "", "Note": r["note"] or "",
                       "Time": datetime.fromisoformat(r["created"]).strftime("%d %b, %H:%M")} for r in runs], hide_index=True, width="stretch")
        pick = st.selectbox("Open a case", runs, format_func=lambda r: f"#{r['id']} · {r['file']} · {r['status']}")
        if pick["reviewer"]:
            st.info(f"**{pick['status']}** by {pick['reviewer']} at {pick['reviewed']}: {pick['note']}",
                    icon=":material/person:")
        show_run(pick)
        with st.expander("Reset demo data"):
            st.write("Deletes every run in this app, so the samples can be run again from the start.")
            if st.button("Delete all runs"):
                store.reset()
                forget()
                st.rerun()
