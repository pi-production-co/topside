"""
Bring invoices (with their line items) over from a QuickBooks Online / Intuit Enterprise Suite report saved as CSV.

No connection to QuickBooks is needed: the owner exports a line-level invoice report (for example "Sales by Product/Service
Detail" or an invoice list that includes the item lines), uploads it, looks at what would happen, then confirms. Because the
exact columns depend on which report is used, columns are found by NAME (several spellings each), the title lines QuickBooks
puts above the header are skipped, and totals rows are ignored. Pure data layer: parse() and make_plan() touch the database only
to look jobs up; apply() writes.

Matching a QuickBooks invoice to a Topside job, strongest first:
  "number"   a Topside job number (the Housecall Pro number) appears in the invoice number, memo or a job column
  "customer" the customer name matches exactly one customer and that customer has exactly one job, or one job whose
             total equals the invoice total
Matches by customer are only imported when the owner ticks the box; anything unmatched is listed, never guessed.
"""
import csv
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Contact, Estimate, EstimateLine, Invoice, InvoiceLine, Job, MaterialOrder, MaterialOrderLine, Payment, Supplier

MAX_ROWS = 200_000

ALIASES = {
    "number": ["num", "invoice #", "invoice no", "invoice no.", "invoice number", "doc number", "transaction #", "transaction number", "no.", "number", "ref no."],
    "date": ["date", "invoice date", "transaction date", "txn date"],
    "due": ["due date", "due"],
    "customer": ["customer", "customer name", "customer full name", "name", "customer/vendor"],
    "job": ["job #", "job number", "job", "project", "class", "location"],
    "description": ["memo/description", "description", "memo", "product/service description", "line description", "item description"],
    "item": ["product/service", "item", "product", "service", "sku"],
    "qty": ["qty", "quantity"],
    "rate": ["rate", "sales price", "unit price", "price", "sales price/rate"],
    "amount": ["amount", "line amount", "total", "line total"],
    "open": ["open balance", "balance due"],            # a bare "Balance" column is a running subtotal in the Sales by Product/Service Detail report, not an unpaid amount
    "type": ["transaction type", "type"],
    "vendor": ["vendor", "vendor name", "payee", "supplier"],
}
# In a purchase-order / bill report the "Name" column is the vendor, and the customer is the billable customer.
PURCHASE_SWAPS = {"customer": ["customer", "customer name", "billable customer"], "vendor": ["vendor", "vendor name", "payee", "supplier", "name"]}
NEEDED = ("number", "amount")


class QboFileError(Exception):
    """A file that isn't the report we expected; the message is shown to the person."""


def _norm(name):
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _money(value):
    """'$1,234.50', '(12.00)', '-5' -> cents; '' -> None; junk -> None."""
    text = (value or "").replace("$", "").replace(",", "").strip()
    if not text:
        return None
    neg = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        n = Decimal(text)
    except InvalidOperation:
        return None
    if not n.is_finite():
        return None
    n = -n if neg else n
    return int((n * 100).quantize(Decimal(1)))


def _date(value):
    text = (value or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _qty(value):
    try:
        n = Decimal((value or "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return n if n.is_finite() and n != 0 else None


def _section_name(label):
    """'Fasteners (Fasteners)' -> 'Fasteners'; 'Roofing Subcontractor (Tear off ...' -> 'Roofing Subcontractor'."""
    label = re.sub(r"\.\.\.$", "", label).strip()
    m = re.match(r"^(.*?)\s*\((.*)$", label)
    if m and m.group(1):
        inner = m.group(2).rstrip(") ").lower()
        if inner == m.group(1).lower() or len(label) > 40:
            return m.group(1).strip()
    return label


_BOILERPLATE = re.compile(r"^[A-Za-z\.\s/&]{0,45}\b(?:will complete|completed|will do) the following:?\s*", re.I)


def _tidy(text):
    """One line; the 'Company will complete the following:' lead-in every scope of work starts with is dropped."""
    text = " ".join((text or "").split())
    stripped = _BOILERPLATE.sub("", text, count=1).strip()
    return stripped or text


def find_columns(header, mode="invoices"):
    """{field: index} for the columns we recognise; the first matching spelling wins, in the order of ALIASES."""
    names = [_norm(h) for h in header]
    found = {}
    table = {**ALIASES, **PURCHASE_SWAPS} if mode == "purchases" else ALIASES
    for field, spellings in table.items():
        for s in spellings:
            if s in names:
                found[field] = names.index(s)
                break
    if mode == "purchases" and "source name" in names and "name" in names:
        # Purchase Order Detail: "Name" is the customer (and job) the order is billed to, "Source Name" is the vendor.
        found["vendor"], found["customer"] = names.index("source name"), names.index("name")
    return found


def read_rows(stream, mode="invoices"):
    """Returns (columns, rows). Skips the report title lines above the header and anything after a blank gap."""
    reader = csv.reader(stream)
    header, cols, rows = None, {}, []
    for i, row in enumerate(reader):
        if i > MAX_ROWS:
            raise QboFileError("That file has more than 200,000 lines. Export a shorter date range.")
        if header is None:
            found = find_columns(row, mode)
            if all(f in found for f in NEEDED) and len(found) >= 3:
                header, cols = row, found
            elif i > 40:
                break
            continue
        if any(c.strip() for c in row):
            rows.append(row)
    if header is None:
        raise QboFileError("I couldn't find the column headings. The report needs at least an invoice number and an amount for each line "
                           "(and ideally the customer, date, description, quantity and rate). Try 'Sales by Product/Service Detail' or an "
                           "invoice report that shows each line, saved as CSV.")
    return cols, rows


def parse(stream, mode="invoices"):
    """Turn the report into invoices: [{number, date, due, customer, job_text, open_cents, lines:[{text, qty, unit_cents, total_cents}]}]."""
    cols, rows = read_rows(stream, mode)
    get = lambda row, f: (row[cols[f]].strip() if f in cols and cols[f] < len(row) else "")
    invoices, order, last = {}, [], None
    skipped = Counter()
    section = ""
    labelled_cols = set(cols.values())
    for row in rows:
        label = row[0].strip() if row and 0 not in labelled_cols else ""
        if label:                                   # QuickBooks puts section names and "Total for ..." in the unnamed first column
            if label.lower().startswith("total"):
                skipped["section totals"] += 1
            else:
                section = _section_name(label)
            continue
        kind = _norm(get(row, "type"))
        wanted = ("purchase order", "bill", "expense") if mode == "purchases" else ("invoice",)
        if kind and not any(w in kind for w in wanted):
            skipped["not " + ("a purchase order or bill" if mode == "purchases" else "an invoice")] += 1
            continue
        first = get(row, "number")
        text = get(row, "description") or get(row, "item")
        if first.lower().startswith("total") or text.lower().startswith("total"):
            skipped["totals rows"] += 1
            continue
        number = first or last         # QuickBooks leaves repeated cells blank under the first line of an invoice
        if not number:
            skipped["no invoice number"] += 1
            continue
        amount, rate, qty = _money(get(row, "amount")), _money(get(row, "rate")), _qty(get(row, "qty"))
        if amount is None and rate is not None:
            amount = int((Decimal(rate) * (qty or 1)).quantize(Decimal(1)))
        if amount is None:
            skipped["lines without an amount"] += 1
            continue
        if amount == 0 and not text and qty is None:
            skipped["empty $0 lines"] += 1
            continue
        last = number
        inv = invoices.get(number)
        if inv is None:
            inv = invoices[number] = {"number": number[:40], "date": "", "due": "", "customer": "", "vendor": "", "job_text": "", "open": None, "lines": []}
            order.append(number)
        for field, key in (("date", "date"), ("due", "due"), ("customer", "customer"), ("vendor", "vendor")):
            value = get(row, field)
            if field == "customer" and value and inv[key] and ":" in value and ":" not in inv[key]:
                inv[key] = value                    # the same order can list the customer alone on one line and customer:job on another
            elif value and not inv[key]:
                inv[key] = value if field in ("customer", "vendor") else (_date(value).isoformat() if _date(value) else "")
        inv["job_text"] = (inv["job_text"] + " " + get(row, "job") + " " + text).strip()
        opened = _money(get(row, "open"))
        if opened is not None:
            inv["open"] = opened
        qty = qty or Decimal(1)
        unit = int((Decimal(amount) / qty).quantize(Decimal(1)))
        item = get(row, "item")
        text_only = get(row, "description")
        item = item or section                        # no Product/Service column: use the report's section name
        text_only = _tidy(text_only)
        desc = f"{item} - {text_only}" if item and text_only and item != text_only else (item or text_only or "Imported line")
        inv["lines"].append({"text": desc[:300], "qty": str(qty), "unit": unit, "total": amount})
    result = [invoices[n] for n in order if invoices[n]["lines"]]
    for inv in result:
        inv["total"] = sum(ln["total"] for ln in inv["lines"])
        inv["total_dollars"] = f"{inv['total'] / 100:,.2f}"
    if mode == "invoices":
        empty = [i for i in result if i["total"] == 0]
        if empty:
            skipped["$0 invoices"] += len(empty)
            result = [i for i in result if i["total"] != 0]
    return result, dict(skipped)


def parse_open(stream):
    """
    The QuickBooks "Open Invoices" report: what is still owed. Returns ({invoice number: {"open": cents, "due": iso}}, info).
    Only Invoice rows count as owed. Payments, credit memos, deposits and journal entries that are not applied to an invoice
    show up there too (usually as negative amounts); they are counted in info but never imported.
    """
    header, cols = None, {}
    owed, info = {}, Counter()
    for i, row in enumerate(csv.reader(stream)):
        if i > MAX_ROWS:
            raise QboFileError("That file has more than 200,000 lines.")
        if header is None:
            names = [_norm(c) for c in row]
            if "num" in names and "open balance" in names and "type" in names:
                header = row
                cols = {n: names.index(n) for n in ("num", "open balance", "type", "due date", "date") if n in names}
            elif i > 40:
                break
            continue
        if not any(c.strip() for c in row):
            continue
        get = lambda n: row[cols[n]].strip() if n in cols and cols[n] < len(row) else ""
        kind = _norm(get("type"))
        if not kind:
            continue                                   # customer / job heading and total rows
        amount = _money(get("open balance"))
        if amount is None:
            continue
        if kind != "invoice":
            info["unapplied_n"] += 1
            info["unapplied_cents"] += amount
            continue
        number = get("num")
        if not number:
            continue
        due = _date(get("due date"))
        entry = owed.setdefault(number[:40], {"open": 0, "due": ""})
        entry["open"] += amount
        if due and not entry["due"]:
            entry["due"] = due.isoformat()
    if header is None:
        raise QboFileError("That doesn't look like the Open Invoices report. It needs columns named Type, Num and Open Balance "
                           "(QuickBooks: Reports > Open Invoices, export to CSV).")
    info["invoices_n"] = len(owed)
    info["owed_cents"] = sum(v["open"] for v in owed.values())
    return owed, dict(info)


def parse_jobcost(stream):
    """
    The QuickBooks "Job Profitability Summary" report: actual cost and revenue per customer / job.
    Customers (and sub-customers) are heading rows with no numbers, closed by a "Total ..." row; a row with numbers is a job.
    Returns (rows shaped like parsed invoices so make_plan can match them, skipped counts). Only the cost is imported.
    """
    header, c_cost, c_rev = None, None, None
    stack, rows, skipped = [], [], Counter()
    for i, row in enumerate(csv.reader(stream)):
        if i > MAX_ROWS:
            raise QboFileError("That file has more than 200,000 lines.")
        if header is None:
            names = [_norm(c) for c in row]
            if "act. cost" in names:
                header, c_cost = row, names.index("act. cost")
                c_rev = names.index("act. revenue") if "act. revenue" in names else None
            elif i > 40:
                break
            continue
        label = row[0].strip() if row else ""
        if not label:
            continue
        cost = _money(row[c_cost]) if c_cost < len(row) else None
        if label.lower().startswith("total"):
            name = label[5:].strip()
            while stack and stack.pop() != name:
                pass
            continue
        if cost is None:                                   # a customer or sub-customer heading
            stack.append(label)
            continue
        revenue = _money(row[c_rev]) if c_rev is not None and c_rev < len(row) else None
        if cost <= 0:
            skipped["jobs with no cost"] += 1
            continue
        rows.append({"number": label[:200], "date": "", "due": "", "customer": ":".join(stack + [label]), "vendor": "", "job_text": "", "open": None,
                     "lines": [], "total": cost, "total_dollars": f"{cost / 100:,.2f}", "match_total": revenue or 0})
    if header is None:
        raise QboFileError("That doesn't look like the Job Profitability Summary. It needs columns named Act. Cost and Act. Revenue "
                           "(QuickBooks: Reports > Job Profitability Summary, export to CSV).")
    return rows, dict(skipped)


def _cents(value):
    try:
        return int((Decimal(str(value or 0)) * 100).quantize(Decimal(1)))
    except InvalidOperation:
        return 0


def _api_lines(doc, total):
    """Lines of a QuickBooks estimate or invoice as the importer wants them; anything the lines do not explain (tax) becomes one more line."""
    lines = []
    for ln in doc.get("Line") or []:
        kind = ln.get("DetailType")
        amount = _cents(ln.get("Amount"))
        if kind == "SalesItemLineItemDetail":
            d = ln.get("SalesItemLineItemDetail") or {}
            item = ((d.get("ItemRef") or {}).get("name") or "").strip()
            desc = _tidy(ln.get("Description") or "")
            text = f"{_section_name(item)} - {desc}" if item and desc else (desc or item or "Item")
            qty, unit = _qty(str(d.get("Qty") or "")), _cents(d.get("UnitPrice"))
            if not qty or not unit or int((qty * unit).quantize(Decimal(1))) != amount:
                qty, unit = Decimal(1), amount
            if amount == 0 and not desc:
                continue
            lines.append({"text": text[:300], "qty": str(qty), "unit": unit})
        elif kind == "DiscountLineDetail" and amount:
            lines.append({"text": "Discount", "qty": "1", "unit": -amount})
    left = total - sum(int((Decimal(ln["qty"]) * ln["unit"]).quantize(Decimal(1))) for ln in lines)
    if left:
        lines.append({"text": "Sales tax and adjustments", "qty": "1", "unit": left})
    return lines


def _api_row(doc, mode, skipped):
    total = _cents(doc.get("TotalAmt"))
    if total <= 0:
        skipped["with no amount"] += 1
        return None
    number = str(doc.get("DocNumber") or doc.get("Id") or "")[:60]
    if not number:
        skipped["with no number"] += 1
        return None
    memo = " ".join(x for x in (doc.get("PrivateNote") or "", (doc.get("CustomerMemo") or {}).get("value") or "") if x)
    row = {"number": number, "date": (doc.get("TxnDate") or "")[:10], "due": (doc.get("DueDate") or "")[:10] if mode == "invoices" else "",
           "customer": (doc.get("CustomerRef") or {}).get("name", ""), "vendor": "", "job_text": memo[:300], "open": None,
           "lines": _api_lines(doc, total), "total": total, "total_dollars": f"{total / 100:,.2f}"}
    if mode == "estimates":
        row.update(match_total=-1, txn_status=(doc.get("TxnStatus") or "").lower())
    else:
        row["open"] = max(min(_cents(doc.get("Balance")), total), 0)
    return row


def rows_from_api(items, mode):
    """Estimates or invoices fetched through the live connection, shaped like the rows read from a report file."""
    skipped, rows = Counter(), []
    for doc in items:
        r = _api_row(doc, mode, skipped)
        if r:
            rows.append(r)
    return rows, dict(skipped)


NO_ANSWER_DAYS = 60            # an unsold estimate older than this is "No answer", not still waiting


def parse_estimates(stream):
    """
    The QuickBooks "Estimates by Job" report: one total per estimate, grouped under a customer and a job heading
    (a heading row has no numbers; "Total ..." closes it). Returns (rows shaped like parsed invoices, skipped counts).
    The report has no line items and no accepted / declined status, so only number, date and total come across.
    """
    header, cols = None, {}
    stack, rows, skipped = [], [], Counter()
    for i, row in enumerate(csv.reader(stream)):
        if i > MAX_ROWS:
            raise QboFileError("That file has more than 200,000 lines.")
        if header is None:
            names = [_norm(c) for c in row]
            if "num" in names and "amount" in names and "type" in names:
                header, cols = row, {n: names.index(n) for n in ("type", "date", "num", "amount")}
            elif i > 40:
                break
            continue
        label = row[0].strip() if row else ""
        if label.lower().startswith("total"):
            name = label[5:].strip()
            while stack and stack.pop() != name:
                pass
            continue
        if label:                                          # a customer or job heading
            stack.append(label)
            continue
        get = lambda k: row[cols[k]].strip() if cols[k] < len(row) else ""
        if _norm(get("type")) != "estimate":
            continue
        total, number = _money(get("amount")), get("num")
        if not total or total <= 0 or not number:
            skipped["estimates with no amount"] += 1
            continue
        when = _date(get("date"))
        rows.append({"number": number[:60], "date": when.isoformat() if when else "", "due": "", "customer": ":".join(stack), "vendor": "", "job_text": "",
                     "open": None, "lines": [], "total": total, "total_dollars": f"{total / 100:,.2f}", "match_total": -1})
    if header is None:
        raise QboFileError("That doesn't look like the Estimates by Job report. It needs columns named Type, Num and Amount "
                           "(QuickBooks: Reports > Jobs, Time & Mileage > Estimates by Job, export to CSV).")
    return rows, dict(skipped)


def decide_estimates(rows, today=None):
    """
    Set row["outcome"] for estimates about to be imported (rows are all for matched jobs). The report has no status, so:
    on a sold job the estimate whose total equals the job's price (the latest, if several) is Accepted and the job's other
    estimates are Declined; on an unsold job, a recent one is still Sent and an older one is No answer; a sold job where no
    estimate equals the price is No answer. Good / Better / Best options are not told apart: each becomes its own version.
    """
    today = today or timezone.localdate()
    for r in rows:                                       # a preview may already have set these; decide afresh
        r.pop("outcome", None)
        r.pop("decided", None)
    jobs = {j.pk: j for j in Job.objects.filter(pk__in={r["job"] for r in rows})}
    by_job = {}
    for r in rows:
        by_job.setdefault(r["job"], []).append(r)
    for job_id, group in by_job.items():
        job = jobs[job_id]
        sold = bool(job.contract_total_cents or job.sold_at)
        group.sort(key=lambda r: (r["date"], r["number"]))
        rest = []
        for r in group:                                    # QuickBooks' own status, when the estimate came through the connection
            st = r.get("txn_status", "")
            if st == "accepted" or (st == "closed" and sold):
                r["outcome"] = "accepted"
            elif st == "rejected":
                r["outcome"] = "declined"
            elif st == "closed":
                r["outcome"] = "no_answer"
            else:
                rest.append(r)
        won = next((r for r in group if r.get("outcome") == "accepted"), None)
        winner = next((r for r in reversed(rest) if sold and not won and job.contract_total_cents and r["total"] == job.contract_total_cents), None)
        for r in rest:
            if winner is not None:
                r["outcome"] = "accepted" if r is winner else "declined"
                r["decided"] = winner["date"]
            elif won is not None:
                r["outcome"] = "declined"
                r["decided"] = won["date"]
            elif sold:
                r["outcome"] = "no_answer"
            else:
                when = date.fromisoformat(r["date"]) if r["date"] else None
                r["outcome"] = "sent" if when and (today - when).days <= NO_ANSWER_DAYS else "no_answer"
    return rows


def count_outcomes(plan):
    return dict(Counter(r["outcome"] for r in plan if r.get("outcome")))


def apply_open(plan, owed):
    """Fill each invoice's unpaid amount from the Open Invoices report: not on the list means paid in full."""
    for r in plan:
        if r.get("mode") == "purchases":
            continue
        entry = owed.get(r["number"])
        r["open"] = max(min(entry["open"], r["total"]), 0) if entry else 0
        if entry and entry["due"] and not r.get("due"):
            r["due"] = entry["due"]
    return plan


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]*")


def _job_index():
    return {j.job_number: j for j in Job.objects.exclude(job_number__isnull=True).exclude(job_number="").select_related("primary_contact")}


def _match_number(inv, index):
    seen = []
    for tok in _TOKEN.findall(f"{inv['number']} {inv['job_text']}"):
        for cand in (tok, tok.rsplit("-", 1)[0] if "-" in tok else None):
            if cand and cand in index and index[cand].pk not in seen:
                seen.append(index[cand].pk)
    return seen


def _norm_name(value):
    """Word order and punctuation do not matter: 'King, David & Patsy' = 'David and Patsy King' (both -> the same sorted words)."""
    words = [w for w in re.findall(r"[a-z0-9]+", (value or "").lower()) if w not in ("and",)]
    return " ".join(sorted(words))


_LABEL_DATE = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})")


def label_date(text):
    """QuickBooks sub-customers are named like 'Re-roof 2026.02.10' (the Housecall Pro job's created date)."""
    m = _LABEL_DATE.search(text or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def name_candidates(customer):
    """'Gladden, Gregg:Daughter's Home (33 Danube):Repair 2026.09.09' -> the names to look up, most specific first."""
    parts = [p.strip() for p in (customer or "").split(":") if p.strip()]
    if len(parts) > 1:
        parts = parts[:-1]                      # the last part is the job label
    return list(reversed(parts))


def make_plan(invoices, mode="invoices"):
    """Decide, for each invoice, which job it belongs to and what would happen. Plain JSON-safe data."""
    index = _job_index()
    by_name = {}
    for c in Contact.objects.only("id", "name"):
        by_name.setdefault(_norm_name(c.name), []).append(c.pk)
    jobs_by_contact = {}
    for j in Job.objects.only("id", "primary_contact_id", "contract_total_cents", "job_number", "sold_at", "created_at"):
        jobs_by_contact.setdefault(j.primary_contact_id, []).append(j)
    model = MaterialOrder if mode == "purchases" else Estimate if mode == "estimates" else Invoice
    already = set(model.objects.exclude(source_ref="").values_list("job_id", "source_ref"))
    if mode == "purchases":                                   # a purchase order Topside made (and may have sent to QuickBooks) is known by its PO number
        already |= set(MaterialOrder.objects.exclude(po_number="").values_list("job_id", "po_number"))
    plan = []
    for inv in invoices:
        row = {**inv, "mode": mode, "job": None, "job_number": "", "how": "", "status": "unmatched", "why": ""}
        hits = [] if mode in ("jobcost", "estimates") else _match_number(inv, index)
        if len(hits) == 1:
            job = next(j for j in index.values() if j.pk == hits[0])
            row.update(job=job.pk, job_number=job.job_number, how="number")
        elif len(hits) > 1:
            row["why"] = "More than one job number appears in it."
        else:
            contacts = []
            for cand in name_candidates(inv["customer"]):
                contacts = by_name.get(_norm_name(cand), [])
                if contacts:
                    break
            if len(contacts) == 1:
                theirs = jobs_by_contact.get(contacts[0], [])
                when = label_date(inv["customer"])
                dated = [j for j in theirs if when and (j.sold_at == when or timezone.localtime(j.created_at).date() == when)]
                same = [j for j in theirs if j.contract_total_cents == inv.get("match_total", inv["total"])]
                if len(dated) == 1:
                    j = dated[0]
                    row.update(job=j.pk, job_number=j.job_number or f"#{j.pk}", how="date")
                else:
                    pick = theirs[0] if len(theirs) == 1 else (same[0] if len(same) == 1 else None)
                    if pick:
                        row.update(job=pick.pk, job_number=pick.job_number or f"#{pick.pk}", how="customer")
                    else:
                        row["why"] = ("The customer has several jobs and none was created on " + when.strftime("%m/%d/%Y") + ", and none has this invoice's total."
                                      if when else "The customer has several jobs and none has this invoice's total.")
            elif len(contacts) > 1:
                row["why"] = "Several customers share that name."
            else:
                row["why"] = "No job number in it and no customer with that name."
        if row["job"]:
            row["status"] = "duplicate" if (row["job"], inv["number"]) in already else "ready"
            if row["status"] == "duplicate":
                row["why"] = "Already imported."
        plan.append(row)
    return plan


def summarize(plan):
    c = Counter()
    for r in plan:
        if r["status"] == "ready":
            c[f"ready_{r['how']}"] += 1
            c["lines"] += len(r["lines"])
            c["cents"] += r["total"]
        else:
            c[r["status"]] += 1
    c["invoices"] = len(plan)
    for r in plan:
        if r["status"] in ("ready", "duplicate") and r.get("open") is not None and r.get("mode") != "purchases":
            c["paid_n" if r["open"] <= 0 else "unpaid_n" if r["open"] >= r["total"] else "partly_n"] += 1
    return dict(c)


def _kind_for(inv):
    texts = " ".join(ln["text"].lower() for ln in inv["lines"])
    return Invoice.Kind.DEPOSIT if "deposit" in texts and len(inv["lines"]) == 1 else Invoice.Kind.FINAL


@transaction.atomic
def apply(plan, include_customer_matches=False, record_payments=True):
    """Create the invoices. Safe to run twice: an invoice number already imported on that job is skipped."""
    if plan and plan[0].get("mode") == "purchases":
        return apply_purchases(plan, include_customer_matches)
    if plan and plan[0].get("mode") == "jobcost":
        return apply_jobcost(plan, include_customer_matches)
    if plan and plan[0].get("mode") == "estimates":
        return apply_estimates(plan, include_customer_matches)
    made = Counter()
    for r in plan:
        if r["status"] not in ("ready", "duplicate") or not r["job"]:
            continue
        if r["status"] == "ready" and r["how"] == "customer" and not include_customer_matches:
            made["skipped_customer"] += 1
            continue
        existing = Invoice.objects.filter(job_id=r["job"], source_ref=r["number"]).first()
        if existing:
            made["duplicates"] += 1
            if record_payments and r["open"] is not None and not existing.payments.exists() and r["total"] - r["open"] > 0:
                Payment.objects.create(invoice=existing, method=Payment.Method.CHECK, amount_cents=r["total"] - r["open"],
                                       received_at=date.fromisoformat(r["date"]) if r["date"] else timezone.localdate(),
                                       reference="Imported from QuickBooks (date and method unknown)")
                made["payments"] += 1
            continue
        due = date.fromisoformat(r["due"]) if r["due"] else None
        when = date.fromisoformat(r["date"]) if r["date"] else None
        inv = Invoice.objects.create(job_id=r["job"], kind=_kind_for(r), status=Invoice.Status.SENT, due_date=due,
                                     sent_at=timezone.make_aware(datetime.combine(when, datetime.min.time())) if when else None,
                                     source_ref=r["number"])
        InvoiceLine.objects.bulk_create([InvoiceLine(invoice=inv, description=ln["text"], quantity=Decimal(ln["qty"]), unit_price_cents=ln["unit"]) for ln in r["lines"]])
        made["invoices"] += 1
        made["lines"] += len(r["lines"])
        if record_payments and r["open"] is not None:
            paid = r["total"] - r["open"]
            if paid > 0:
                Payment.objects.create(invoice=inv, method=Payment.Method.CHECK, amount_cents=paid, received_at=when or timezone.localdate(),
                                       reference="Imported from QuickBooks (date and method unknown)")
                made["payments"] += 1
    return dict(made)


def apply_jobcost(plan, include_customer_matches=False):
    """Set each matched job's QuickBooks cost. Running it again replaces the figure (never adds to it)."""
    made, per_job = Counter(), {}
    for r in plan:
        if r["status"] != "ready" or not r["job"]:
            continue
        if r["how"] == "customer" and not include_customer_matches:
            made["skipped_customer"] += 1
            continue
        per_job[r["job"]] = per_job.get(r["job"], 0) + r["total"]       # two QuickBooks rows for one job add up
    today = timezone.localdate()
    for job_id, cents in per_job.items():
        Job.objects.filter(pk=job_id).update(qbo_cost_cents=cents, qbo_cost_as_of=today)
    made["jobs"], made["cents"] = len(per_job), sum(per_job.values())
    return dict(made)


def apply_purchases(plan, include_customer_matches=False):
    """Purchase orders and bills become material orders marked Placed: planned materials, not yet delivered or invoiced by the vendor."""
    made = Counter()
    for r in plan:
        if r["status"] != "ready" or not r["job"]:
            continue
        if r["how"] == "customer" and not include_customer_matches:
            made["skipped_customer"] += 1
            continue
        if MaterialOrder.objects.filter(Q(source_ref=r["number"]) | Q(po_number=r["number"]), job_id=r["job"]).exists():
            made["duplicates"] += 1
            continue
        name = (r.get("vendor") or "QuickBooks vendor")[:200]
        supplier = Supplier.objects.filter(name__iexact=name).first() or Supplier.objects.create(name=name)
        when = date.fromisoformat(r["date"]) if r["date"] else None
        order = MaterialOrder.objects.create(job_id=r["job"], supplier=supplier, status=MaterialOrder.Status.PLACED, source_ref=r["number"],
                                             placed_at=timezone.make_aware(datetime.combine(when, datetime.min.time())) if when else None)
        MaterialOrderLine.objects.bulk_create([MaterialOrderLine(order=order, description=ln["text"], quantity=Decimal(ln["qty"]), unit_cost_cents=ln["unit"]) for ln in r["lines"]])
        made["orders"] += 1
        made["lines"] += len(r["lines"])
    return dict(made)


def apply_estimates(plan, include_customer_matches=False, today=None):
    """
    Create each estimate with one line for its total. Safe to run twice: an estimate number already imported on that job is skipped.
    Nothing here changes the job itself (its price, sold date or stage).
    """
    made, rows = Counter(), []
    for r in plan:
        if r["status"] == "duplicate":
            made["duplicates"] += 1
            continue
        if r["status"] != "ready" or not r["job"]:
            continue
        if r["how"] == "customer" and not include_customer_matches:
            made["skipped_customer"] += 1
            continue
        rows.append(dict(r))
    decide_estimates(rows, today)
    next_version = {}
    with transaction.atomic():
        for r in sorted(rows, key=lambda r: (r["job"], r["date"], r["number"])):
            if Estimate.objects.filter(job_id=r["job"], source_ref=r["number"]).exists():
                made["duplicates"] += 1
                continue
            if r["job"] not in next_version:
                last = Estimate.objects.filter(job_id=r["job"]).order_by("-version").values_list("version", flat=True).first() or 0
                next_version[r["job"]] = last
            next_version[r["job"]] += 1
            when = timezone.make_aware(datetime.combine(date.fromisoformat(r["date"]), datetime.min.time())) if r["date"] else timezone.now()
            est = Estimate.objects.create(job_id=r["job"], version=next_version[r["job"]], tier=Estimate.Tier.SINGLE, status=r["outcome"], sent_at=when, source_ref=r["number"],
                                          notes=f"Brought in from QuickBooks estimate {r['number']}." + ("" if r.get("lines") else " Only the total came across, not the line items."))
            if r["outcome"] == "accepted":
                Estimate.objects.filter(pk=est.pk).update(accepted_at=when, accepted_total_cents=r["total"])
            elif r["outcome"] == "declined":
                decided = r.get("decided") or r["date"]
                Estimate.objects.filter(pk=est.pk).update(declined_at=timezone.make_aware(datetime.combine(date.fromisoformat(decided), datetime.min.time())) if decided else when)
            if r.get("lines"):
                EstimateLine.objects.bulk_create([EstimateLine(estimate=est, description=ln["text"][:300], quantity=Decimal(ln["qty"]), unit_price_cents=ln["unit"], sort_order=i)
                                                  for i, ln in enumerate(r["lines"])])
            else:
                EstimateLine.objects.create(estimate=est, description=f"QuickBooks estimate {r['number']} (total only)", quantity=1, unit_price_cents=r["total"])
            made["estimates"] += 1
            made[r["outcome"]] += 1
    return dict(made)
