import time
from pathlib import Path

import streamlit as st

import engine
import reader
import store

st.set_page_config(page_title="Invoice Desk", page_icon="🧾", layout="wide")
SAMPLES = Path(__file__).parent / "sample_invoices"
PAUSE = 0.5   # short pause so people can follow each check on screen
ICON = {"Pass": "✅", "Review": "⚠️", "Reject": "⛔"}
BOX = {"Approve": st.success, "Needs review": st.warning, "Reject": st.error}


def api_key():
    try:
        return st.secrets["GEMINI_API_KEY"]
    except Exception:
        return None


def show_check(r):
    with st.expander(f"{ICON[r['status']]} **{r['check']}**: {r['status']}", expanded=r["status"] != "Pass"):
        for line in r["reasons"]:
            st.markdown(f"- **{line}**")
        for line in r["facts"]:
            st.markdown(f"- {line}")


def show_invoice(inv):
    amount = lambda k: engine.rupees(inv[k]) if inv.get(k) is not None else "Not printed"
    text = lambda k: inv.get(k) or "Not printed"
    st.table({"Field": ["Vendor", "Invoice number", "Date", "PO number", "Before tax", "Tax", "Total", "Bank account"],
              "On the invoice": [text("vendor_name"), text("invoice_number"), text("invoice_date"), text("po_number"),
                                 amount("subtotal"), amount("tax"), amount("total"), text("bank_account")]})


def show_run(run):
    BOX[run["decision"]](f"### {run['decision']}\n" + (
        "\n".join(f"- {x}" for x in run["reasons"]) or "Every check passed."))
    for q in run["questions"]:
        st.info(f"**Question for the reviewer:** {q}")
    left, right = st.columns(2)
    with left:
        st.markdown("**What the invoice says**")
        show_invoice(run["invoice"])
    with right:
        st.markdown("**What each check found**")
        for r in run["checks"]:
            show_check(r)
    st.caption(f"Case #{run['id']} · {run['created']} · {run['file']} · Read by: {run['source']}")


def process(name, data, use_saved):
    with st.status("Processing invoice...", expanded=True) as box:
        def stop(message):
            box.update(label="Stopped", state="error")
            st.error(message)

        try:
            pages, scan = reader.open_pdf(data)
        except ValueError as e:
            return stop(f"{e} Please upload a new file.")
        st.write(f"✅ **Upload**: {pages} page(s), {'scanned image' if scan else 'readable text'}")

        if use_saved:
            inv, source = reader.saved_reading(data), "Saved reading (backup, not live AI)"
            if inv is None:
                return stop("The backup only works with the sample invoices.")
        else:
            if not api_key():
                return stop("No Gemini key found in .streamlit/secrets.toml.")
            st.write("⏳ **Read**: Gemini is reading the invoice...")
            try:
                inv, source = reader.read_invoice(data, api_key()), f"Gemini ({reader.MODEL})"
            except Exception as e:
                return stop(f"Gemini could not read this invoice, so no decision was made. "
                            f"Details: {type(e).__name__}: {str(e)[:300]}")
        found = sum(inv.get(k) not in (None, "", []) for k in inv)
        st.write(f"✅ **Read**: found {found} of {len(inv)} fields. Source: {source}")

        checks = []
        for r in engine.run_checks(inv, store.history()):
            time.sleep(PAUSE)
            if "check" in r:
                checks.append(r)
                st.write(f"{ICON[r['status']]} **{r['check']}**: {(r['reasons'] or r['facts'])[0]}")
            else:
                final = r
        run_id = store.save(name, source, inv, checks, final)
        st.write(f"**Decide**: {final['decision']}")
        box.update(label=f"Case #{run_id}: {final['decision']}", state="complete", expanded=True)
    st.session_state.last = run_id


st.title("Invoice Desk")
st.caption("AI reads the invoice. Fixed rules make the decision. A person settles anything unclear.")
runs = store.all_runs()
waiting = [r for r in runs if r["status"] == "Waiting for review"]
page = st.sidebar.radio("Go to", ["Process an invoice", "Review queue", "Dashboard"])
st.sidebar.metric("Waiting for review", len(waiting))

if page == "Process an invoice":
    how = st.radio("Invoice", ["Use a sample", "Upload a PDF"], horizontal=True, label_visibility="collapsed")
    name = data = None
    if how == "Use a sample":
        pick = st.selectbox("Sample invoice", sorted(SAMPLES.glob("*.pdf")), format_func=lambda p: p.stem)
        if pick:
            name, data = pick.name, pick.read_bytes()
    else:
        up = st.file_uploader("Invoice PDF", type="pdf")
        if up:
            name, data = up.name, up.getvalue()
    use_saved = st.toggle("Use saved reading (backup if Gemini is unavailable, samples only)")
    if st.button("Run", type="primary", disabled=data is None):
        st.session_state.pop("last", None)
        process(name, data, use_saved)
        runs = store.all_runs()
    last = next((r for r in runs if r["id"] == st.session_state.get("last")), None)
    if last:
        show_run(last)

elif page == "Review queue":
    if not waiting:
        st.success("Nothing is waiting for review.")
    for r in waiting:
        inv = r["invoice"]
        title = f"Case #{r['id']} · {inv.get('vendor_name') or 'Unknown vendor'} · {engine.rupees(inv.get('total') or 0)}"
        with st.container(border=True):
            st.subheader(title)
            show_run(r)
            with st.form(f"review{r['id']}"):
                who = st.text_input("Your name")
                note = st.text_input("What did you find out?")
                a, b, _ = st.columns([1, 1, 4])
                ok, no = a.form_submit_button("Approve", type="primary"), b.form_submit_button("Reject")
            if ok or no:
                if who.strip() and note.strip():
                    store.review(r["id"], ok, who.strip(), note.strip())
                    st.rerun()
                st.error("Add your name and what you found out, so the decision can be traced.")

else:
    count = lambda s: sum(r["status"] == s for r in runs)
    held = sum(r["invoice"].get("total") or 0 for r in runs if r["status"] != "Approved")
    for col, (label, value) in zip(st.columns(5), [
            ("Invoices", len(runs)), ("Approved", count("Approved")), ("Waiting", len(waiting)),
            ("Rejected", count("Rejected")), ("Value not approved", engine.rupees(held))]):
        col.metric(label, value)
    if not runs:
        st.info("No invoices yet. Process one to see it here.")
    else:
        st.dataframe([{"Case": r["id"], "Time": r["created"], "Vendor": r["invoice"].get("vendor_name"),
                       "Invoice": r["invoice"].get("invoice_number"), "PO": r["po_number"],
                       "Total": engine.rupees(r["invoice"].get("total") or 0), "Process decision": r["decision"],
                       "Status": r["status"], "Reviewer": r["reviewer"], "Note": r["note"]} for r in runs],
                     hide_index=True, width="stretch")
        pick = st.selectbox("Open a case", runs, format_func=lambda r: f"#{r['id']} · {r['file']} · {r['status']}")
        show_run(pick)
        if pick["reviewer"]:
            st.write(f"**{pick['status']}** by {pick['reviewer']} at {pick['reviewed']}: {pick['note']}")
        with st.expander("Reset demo data"):
            st.write("Deletes every run in this app, so the samples can be run again from the start.")
            if st.button("Delete all runs"):
                store.reset()
                st.session_state.pop("last", None)
                st.rerun()
