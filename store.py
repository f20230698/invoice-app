"""Keeps every run in a small database file, so there is an audit trail."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import before_tax, billed_so_far, load_csv

DB = Path(__file__).parent / "runs.db"
IST = timezone(timedelta(hours=5, minutes=30))


def now():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def connect():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, file TEXT, source TEXT,
        invoice TEXT, checks TEXT, decision TEXT, reasons TEXT, questions TEXT,
        vendor_id TEXT, po_number TEXT, status TEXT, reviewer TEXT, note TEXT, reviewed TEXT, picture BLOB, billed_before REAL)""")
    have = [c["name"] for c in con.execute("PRAGMA table_info(runs)")]
    for column, kind in (("picture", "BLOB"), ("billed_before", "REAL")):   # upgrade an older database
        if column not in have:
            con.execute(f"ALTER TABLE runs ADD COLUMN {column} {kind}")
    return con


def save(file, source, invoice, checks, final, picture=None):
    billed = billed_so_far(final["po_number"], history()) if final["po_number"] else 0
    with closing(connect()) as con, con:
        cur = con.execute(
            "INSERT INTO runs (created,file,source,invoice,checks,decision,reasons,questions,vendor_id,po_number,status,picture,billed_before)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now(), file, source, json.dumps(invoice), json.dumps(checks), final["decision"],
             json.dumps(final["reasons"]), json.dumps(final["questions"]), final["vendor_id"],
             final["po_number"],
             {"Approve": "Approved", "Reject": "Rejected"}.get(final["decision"], "Waiting for review"), picture, billed))
        return cur.lastrowid


def all_runs():
    with closing(connect()) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM runs ORDER BY id DESC")]
    for r in rows:
        for k in ("invoice", "checks", "reasons", "questions"):
            r[k] = json.loads(r[k])
    return rows


def review(run_id, approved, reviewer, note):
    with closing(connect()) as con, con:
        con.execute("UPDATE runs SET status=?, reviewer=?, note=?, reviewed=? "
                    "WHERE id=? AND status='Waiting for review'",
                    ("Approved" if approved else "Rejected", reviewer, note, now(), run_id))


def history():
    """Past invoices plus this app's own runs. Only approved invoices use up a PO."""
    past = load_csv("past_invoices.csv")
    for r in all_runs():
        inv = r["invoice"]
        if r["status"] == "Rejected" or not r["vendor_id"] or inv.get("total") is None:
            continue
        past.append({"invoice_number": inv.get("invoice_number") or "", "vendor_id": r["vendor_id"],
                     "po_number": r["po_number"], "invoice_date": inv.get("invoice_date") or "",
                     "amount_before_tax": before_tax(inv) or 0, "total": inv["total"],
                     "counts": r["status"] == "Approved"})
    return past


def reset():
    with closing(connect()) as con, con:
        con.execute("DELETE FROM runs")
        con.execute("DELETE FROM sqlite_sequence")
