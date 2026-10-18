"""
QuickBooks demo data for the DEMO copy only (fictional customers, fictional numbers).

Two parts, so the founder demo can show both the result and the import itself:
  * add_quickbooks(): gives most finished jobs a "QuickBooks cost" (a few with the full split, one with card fees, one that lost
    money), and puts planned purchase orders (status Placed) on some in-progress jobs. The newest finished jobs are held back.
  * sample_* functions: build report files in QuickBooks' own layouts for the jobs that were held back or have no paperwork yet.
    Setup > Import from QuickBooks offers them as downloads on the demo, so you can upload one live and show the preview.
Never run on real data: the demo_reset / demo_add_quickbooks commands and the download links all refuse unless CRM_DEMO=1.
"""
import csv
import io
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from .models import Job, MaterialOrder, MaterialOrderLine, Supplier

MARGINS = (38, 31, 27, 44, 22, 35, 29, -6, 40, 33)       # percent of the price left over; one job loses money
HELD_BACK = 6
SUPPLIER = "Summit Roofing Supply"


def _label_date(job):
    return job.sold_at or timezone.localtime(job.created_at).date()


def _customer(job):
    """'Hayes, Pat:Re-roof 2026.07.16', the way QuickBooks names a job under a customer."""
    parts = job.primary_contact.name.split()
    name = f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else job.primary_contact.name
    return f"{name}:{job.get_job_type_display()} {_label_date(job):%Y.%m.%d}"


def _finished():
    return list(Job.objects.filter(stage__key="paid", contract_total_cents__gt=0).select_related("primary_contact", "stage").order_by("completed_at", "pk"))     # newest finished last, so the ones held back are the newest


def _held_back():
    done = _finished()
    return done[-HELD_BACK:] if len(done) > HELD_BACK else []


def _fmt(cents):
    return f"{cents / 100:.2f}"


def add_quickbooks(today=None):
    """Returns (jobs given a QuickBooks cost, purchase orders added). Safe to run again."""
    today = today or timezone.localdate()
    done = _finished()
    seeded = done[:-HELD_BACK] if len(done) > HELD_BACK else []
    costed = split = 0
    for i, job in enumerate(seeded):
        if job.qbo_cost_cents is not None:
            continue
        price = job.contract_total_cents
        cost = price * (100 - MARGINS[i % len(MARGINS)]) // 100
        detail = None
        if i % 4 == 1:                                    # a few jobs also carry the Detail report's split, with card fees
            fees = price * 3 // 100
            rest = cost - fees
            materials, subs, labor = rest * 45 // 100, rest * 38 // 100, rest * 12 // 100
            detail = {"materials": materials, "subs": subs, "labor": labor, "fees": fees, "other": rest - materials - subs - labor,
                      "revenue": price, "fee_revenue": fees}
            cost = fees + materials + subs + labor + detail["other"]
        Job.objects.filter(pk=job.pk).update(qbo_cost_cents=cost, qbo_cost_as_of=today, qbo_detail=detail)
        costed += 1
        split += bool(detail)
    orders = 0
    supplier = Supplier.objects.get_or_create(name=SUPPLIER)[0]
    for job in Job.objects.filter(stage__key="in_progress", contract_total_cents__gt=0).exclude(material_orders__source_ref__startswith="DEMO-PO").order_by("pk")[:6]:
        price = job.contract_total_cents
        order = MaterialOrder.objects.create(job=job, supplier=supplier, status=MaterialOrder.Status.PLACED, source_ref=f"DEMO-PO-{job.pk}",
                                             placed_at=timezone.now() - timedelta(days=3))
        for text, qty, unit_cost in (("Architectural shingles (bundles)", 72, price * 9 // 100 // 72), ("Synthetic underlayment (rolls)", 8, price * 2 // 100 // 8),
                                     ("Ridge cap (bundles)", 12, price // 100 // 12), ("Pipe boots", 4, 0), ("Drip edge", 20, 0)):
            MaterialOrderLine.objects.create(order=order, description=text, quantity=Decimal(qty), unit_cost_cents=unit_cost)    # unpriced lines: the accountant prices them when the vendor invoice arrives
        orders += 1
    return costed, orders


def _csv(rows):
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows(rows)
    return out.getvalue()


def _unbilled():
    return list(Job.objects.filter(contract_total_cents__gt=0, invoices__isnull=True).exclude(stage__key__in=("paid", "in_progress"))
                .select_related("primary_contact").order_by("pk")[:8])


def _invoice_number(i, job):
    return job.job_number if i % 2 == 0 and job.job_number else f"46{100 + i}"          # even: the Housecall Pro number; odd: a number QuickBooks assigned


def sample_invoices():
    """Sales by Product/Service Detail for jobs that have no invoice yet."""
    rows = [["Sample Roofing Co.", "", "", "", "", "", "", "", ""], ["Sales by Product/Service Detail", "", "", "", "", "", "", "", ""], [], 
            ["", "Transaction date", "Transaction type", "Num", "Customer full name", "Description", "Qty", "Sales price", "Amount"], ["Revenue"] + [""] * 8]
    total = 0
    for i, job in enumerate(_unbilled()):
        price = job.contract_total_cents
        when = (_label_date(job) + timedelta(days=21)).strftime("%m/%d/%Y")
        num, cust = _invoice_number(i, job), _customer(job)
        work = price * 85 // 100
        rows.append(["", when, "Invoice", num, cust, "Roofing work as contracted", "1.00", _fmt(work), _fmt(work)])
        rows.append(["", when, "Invoice", num, cust, "Materials and supplies", "1.00", _fmt(price - work), _fmt(price - work)])
        total += price
    rows += [["Total for Revenue", "", "", "", "", "", "", "", f"${_fmt(total)}"], ["TOTAL", "", "", "", "", "", "", "", f"${_fmt(total)}"]]
    return _csv(rows)


def sample_open_invoices():
    """Open Invoices for those same jobs: the first stays unpaid, the second is partly paid, any others are not listed (paid in full)."""
    rows = [["Open Invoices"], ["As of today"], [], ["", "Type", "Date", "Num", "P. O. #", "Terms", "Due Date", "Class", "Aging", "Open Balance"]]
    total = 0
    for i, job in enumerate(_unbilled()):
        if i > 1:
            break                                           # the third invoice is not listed at all: paid in full
        price = job.contract_total_cents
        owed = price if i == 0 else price * 40 // 100
        when = _label_date(job) + timedelta(days=21)
        label = _customer(job)
        cust, jobname = label.split(":", 1)
        rows += [[cust], [jobname], ["", "Invoice", when.strftime("%m/%d/%Y"), _invoice_number(i, job), "", "Net 30", (when + timedelta(days=30)).strftime("%m/%d/%Y"), "Residential", "12", _fmt(owed)],
                 [f"Total {jobname}", "", "", "", "", "", "", "", "", _fmt(owed)], [f"Total {cust}", "", "", "", "", "", "", "", "", _fmt(owed)]]
        total += owed
    rows += [["TOTAL", "", "", "", "", "", "", "", "", _fmt(total)]]
    return _csv(rows)


def sample_job_costs():
    """Job Profitability Summary for the finished jobs that were held back (no QuickBooks cost yet)."""
    rows = [["Job Profitability Summary"], [], ["", "Act. Cost", "Act. Revenue", "($) Diff."]]
    cost_total = rev_total = 0
    for i, job in enumerate(_held_back()):
        price = job.contract_total_cents
        cost = price * (100 - MARGINS[(i + 3) % len(MARGINS)]) // 100
        cust, jobname = _customer(job).split(":", 1)
        rows += [[cust, "", "", ""], [jobname, _fmt(cost), _fmt(price), _fmt(price - cost)], [f"Total {cust}", _fmt(cost), _fmt(price), _fmt(price - cost)]]
        cost_total += cost
        rev_total += price
    rows.append(["TOTAL", _fmt(cost_total), _fmt(rev_total), _fmt(rev_total - cost_total)])
    return _csv(rows)


def sample_job_detail():
    """Job Profitability Detail for the first held-back job (upload it on that job's page under Costs)."""
    held = _held_back()
    if not held:
        return _csv([["", "Act. Cost", "Act. Revenue", "($) Diff."]])
    job = held[0]
    price = job.contract_total_cents
    subs, mats, pay, fee = price * 28 // 100, price * 30 // 100, price * 6 // 100, price * 3 // 100
    tax = mats * 9 // 100
    cost = subs + mats + pay + fee
    r = _fmt
    rows = [["", "Act. Cost", "Act. Revenue", "($) Diff."], ["Parts", "", "", ""], ["Labor", "", "", ""],
            ["Roofing Subcontractor (Tear off and replace shingles)", r(subs), "0.00", r(-subs)], ["Total Labor", r(subs), "0.00", r(-subs)],
            ["P.O. ITEMS", "", "", ""], ["Shingles (Shingles)", r(mats - tax), "0.00", r(-(mats - tax))], ["Sales Tax (Sales Tax)", r(tax), "0.00", r(-tax)],
            ["Total P.O. ITEMS", r(mats), "0.00", r(-mats)], ["Total Parts", r(subs + mats), "0.00", r(-(subs + mats))],
            ["Service", "", "", ""], ["Payroll", r(pay), "0.00", r(-pay)], ["Revenue", "", "", ""], ["Re-Roof", "0.00", r(price), r(price)],
            ["Total Revenue", "0.00", r(price), r(price)], ["Total Service", r(pay), r(price), r(price - pay)],
            ["Other Charges", "", "", ""], ["Credit Card Fee (Credit Card Fee)", r(fee), r(fee), "0.00"], ["Total Other Charges", r(fee), r(fee), "0.00"],
            ["TOTAL", r(cost), r(price + fee), r(price + fee - cost)]]
    return _csv(rows)


def sample_purchase_orders():
    """Purchase Order Detail for scheduled jobs: planned materials, most lines unpriced (the accountant prices a PO when the vendor invoice comes)."""
    rows = [["", "Date", "Num", "Name", "Source Name", "Memo", "Deliv Date", "Qty", "Rcv'd", "U/M", "Backordered", "Amount", "Open Balance"], ["Parts"] + [""] * 12, ["P.O. ITEMS"] + [""] * 12]
    jobs = list(Job.objects.filter(stage__key="scheduled", contract_total_cents__gt=0).select_related("primary_contact").order_by("pk")[:4])
    n = 0
    for i, job in enumerate(jobs):
        when = (timezone.localdate() - timedelta(days=2 + i)).strftime("%m/%d/%Y")
        price = job.contract_total_cents
        for text, qty, amount in (("Architectural shingles", 60 + i * 6, price * 10 // 100), ("Underlayment", 8, price * 2 // 100), ("Ridge cap", 10, 0), ("Pipe boots", 4, 0)):
            rows.append(["", when, f"QP-{500 + i}", _customer(job), SUPPLIER, text, when, qty, "0", "", qty, _fmt(amount), _fmt(amount)])
            n += 1
    rows.append(["TOTAL"] + [""] * 12)
    return _csv(rows)


SAMPLES = (
    ("invoices", "Sales by Product/Service Detail", "Invoices report. Pick Invoices and upload this together with the Open Invoices file below.", sample_invoices),
    ("open-invoices", "Open Invoices", "Optional second file on the invoice upload: says what is still owed (one unpaid, one partly paid, the rest paid).", sample_open_invoices),
    ("job-costs", "Job Profitability Summary", "Pick Job costs. Gives the finished jobs that have no cost yet their QuickBooks cost.", sample_job_costs),
    ("job-detail", "Job Profitability Detail (one job)", "Upload on the Job page, under Costs. Splits the cost into materials, subs, payroll and card fees.", sample_job_detail),
    ("purchase-orders", "Purchase Order Detail", "Pick Purchase orders. Comes in as Placed (planned materials), with unpriced lines.", sample_purchase_orders),
)
