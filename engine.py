"""Decision rules. No AI in this file: the same invoice always gets the same answer."""
import csv
import re
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

DATA = Path(__file__).parent / "data"

TOLERANCE = 0.005        # 0.5% allowed difference between invoice and PO
ROUNDING = 1.0           # rupees allowed for rounding when checking the maths
SIMILAR_DAYS = 7         # same vendor + same amount within this many days looks like a duplicate

PASS, REVIEW, REJECT = "Pass", "Review", "Reject"
RANK = {PASS: 0, REVIEW: 1, REJECT: 2}
DECISION = {PASS: "Approve", REVIEW: "Needs review", REJECT: "Reject"}


def rupees(x):
    """200000 -> ₹2,00,000 (Indian digit grouping)."""
    x = round(float(x), 2)
    whole, paise = divmod(round(abs(x) * 100), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        s = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return ("-" if x < 0 else "") + "₹" + s + (f".{paise:02d}" if paise else "")


def load_csv(name):
    with open(DATA / name, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in ("quantity", "unit_price", "amount_before_tax", "total"):
            if k in r:
                r[k] = float(r[k])
    return rows


def compact(text):
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def clean_number(text):
    """INV-0881 and inv 881 both become INV881."""
    return re.sub(r"(?<!\d)0+(?=\d)", "", compact(text))


def parse_date(text):
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def before_tax(inv):
    if inv.get("subtotal") is not None:
        return inv["subtotal"]
    if inv.get("total") is not None and inv.get("tax") is not None:
        return inv["total"] - inv["tax"]
    return None


def result(check, findings, facts, question=None):
    """findings: list of (level, sentence). The strictest level becomes the check's status."""
    status = max((f[0] for f in findings), key=RANK.get, default=PASS)
    return {
        "check": check,
        "status": status,
        "reasons": [s for level, s in findings if level != PASS],
        "facts": facts + [s for level, s in findings if level == PASS],
        "question": question if status == REVIEW else None,
    }


# 1. Validate ---------------------------------------------------------------
def check_validate(inv, today):
    found, facts = [], []
    names = {"vendor_name": "vendor name", "invoice_number": "invoice number",
             "invoice_date": "invoice date", "total": "total amount"}
    missing = [label for key, label in names.items() if inv.get(key) in (None, "")]
    if missing:
        found.append((REVIEW, "Missing from the invoice: " + ", ".join(missing) + "."))

    d = parse_date(inv.get("invoice_date"))
    if inv.get("invoice_date") and d is None:
        found.append((REVIEW, f"The invoice date '{inv['invoice_date']}' could not be understood."))
    elif d and d > today:
        found.append((REVIEW, f"The invoice is dated in the future ({d})."))

    if (inv.get("currency") or "INR").upper() not in ("INR", "RS", "₹"):
        found.append((REVIEW, f"The invoice is in {inv['currency']}, but POs are in INR."))

    lines = inv.get("line_items") or []
    for ln in lines:
        q, p, a = ln.get("quantity"), ln.get("unit_price"), ln.get("amount")
        if None not in (q, p, a) and abs(q * p - a) > ROUNDING:
            found.append((REVIEW, f"'{ln.get('description')}': {q:g} × {rupees(p)} is "
                                  f"{rupees(q * p)}, not {rupees(a)}."))
    amounts = [ln.get("amount") for ln in lines]
    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    if amounts and None not in amounts and sub is not None and abs(sum(amounts) - sub) > ROUNDING:
        found.append((REVIEW, f"The lines add up to {rupees(sum(amounts))}, but the subtotal says {rupees(sub)}."))
    if None not in (sub, tax, total):
        if abs(sub + tax - total) > ROUNDING:
            found.append((REVIEW, f"Subtotal + tax is {rupees(sub + tax)}, but the total says {rupees(total)}."))
        else:
            facts.append(f"{rupees(sub)} + tax {rupees(tax)} = {rupees(total)}.")
    if before_tax(inv) is None:
        found.append((REVIEW, "The amount before tax cannot be worked out, so it cannot be compared with a PO."))
    if not missing:
        facts.append("All required fields are present.")
    return result("Validate", found, facts,
                  "Can you confirm the missing or incorrect details with the vendor?")


# 2. Vendor -----------------------------------------------------------------
def find_vendor(inv, vendors):
    gstin, name = compact(inv.get("vendor_gstin")), compact(inv.get("vendor_name"))
    by_tax = next((v for v in vendors if gstin and compact(v["gstin"]) == gstin), None)
    by_name = next((v for v in vendors if name and compact(v["name"]) == name), None)
    return by_tax or by_name


def check_vendor(inv, vendors):
    v = find_vendor(inv, vendors)
    if v is None:
        shown = inv.get("vendor_name") or "This vendor"
        return result("Vendor", [(REVIEW, f"{shown} is not on the approved vendor list.")], [],
                      f"Is {shown} a genuine vendor who should be added?"), None
    found, question = [], None
    facts = [f"{v['name']} is on the vendor list ({v['vendor_id']})."]
    if v["status"] != "approved":
        found.append((REVIEW, f"{v['name']} is on the list but is not approved."))
    gstin = compact(inv.get("vendor_gstin"))
    if gstin and gstin != compact(v["gstin"]):
        found.append((REVIEW, f"The tax ID on the invoice does not match our record for {v['name']}."))
    if compact(inv.get("vendor_name")) and SequenceMatcher(
            None, compact(inv["vendor_name"]), compact(v["name"])).ratio() < 0.8:
        found.append((REVIEW, f"The invoice says '{inv['vendor_name']}', but that tax ID belongs to {v['name']}."))
    question = "Can you confirm this vendor's identity?"
    acct, ifsc = compact(inv.get("bank_account")), compact(inv.get("ifsc"))
    if (acct and acct != compact(v["bank_account"])) or (ifsc and ifsc != compact(v["ifsc"])):
        found.append((REVIEW, f"The bank details have changed: the invoice shows account ending "
                              f"{acct[-4:] or 'unknown'}, our record ends {v['bank_account'][-4:]}. Payment is on hold."))
        question = (f"Call {v['name']} on {v['phone']}, the number already on file. "
                    "Did they really change their bank account?")
    elif acct:
        facts.append("The bank account matches our record.")
    else:
        facts.append("No bank account is printed, so payment would use the one on file.")
    return result("Vendor", found, facts, question), v


# 3. Duplicate --------------------------------------------------------------
def check_duplicate(inv, vendor, history):
    if vendor is None:
        return result("Duplicate", [], ["No past invoices to compare, because the vendor is unknown."])
    number, total, d = inv.get("invoice_number"), inv.get("total"), parse_date(inv.get("invoice_date"))
    found = []
    past = [h for h in history if h["vendor_id"] == vendor["vendor_id"]]
    for h in past:
        same_amount = total is not None and abs(h["total"] - total) <= ROUNDING
        hd = parse_date(h["invoice_date"])
        near = d and hd and abs((d - hd).days) <= SIMILAR_DAYS
        exact = number and compact(number) == compact(h["invoice_number"])
        alike = number and clean_number(number) == clean_number(h["invoice_number"])
        if exact and same_amount:
            found.append((REJECT, f"Exact duplicate: {h['invoice_number']} for {rupees(h['total'])} "
                                  f"was already received (dated {h['invoice_date']})."))
        elif exact or alike or (same_amount and near):
            found.append((REVIEW, f"Looks like past invoice {h['invoice_number']} ({rupees(h['total'])}, "
                                  f"dated {h['invoice_date']}). This one is {number or 'unnumbered'} "
                                  f"for {rupees(total or 0)}."))
    facts = [] if found else [f"Compared with {len(past)} past invoice(s) from {vendor['name']}: no match."]
    return result("Duplicate", found, facts, "Is this a new bill, or the same bill sent again?")


# 4. PO match ---------------------------------------------------------------
def billed_so_far(po_number, history):
    return sum(h["amount_before_tax"] for h in history
               if h.get("po_number") == po_number and h.get("counts", True))


def suggest_po(inv, vendor, pos, history):
    """Rank this vendor's POs by wording, unit price and remaining balance."""
    amount = before_tax(inv)
    lines = inv.get("line_items") or []
    text = " ".join(ln.get("description") or "" for ln in lines).lower()
    scored = []
    for po in pos:
        if po["vendor_id"] != vendor["vendor_id"]:
            continue
        left = po["amount_before_tax"] - billed_so_far(po["po_number"], history)
        score = 2 * SequenceMatcher(None, text, po["description"].lower()).ratio()
        if any(ln.get("unit_price") and abs(ln["unit_price"] / po["unit_price"] - 1) <= TOLERANCE for ln in lines):
            score += 1
        if amount is not None and amount <= left * (1 + TOLERANCE):
            score += 1
        scored.append((score, po))
    scored.sort(key=lambda s: -s[0])
    return scored[0][1] if scored and scored[0][0] >= 1.5 else None


def check_po(inv, vendor, pos, history):
    number, amount = inv.get("po_number"), before_tax(inv)
    po = next((p for p in pos if number and compact(p["po_number"]) == compact(number)), None)
    found, facts, question = [], [], None

    if po is None:
        why = f"{number} does not exist in our PO records." if number else "The invoice has no PO number."
        found.append((REVIEW, why))
        po = suggest_po(inv, vendor, pos, history) if vendor else None
        if po is None:
            return result("PO match", found, facts, "Which PO does this invoice belong to?"), None
        found.append((REVIEW, f"Best match: {po['po_number']} ({po['description']}, "
                              f"{rupees(po['amount_before_tax'])}), based on vendor, items and amount."))
        question = f"Does this invoice belong to {po['po_number']}?"
    elif vendor and po["vendor_id"] != vendor["vendor_id"]:
        found.append((REVIEW, f"{po['po_number']} was issued to a different vendor."))
        return result("PO match", found, facts, f"Why is {vendor['name']} billing another vendor's PO?"), po

    # Price check: 0.5% either way, line by line
    priced = [ln for ln in (inv.get("line_items") or []) if ln.get("unit_price") and ln.get("quantity")]
    for ln in priced:
        gap = ln["unit_price"] / po["unit_price"] - 1
        if abs(gap) > TOLERANCE + 1e-9:
            found.append((REVIEW, f"Unit price {rupees(ln['unit_price'])} is {abs(gap):.1%} "
                                  f"{'above' if gap > 0 else 'below'} the PO price of {rupees(po['unit_price'])}."))
            question = question or "Did we agree to this price?"

    # Amount check: everything billed on this PO, not just this invoice
    if amount is not None:
        before = billed_so_far(po["po_number"], history)
        after, limit = before + amount, po["amount_before_tax"]
        gap = after / limit - 1
        story = (f"{rupees(before)} already billed + {rupees(amount)} now = {rupees(after)}"
                 if before else f"Invoice {rupees(amount)}") + f" against a PO of {rupees(limit)}"
        if gap > TOLERANCE + 1e-9:
            found.append((REVIEW, f"{story}: {gap:.1%} over, and the limit is {TOLERANCE:.1%}."))
            question = question or f"Approve {rupees(after - limit)} more than {po['po_number']} allows?"
        elif gap >= -TOLERANCE - 1e-9:
            facts.append(f"{story}: within {TOLERANCE:.1%}.")
        elif priced:
            facts.append(f"{story}: a part-bill at the agreed price. {rupees(limit - after)} stays open.")
        else:
            found.append((REVIEW, f"{story}: {abs(gap):.1%} under, and no quantities are shown to explain why."))
            question = question or "Is this a part-delivery, or is something missing?"
    return result("PO match", found, facts, question), po


# Decide --------------------------------------------------------------------
def decide(results):
    worst = max((r["status"] for r in results), key=RANK.get)
    return {"decision": DECISION[worst],
            "reasons": [x for r in results for x in r["reasons"]],
            "questions": [r["question"] for r in results if r["question"]]}


def run_checks(inv, history, today=None):
    """Yield each check's result as it finishes, then the final decision."""
    vendors, pos = load_csv("vendors.csv"), load_csv("purchase_orders.csv")
    results = [check_validate(inv, today or date.today())]
    yield results[0]
    r, vendor = check_vendor(inv, vendors)
    results.append(r)
    yield r
    r = check_duplicate(inv, vendor, history)
    results.append(r)
    yield r
    r, po = check_po(inv, vendor, pos, history)
    results.append(r)
    yield r
    final = decide(results)
    final["vendor_id"] = vendor["vendor_id"] if vendor else None
    final["po_number"] = po["po_number"] if po else None
    yield final
