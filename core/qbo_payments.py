"""
Pull payments from QuickBooks (r103, slice 2 of paying online).

QuickBooks is where customers' payments land (its own payment page, a check deposited, a card taken by phone). This reads
the Payment records, works out which Topside invoice each one paid, and saves them as Topside Payments, so the invoice
and the balance on the customer's page stay right without anyone typing.

- A QuickBooks payment can pay several invoices; each invoice's share becomes one Topside Payment. Its `provider_ref` is
  "<payment id>:<invoice id>", unique, so pulling the same payment twice never counts it twice.
- Invoices are matched by QuickBooks' own id (remembered on the invoice once seen), else by invoice number
  (`Invoice.source_ref`). Nothing is matched by customer name.
- Invoices brought in with the Open Invoices report carry an estimated payment ("date and method unknown"). When the real
  payments are at least as large, they replace the estimate (shown in the preview first); when they are smaller the
  estimate is left alone, because the pull may not reach back far enough to see every payment.
- Only the money applied to invoices is saved. Unapplied money, deposits and refund receipts are not pulled.

Pure data layer; the page is core/qbo_payment_views.py. Only an owner presses the button, and QuickBooks is contacted then.
"""
from collections import Counter, defaultdict
from datetime import date

from django.db import transaction
from django.utils import timezone

from . import qbo_api
from .models import Invoice, Payment
from .qbo_import import _cents

PROVIDER = "quickbooks"
ESTIMATE_NOTE = "Imported from QuickBooks (date and method unknown)"
CHUNK = 40


def method_for(name):
    """QuickBooks payment-method name -> Topside method. Unknown or missing names are treated as a check."""
    n = (name or "").lower()
    if "insurance" in n:
        return Payment.Method.INSURANCE_CHECK
    if "echeck" in n or "e-check" in n or "ach" in n.split() or "bank" in n or "transfer" in n:
        return Payment.Method.ACH
    if "check" in n or "cheque" in n:
        return Payment.Method.CHECK
    if "cash" in n:
        return Payment.Method.CASH
    if any(w in n for w in ("card", "visa", "master", "amex", "american", "discover", "debit")):
        return Payment.Method.CARD
    return Payment.Method.CHECK


def fetch(since):
    """Payments dated on or after `since` and the invoices they paid, straight from the connected QuickBooks. Raises qbo_api.QboError."""
    pays = qbo_api.query_all("Payment", where=f"TxnDate >= '{since.isoformat()}'", order="TxnDate")
    ids = sorted({str(t.get("TxnId")) for p in pays for ln in p.get("Line") or [] for t in ln.get("LinkedTxn") or []
                  if t.get("TxnType") == "Invoice" and t.get("TxnId")})
    invoices = []
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        invoices += qbo_api.query_all("Invoice", where="Id IN (" + ",".join(f"'{x}'" for x in part) + ")")
    return pays, invoices


def _find_invoice(iid, number, by_qbo_id, by_number):
    if iid in by_qbo_id:
        return by_qbo_id[iid]
    found = by_number.get(number) if number else None
    return found[0] if found and len(found) == 1 else None


def build(pays, invoice_docs):
    """The plan: one row per (QuickBooks payment, invoice). Returns (rows, skipped counts). Saves nothing."""
    numbers = {str(d.get("Id")): str(d.get("DocNumber") or "") for d in invoice_docs}
    by_qbo_id, by_number = {}, defaultdict(list)
    for inv in Invoice.objects.select_related("job__primary_contact").prefetch_related("payments"):
        if inv.qbo_id:
            by_qbo_id[inv.qbo_id] = inv
        if inv.source_ref:
            by_number[inv.source_ref].append(inv)
    seen = set(Payment.objects.filter(provider=PROVIDER).values_list("provider_ref", flat=True))
    skipped, rows = Counter(), []
    for p in pays:
        pid, when = str(p.get("Id")), (p.get("TxnDate") or "")[:10]
        method_name = (p.get("PaymentMethodRef") or {}).get("name") or ""
        customer = (p.get("CustomerRef") or {}).get("name") or ""
        skipped["unapplied cents"] += _cents(p.get("UnappliedAmt"))
        linked = False
        for ln in p.get("Line") or []:
            amount = _cents(ln.get("Amount"))
            for t in ln.get("LinkedTxn") or []:
                if t.get("TxnType") != "Invoice":
                    continue
                linked = True
                iid = str(t.get("TxnId"))
                number = numbers.get(iid, "")
                inv = _find_invoice(iid, number, by_qbo_id, by_number)
                row = {"ref": f"{pid}:{iid}", "pid": pid, "iid": iid, "number": number, "customer": customer, "date": when, "amount": amount,
                       "method": method_for(method_name), "method_name": method_name, "reference": (p.get("PaymentRefNum") or "").strip()[:100],
                       "invoice": inv.pk if inv else None, "status": "ready", "why": "", "replaces": []}
                if amount == 0:
                    skipped["zero amount"] += 1
                    continue
                if row["ref"] in seen:
                    row["status"], row["why"] = "duplicate", "already in Topside"
                elif inv is None:
                    row["status"], row["why"] = "unmatched", "no Topside invoice with this number" if number else "QuickBooks did not say which invoice"
                elif inv.status == Invoice.Status.VOID:
                    row["status"], row["why"] = "unmatched", "the Topside invoice is void"
                rows.append(row)
        if not linked:
            skipped["not tied to an invoice"] += 1
    _settle_estimates(rows)
    rows.sort(key=lambda r: (r["date"], r["pid"]))
    return rows, dict(skipped)


def _settle_estimates(rows):
    """Estimated payments from the Open Invoices import: replace them when the real ones cover them, else leave things alone."""
    by_invoice = defaultdict(list)
    for r in rows:
        if r["status"] == "ready":
            by_invoice[r["invoice"]].append(r)
    for pk, group in by_invoice.items():
        estimates = list(Payment.objects.filter(invoice_id=pk, provider="", reference=ESTIMATE_NOTE))
        if not estimates:
            continue
        estimated, real = sum(p.amount_cents for p in estimates), sum(r["amount"] for r in group)
        if real >= estimated:
            group[0]["replaces"] = [p.pk for p in estimates]
            group[0]["why"] = f"replaces the estimated payment of ${estimated / 100:,.2f} from the Open Invoices import"
        else:
            for r in group:
                r["status"], r["why"] = "kept", f"QuickBooks shows ${real / 100:,.2f} here, less than the estimated ${estimated / 100:,.2f} already recorded; left alone"


def summarize(rows):
    count = Counter(r["status"] for r in rows)
    return {"ready": count["ready"], "duplicate": count["duplicate"], "unmatched": count["unmatched"], "kept": count["kept"],
            "ready_cents": sum(r["amount"] for r in rows if r["status"] == "ready"), "replaced": sum(len(r["replaces"]) for r in rows if r["status"] == "ready")}


@transaction.atomic
def apply(rows, user=None):
    """Save the ready rows. Safe to run twice: a payment already saved is counted as already there."""
    made = Counter()
    for r in rows:
        if r["status"] != "ready":
            continue
        inv = Invoice.objects.select_for_update().filter(pk=r["invoice"]).first()
        if inv is None or inv.status == Invoice.Status.VOID:
            made["skipped"] += 1
            continue
        if Payment.objects.filter(provider=PROVIDER, provider_ref=r["ref"]).exists():
            made["duplicates"] += 1
            continue
        for old in Payment.objects.filter(pk__in=r.get("replaces") or [], invoice=inv, provider="", reference=ESTIMATE_NOTE):
            old.delete()
            made["replaced"] += 1
        Payment.objects.create(invoice=inv, method=r["method"], amount_cents=r["amount"], received_at=date.fromisoformat(r["date"]) if r["date"] else timezone.localdate(),
                               reference=r["reference"] or f"QuickBooks payment {r['pid']}", recorded_by=user if getattr(user, "pk", None) else None,
                               provider=PROVIDER, provider_ref=r["ref"])
        if not inv.qbo_id:
            Invoice.objects.filter(pk=inv.pk).update(qbo_id=r["iid"])
        made["payments"] += 1
        made["cents"] += r["amount"]
    return dict(made)
