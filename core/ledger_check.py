"""
Ledger check (accounting C5): proves the ledger agrees with the bills, invoices, payments and credits it came from.

For every record dated on or after the ledger start, work out what the ledger SHOULD hold on the control account (Accounts payable for bills and their
payments, Accounts receivable for invoices, payments and credits) and compare it with what the record's entries actually hold. A difference means a
record changed without its entry following (or an entry was made by other means); the page lists each one. fix() posts the missing entries.
Manual journal entries cannot touch the payable or receivable accounts, so they never cause a difference.
"""
from collections import defaultdict

from django.db.models import Sum

from . import posting
from .models import AccountMap, Bill, BillPayment, CreditMemo, Invoice, JournalEntry, JournalLine, Payment


def _base(key):
    p = key.split(":")
    return ":".join(p[:2])


def _posted(payable_id, receivable_id):
    """{base key: net debit on the control account} from every keyed entry and every reversal of one."""
    keyed = dict(JournalEntry.objects.exclude(source_key="").values_list("pk", "source_key"))
    rev = dict(JournalEntry.objects.filter(reversal_of__isnull=False).values_list("pk", "reversal_of_id"))
    net = defaultdict(int)
    rows = JournalLine.objects.filter(account_id__in=[payable_id, receivable_id]).values("entry", "account").annotate(d=Sum("debit_cents"), c=Sum("credit_cents"))
    for r in rows:
        key = keyed.get(r["entry"]) or keyed.get(rev.get(r["entry"]))
        if key:
            net[(_base(key), r["account"])] += (r["d"] or 0) - (r["c"] or 0)
    return net


def run():
    """{on, differences: [{kind, label, url_name, pk, ledger, should}], totals: {...}, balanced}. ledger/should are cents on the control account, debit positive."""
    s = posting.start()
    if s is None:
        return {"on": False, "differences": [], "totals": [], "balanced": True}
    ap = AccountMap.objects.get(role="payable").account_id
    ar = AccountMap.objects.get(role="receivable").account_id
    posted = _posted(ap, ar)
    diffs, tot = [], {"ap_ledger": 0, "ap_should": 0, "ar_ledger": 0, "ar_should": 0}

    def compare(kind, label, url_name, pk, key, acct, should, group):
        got = posted.get((key, acct), 0)
        tot[group + "_ledger"] += got
        tot[group + "_should"] += should
        if got != should:
            diffs.append({"kind": kind, "label": label, "url_name": url_name, "pk": pk, "ledger": got, "should": should})

    for b in Bill.objects.prefetch_related("lines", "payments").order_by("bill_date", "id"):
        should = -b.total_cents if (b.status == Bill.Status.OPEN and b.bill_date >= s) else 0
        compare("bill", str(b), "bill_detail", b.pk, f"bill:{b.pk}", ap, should, "ap")
    for p in BillPayment.objects.select_related("bill").order_by("paid_on", "id"):
        should = p.amount_cents if (p.status == BillPayment.Status.OK and p.paid_on >= s) else 0
        compare("bill payment", f"Payment on {p.bill}", "bill_detail", p.bill_id, f"billpay:{p.pk}", ap, should, "ap")
    from django.utils import timezone
    for i in Invoice.objects.select_related("job").prefetch_related("lines").order_by("id"):
        day = timezone.localdate(i.sent_at or i.created_at)
        should = i.total_cents if (i.status == Invoice.Status.SENT and day >= s) else 0
        compare("invoice", str(i), "invoice_print", i.pk, f"invoice:{i.pk}", ar, should, "ar")
    for p in Payment.objects.select_related("invoice").order_by("received_at", "id"):
        should = -p.amount_cents if p.received_at >= s else 0
        compare("payment", f"Payment on {p.invoice}", "invoice_print", p.invoice_id, f"payment:{p.pk}", ar, should, "ar")
    for m in CreditMemo.objects.select_related("invoice").order_by("issued_on", "id"):
        should = -m.amount_cents if (m.status == CreditMemo.Status.OK and m.issued_on >= s) else 0
        compare("credit", f"Credit {m.number}", "invoice_print", m.invoice_id, f"credit:{m.pk}", ar, should, "ar")
    from . import ledger
    return {"on": True, "differences": diffs, "totals": tot, "balanced": ledger.trial_balance()["balanced"], "start": s}


def fix(user):
    """Post the entries that are missing (or take back ones that should be gone). Returns how many records were brought back in line."""
    from .models import Bill as B
    n = 0
    for b in B.objects.all():
        before = _posted_for(f"bill:{b.pk}")
        if b.status == B.Status.OPEN:
            if before == 0 and posting.active_for(b.bill_date) and posting.post_bill(b, user):
                n += 1
        elif before != 0 and posting.void_bill(b, user):
            n += 1
    for p in BillPayment.objects.select_related("bill"):
        before = _posted_for(f"billpay:{p.pk}")
        if p.status == BillPayment.Status.OK:
            if before == 0 and posting.active_for(p.paid_on) and posting.post_bill_payment(p, user):
                n += 1
        elif before != 0 and posting.void_bill_payment(p, user):
            n += 1
    for i in Invoice.objects.select_related("job"):
        if posting.sync_invoice(i, user):
            n += 1
    for p in Payment.objects.select_related("invoice__job"):
        if posting.sync_payment(p, user):
            n += 1
    for m in CreditMemo.objects.select_related("invoice__job"):
        if posting.sync_credit(m, user):
            n += 1
    return n


def _posted_for(key):
    """Net amount (absolute lines) a record's entries hold, to tell whether it has anything standing. Zero when never posted or fully reversed."""
    e = JournalEntry.objects.filter(source_key=key).first()
    if e is None:
        return 0
    if JournalEntry.objects.filter(reversal_of=e).exists():
        return 0
    return JournalLine.objects.filter(entry=e).aggregate(t=Sum("debit_cents"))["t"] or 0
