"""
Entering and voiding bills (accounting A2). Pure rules, no HTML; the screens are core/bill_views.py.

* A bill is from exactly one vendor: a supplier or a subcontractor. It has at least one line; each line has an expense account, an amount
  over $0, and optionally a job.
* A bill can point at one of the supplier's purchase orders. Several bills can point at the same order (deliveries billed in parts).
* The bill date cannot fall in a locked month (core/books.py). The same vendor cannot have two open bills with the same vendor invoice number.
* Paying: an open bill takes payments up to what is still owed, dated on or after the bill date and outside a locked month. A mistaken
  payment is voided (bringing the balance back). A bill with payments cannot be voided until its payments are.
* A subcontractor bill's lines each name one of that sub's work orders. Paying it writes sub payments on those work orders (and voiding the
  payment removes them), so Job.cost_summary() keeps counting what subs were paid without counting the bill twice (core/job_bill_cost.py).
* Quick expense is a bill with one line plus its full payment, made in one step (a card swipe at the supply house, a receipt photo).
* With the ledger on (core/posting.py) each bill and payment also posts a ledger entry in the same step, and voiding posts the reversal.
* Voiding keeps the bill and its lines, says who and why, and is blocked in a locked month. Nothing is ever deleted.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from . import books, posting
from .models import Bill, BillLine, BillPayment, ChangeLog, ExpenseAccount, Job, MaterialOrder, SubPayment, Supplier


def to_cents(text):
    """'1,234.50' -> 123450. Raises ValidationError with a plain message."""
    try:
        value = Decimal(str(text or "").replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise ValidationError("Type each amount as a number, like 1250.00.")
    if value <= 0:
        raise ValidationError("Each amount must be more than $0.")
    return int((value * 100).quantize(Decimal("1")))


def due_for(bill_date, terms):
    return bill_date + timedelta(days=Bill.TERM_DAYS.get(terms, 30))


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(user, action, bill, text, job=None):
    ChangeLog.objects.create(user=user, who=_who(user), action=action, model="bill", label="Bill", object_id=bill.pk,
                             object_repr=str(bill)[:200], job=job, changes=[{"field": "Note", "old": "", "new": text}])


def create_bill(user, *, supplier=None, subcontractor=None, purchase_order=None, bill_number="", bill_date, terms=Bill.Terms.NET30,
                due_date=None, memo="", lines):
    """lines: [{"description", "account": ExpenseAccount, "job": Job|None, "work_order": SubWorkOrder|None, "amount_cents": int}]. Returns the saved Bill.

    A subcontractor bill must name one of that sub's work orders on every line (the line's job is then the work order's job); a supplier bill
    cannot name one. That is what lets paying the bill write sub payments, so job cost stays right."""
    if not user.has_perm("core.add_bill"):
        raise PermissionDenied
    if bool(supplier) == bool(subcontractor):
        raise ValidationError("Choose who the bill is from: a supplier or a subcontractor.")
    if terms not in Bill.TERM_DAYS:
        raise ValidationError("Choose the payment terms.")
    if not lines:
        raise ValidationError("Add at least one line saying what the bill was for.")
    for line in lines:
        if not isinstance(line["account"], ExpenseAccount) or not line["account"].active:
            raise ValidationError("Every line needs an expense account.")
        if line["amount_cents"] <= 0:
            raise ValidationError("Each amount must be more than $0.")
        wo = line.get("work_order")
        if subcontractor is not None:
            if wo is None or wo.subcontractor_id != subcontractor.pk:
                raise ValidationError(f"Every line on a bill from {subcontractor} must say which of their work orders it pays for.")
            line["job"] = wo.job
        elif wo is not None:
            raise ValidationError("Only subcontractor bills can name a work order.")
    due = due_date or due_for(bill_date, terms)
    if due < bill_date:
        raise ValidationError("The due date cannot be before the bill date.")
    books.check_open(bill_date, "This bill")
    if purchase_order is not None and (supplier is None or purchase_order.supplier_id != supplier.pk):
        raise ValidationError("That purchase order is not with this supplier.")
    bill_number = (bill_number or "").strip()
    if bill_number:
        dup = Bill.objects.filter(status=Bill.Status.OPEN, bill_number__iexact=bill_number, supplier=supplier, subcontractor=subcontractor)
        if dup.exists():
            raise ValidationError(f"{supplier or subcontractor} already has an open bill numbered {bill_number}. Open it instead of entering it twice.")
    with transaction.atomic():
        bill = Bill.objects.create(supplier=supplier, subcontractor=subcontractor, purchase_order=purchase_order, bill_number=bill_number[:40],
                                   bill_date=bill_date, due_date=due, terms=terms, memo=(memo or "")[:300], created_by=user)
        BillLine.objects.bulk_create([BillLine(bill=bill, description=(ln.get("description") or "")[:300], account=ln["account"],
                                               job=ln.get("job"), work_order=ln.get("work_order"), amount_cents=ln["amount_cents"]) for ln in lines])
        jobs = {ln["job"].pk: ln["job"] for ln in lines if ln.get("job")}
        total = sum(ln["amount_cents"] for ln in lines)
        _log(user, ChangeLog.Action.CREATED, bill, f"Entered a ${total / 100:,.2f} bill from {bill.vendor_name}.", job=next(iter(jobs.values())) if len(jobs) == 1 else None)
        posting.post_bill(bill, user)                       # the ledger entry (when the ledger is on); a refusal rolls the whole bill back
    return bill


def void_bill(bill, user, reason):
    """Mark an open bill void. Raises PermissionDenied or ValidationError (with a plain message)."""
    if not user.has_perm("core.change_bill"):
        raise PermissionDenied
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Say why the bill is being voided.")
    if bill.status == Bill.Status.VOID:
        raise ValidationError("This bill is already void.")
    if any(p.status == BillPayment.Status.OK for p in bill.payments.all()):
        raise ValidationError("This bill has payments. Void the payments first, then void the bill.")
    books.check_open(bill.bill_date, "This bill")
    with transaction.atomic():
        bill.status = Bill.Status.VOID
        bill.voided_at = timezone.now()
        bill.voided_by = user
        bill.void_reason = reason[:200]
        bill.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, bill, f"Voided: {reason[:200]}")
        posting.void_bill(bill, user)
    return bill


def open_jobs():
    """Jobs a bill line can be charged to (anything not paid, warranty or lost, plus the newest closed ones are left out on purpose)."""
    return Job.objects.exclude(stage__key__in={"paid", "warranty", "lost", "closed_out"}).select_related("primary_contact").order_by("job_number")


def orders_for(supplier):
    return MaterialOrder.objects.filter(supplier=supplier).exclude(status=MaterialOrder.Status.DRAFT).select_related("job__primary_contact").order_by("-id")


def _bill_job(bill):
    jobs = {ln.job_id: ln.job for ln in bill.lines.select_related("job") if ln.job_id}
    return next(iter(jobs.values())) if len(jobs) == 1 else None


def _write_sub_payments(bill, pay):
    """Spread a subcontractor bill payment over the bill's lines, first line first, as sub payments on each line's work order.
    A payment that brings a work order's total paid up to its final price is a Final; anything less is a Draw."""
    remaining = pay.amount_cents
    for line in bill.lines.select_related("work_order"):
        if remaining <= 0:
            break
        done = sum(sp.amount_cents for sp in line.sub_payments.all())
        take = min(remaining, line.amount_cents - done)
        if take <= 0:
            continue
        wo = line.work_order
        paid_to_date = sum(sp.amount_cents for sp in wo.payments.exclude(kind=SubPayment.Kind.CHARGEBACK)) - \
            sum(sp.amount_cents for sp in wo.payments.filter(kind=SubPayment.Kind.CHARGEBACK))
        kind = SubPayment.Kind.FINAL if paid_to_date + take >= wo.final_total_cents else SubPayment.Kind.DRAW
        SubPayment.objects.create(work_order=wo, kind=kind, amount_cents=take, paid_at=pay.paid_on, bill_payment=pay, bill_line=line,
                                  reference=pay.reference or f"Bill {bill.bill_number or bill.pk}")
        remaining -= take


def pay_bill(user, bill, *, amount_cents, method, paid_on, reference=""):
    """Record a payment toward an open bill. Returns the BillPayment."""
    if not user.has_perm("core.add_billpayment"):
        raise PermissionDenied
    if bill.status != Bill.Status.OPEN:
        raise ValidationError("This bill is void, so it cannot take a payment.")
    if method not in BillPayment.Method.values:
        raise ValidationError("Choose how the bill was paid.")
    if amount_cents <= 0:
        raise ValidationError("The amount must be more than $0.")
    if paid_on < bill.bill_date:
        raise ValidationError("The payment cannot be dated before the bill.")
    books.check_open(paid_on, "This payment")
    with transaction.atomic():
        locked = Bill.objects.select_for_update().get(pk=bill.pk)         # two people paying at once must not overpay
        owed = locked.balance_cents
        if amount_cents > owed:
            raise ValidationError(f"That is more than the ${max(owed, 0) / 100:,.2f} still owed on this bill.")
        pay = BillPayment.objects.create(bill=bill, method=method, amount_cents=amount_cents, paid_on=paid_on,
                                         reference=(reference or "").strip()[:100], recorded_by=user)
        if bill.subcontractor_id:
            _write_sub_payments(bill, pay)
        _log(user, ChangeLog.Action.CREATED, bill, f"Paid ${amount_cents / 100:,.2f} by {pay.get_method_display().lower()}"
             + (f" ({pay.reference})" if pay.reference else "") + f" on {paid_on:%b %d, %Y}.", job=_bill_job(bill))
        posting.post_bill_payment(pay, user)
    return pay


def void_payment(payment, user, reason):
    if not user.has_perm("core.change_billpayment"):
        raise PermissionDenied
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Say why the payment is being voided.")
    if payment.status == BillPayment.Status.VOID:
        raise ValidationError("This payment is already void.")
    books.check_open(payment.paid_on, "This payment")
    with transaction.atomic():
        payment.status = BillPayment.Status.VOID
        payment.voided_at = timezone.now()
        payment.voided_by = user
        payment.void_reason = reason[:200]
        payment.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
        payment.sub_payments.all().delete()           # the sub payments this made go with it, so the work order's paid total (and job cost) drop back
        _log(user, ChangeLog.Action.CHANGED, payment.bill, f"Voided the ${payment.amount_cents / 100:,.2f} payment of {payment.paid_on:%b %d, %Y}: {reason[:200]}",
             job=_bill_job(payment.bill))
        posting.void_bill_payment(payment, user)
    return payment


def quick_expense(user, *, supplier=None, new_vendor="", on, amount_cents, account, method, job=None, description="", reference="", receipt=None):
    """A bill plus its full payment in one step. `receipt` is an uploaded picture (optional). Returns the Bill."""
    from django.core.files.base import ContentFile
    import uuid
    from .photos import PhotoError, process_image
    if not (user.has_perm("core.add_bill") and user.has_perm("core.add_billpayment")):
        raise PermissionDenied
    new_vendor = (new_vendor or "").strip()
    if not supplier and not new_vendor:
        raise ValidationError("Choose the store or vendor, or type its name.")
    if amount_cents <= 0:
        raise ValidationError("The amount must be more than $0.")
    jpeg = None
    if receipt:
        try:
            jpeg = process_image(receipt)[0]
        except PhotoError as exc:
            raise ValidationError(str(exc))
    with transaction.atomic():
        if not supplier:
            if not user.has_perm("core.add_supplier"):
                raise PermissionDenied
            supplier = Supplier.objects.filter(name__iexact=new_vendor).first() or Supplier.objects.create(name=new_vendor[:200])
        bill = create_bill(user, supplier=supplier, bill_date=on, terms=Bill.Terms.RECEIPT, memo=description,
                           lines=[{"description": description, "account": account, "job": job, "amount_cents": amount_cents}])
        pay_bill(user, bill, amount_cents=amount_cents, method=method, paid_on=on, reference=reference)
        if jpeg:                                                       # last, so a refused payment never leaves a stray file behind
            bill.receipt.save(uuid.uuid4().hex + ".jpg", ContentFile(jpeg), save=True)
    return bill
