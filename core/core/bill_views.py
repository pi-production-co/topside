"""Bills (accounting A2): the Bills owed list, Enter a bill, a bill's page and Void. Rules live in core/bills.py, numbers in core/payables.py."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import books, bills, paper, payables
from .estimates import money
from .models import Bill, BillPayment, ExpenseAccount, Job, SubWorkOrder, Subcontractor, Supplier

LINE_ROWS = 3


def _may_see(user):
    return user.has_perm("core.view_bill") or user.has_perm("core.change_bill")


def payables_page(request):
    if not _may_see(request.user):
        raise PermissionDenied
    ctx = {**admin.site.each_context(request), "title": "Bills owed", "p": payables.build(), "can_add": request.user.has_perm("core.add_bill"), "can_quick": request.user.has_perm("core.add_bill") and request.user.has_perm("core.add_billpayment"),
           "locked_through": books.locked_through()}
    return render(request, "core/payables.html", ctx)


def _read_form(post):
    """Turn the posted form into keyword arguments for bills.create_bill, or raise ValidationError."""
    vendor = post.get("vendor", "")
    supplier = subcontractor = None
    kind, _, pk = vendor.partition(":")
    if kind == "s" and pk.isdigit():
        supplier = Supplier.objects.filter(pk=pk).first()
    elif kind == "c" and pk.isdigit():
        subcontractor = Subcontractor.objects.filter(pk=pk).first()
    if not (supplier or subcontractor):
        raise ValidationError("Choose who the bill is from.")
    try:
        bill_date = date.fromisoformat(post.get("bill_date", ""))
    except ValueError:
        raise ValidationError("Choose the date on the bill.")
    due = None
    if post.get("due_date", "").strip():
        try:
            due = date.fromisoformat(post["due_date"])
        except ValueError:
            raise ValidationError("Choose a valid due date, or leave it empty to work it out from the terms.")
    po = None
    if post.get("purchase_order", "").isdigit():
        from .models import MaterialOrder
        po = MaterialOrder.objects.filter(pk=post["purchase_order"]).first()
        if po is None:
            raise ValidationError("That purchase order was not found.")
    descs, accounts, jobrefs, amounts, wos = (post.getlist(k) for k in ("line_desc", "line_account", "line_job", "line_amount", "line_wo"))
    lines = []
    for i in range(len(amounts)):
        desc, acct, jref, amt = (descs[i] if i < len(descs) else "").strip(), (accounts[i] if i < len(accounts) else ""), \
            (jobrefs[i] if i < len(jobrefs) else "").strip(), amounts[i].strip()
        woref = (wos[i] if i < len(wos) else "").strip()
        if not (desc or jref or amt or woref):
            continue                                                  # a blank spare row
        if not acct.isdigit() or not (account := ExpenseAccount.objects.filter(pk=acct, active=True).first()):
            raise ValidationError(f"Line {i + 1}: choose an expense account.")
        job = None
        if jref:
            job = Job.objects.filter(job_number__iexact=jref).first()
            if job is None:
                raise ValidationError(f"Line {i + 1}: no job has the number {jref}. Leave it empty if this is not for one job.")
        wo = None
        if woref:
            wo = SubWorkOrder.objects.filter(pk=woref).first() if woref.isdigit() else None
            if wo is None:
                raise ValidationError(f"Line {i + 1}: that work order was not found.")
        lines.append({"description": desc, "account": account, "job": job, "work_order": wo, "amount_cents": bills.to_cents(amt)})
    return {"supplier": supplier, "subcontractor": subcontractor, "purchase_order": po, "bill_number": post.get("bill_number", ""),
            "bill_date": bill_date, "terms": post.get("terms", ""), "due_date": due, "memo": post.get("memo", ""), "lines": lines}


@never_cache
def bill_new(request):
    if not request.user.has_perm("core.add_bill"):
        raise PermissionDenied
    error = ""
    post = request.POST if request.method == "POST" else None
    if post is not None:
        try:
            bill = bills.create_bill(request.user, **_read_form(post))
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, f"Bill entered: {money(bill.total_cents)} from {bill.vendor_name}, due {bill.due_date:%b %d, %Y}.")
            return HttpResponseRedirect(reverse("bill_detail", args=[bill.pk]))
    posted_lines = []
    if post is not None:
        n = max(len(post.getlist("line_amount")), LINE_ROWS)
        for i in range(n):
            g = lambda k: (post.getlist(k)[i] if i < len(post.getlist(k)) else "")
            posted_lines.append({"desc": g("line_desc"), "account": g("line_account"), "job": g("line_job"), "amount": g("line_amount"), "wo": g("line_wo")})
    else:
        posted_lines = [{"desc": "", "account": "", "job": "", "amount": "", "wo": ""} for _ in range(LINE_ROWS)]
    from .models import MaterialOrder
    orders = MaterialOrder.objects.exclude(status=MaterialOrder.Status.DRAFT).select_related("supplier", "job__primary_contact").order_by("-id")[:300]
    ctx = {**admin.site.each_context(request), "title": "Enter a bill", "error": error, "terms": Bill.Terms.choices,
           "suppliers": [("s:%d" % x.pk, x.name) for x in Supplier.objects.order_by("name")],
           "subs": [("c:%d" % x.pk, x.company) for x in Subcontractor.objects.filter(active=True).order_by("company")],
           "accounts": ExpenseAccount.objects.filter(active=True), "orders": orders, "jobs": bills.open_jobs()[:500],
           "lines": posted_lines, "f": {k: (post.get(k, "") if post is not None else "") for k in ("vendor", "purchase_order", "bill_number", "bill_date", "terms", "due_date", "memo")},
           "today": timezone.localdate().isoformat(), "locked_through": books.locked_through(), "paper": {"letterhead": paper.letterhead(request)}}
    if post is None and request.GET.get("wo", "").isdigit():             # "Enter their bill" from the subs-owed list
        from . import payables
        wo = SubWorkOrder.objects.filter(pk=request.GET["wo"]).select_related("subcontractor").first()
        row = next((r for r in payables.unbilled_subs() if wo and r["wo"].pk == wo.pk), None)
        if wo and row:
            ctx["f"]["vendor"] = f"c:{wo.subcontractor_id}"
            acct = ExpenseAccount.objects.filter(name="Subcontractor labor", active=True).first()
            ctx["lines"][0] = {"desc": wo.scope, "account": str(acct.pk) if acct else "", "job": "", "wo": str(wo.pk), "amount": f"{row['owed_cents'] / 100:.2f}"}
    ctx["workorders"] = [(w.pk, f"{w.subcontractor.company} \u00b7 {w.scope} \u00b7 {w.job.job_number} {w.job.primary_contact.name}")
                         for w in SubWorkOrder.objects.exclude(status=SubWorkOrder.Status.OFFERED).select_related("subcontractor", "job__primary_contact").order_by("-id")[:300]]
    if not ctx["f"]["bill_date"]:
        ctx["f"]["bill_date"] = ctx["today"]
    if not ctx["f"]["terms"]:
        ctx["f"]["terms"] = Bill.Terms.NET30
    return render(request, "core/bill_new.html", ctx)


def bill_detail(request, pk):
    if not _may_see(request.user):
        raise PermissionDenied
    bill = get_object_or_404(Bill.objects.select_related("supplier", "subcontractor", "purchase_order", "voided_by", "created_by"), pk=pk)
    lines = list(bill.lines.select_related("account", "job__primary_contact"))
    payments = list(bill.payments.select_related("recorded_by", "voided_by"))
    ctx = {**admin.site.each_context(request), "title": f"Bill from {bill.vendor_name}", "bill": bill, "lines": lines, "total": money(bill.total_cents),
           "paid": money(bill.paid_cents), "balance": money(bill.balance_cents), "locked": books.is_locked(bill.bill_date),
           "can_void": request.user.has_perm("core.change_bill") and bill.status == Bill.Status.OPEN and not any(p.status == "ok" for p in payments),
           "payments": payments, "can_pay": request.user.has_perm("core.add_billpayment") and bill.status == Bill.Status.OPEN and bill.balance_cents > 0,
           "can_void_payment": request.user.has_perm("core.change_billpayment"), "paper": {"letterhead": paper.letterhead(request)}}
    job_ids = {ln.job_id for ln in lines}        # a button back to the job when every line of the bill belongs to the same one (r242)
    if len(job_ids) == 1 and None not in job_ids and request.user.has_perm("core.view_job"):
        ctx["job_url"] = reverse("job_overview", args=[job_ids.pop()])
    return render(request, "core/bill_detail.html", ctx)


def bill_void(request, pk):
    if request.method != "POST":
        return HttpResponseRedirect(reverse("bill_detail", args=[pk]))
    bill = get_object_or_404(Bill, pk=pk)
    try:
        bills.void_bill(bill, request.user, request.POST.get("reason", ""))
        messages.success(request, "The bill is void. It stays on file with your reason.")
    except PermissionDenied:
        raise
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return HttpResponseRedirect(reverse("bill_detail", args=[pk]))


@never_cache
def bill_pay(request, pk):
    if not request.user.has_perm("core.add_billpayment"):
        raise PermissionDenied
    bill = get_object_or_404(Bill.objects.select_related("supplier", "subcontractor"), pk=pk)
    balance = bill.balance_cents
    error = "This bill is void, so it cannot take a payment." if bill.status == Bill.Status.VOID else (
        "This bill is already paid in full." if balance <= 0 else "")
    form = {"method": "check", "amount": f"{balance / 100:.2f}" if balance > 0 else "", "date": timezone.localdate().isoformat(), "reference": ""}
    if request.method == "POST" and not error:
        form = {k: request.POST.get(k, "").strip() for k in ("method", "amount", "date", "reference")}
        try:
            try:
                paid_on = date.fromisoformat(form["date"])
            except ValueError:
                raise ValidationError("Choose the date it was paid.")
            bills.pay_bill(request.user, bill, amount_cents=bills.to_cents(form["amount"]), method=form["method"], paid_on=paid_on, reference=form["reference"])
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, f"Payment of {form['amount']} recorded.")
            return HttpResponseRedirect(reverse("bill_detail", args=[bill.pk]))
    ctx = {**admin.site.each_context(request), "title": "Pay a bill", "bill": bill, "form": form, "error": error, "methods": BillPayment.Method.choices,
           "balance": money(balance), "locked_through": books.locked_through()}
    return render(request, "core/bill_pay.html", ctx)


def payment_void(request, pk):
    pay = get_object_or_404(BillPayment.objects.select_related("bill"), pk=pk)
    if request.method == "POST":
        try:
            bills.void_payment(pay, request.user, request.POST.get("reason", ""))
            messages.success(request, "The payment is void and the bill owes that money again.")
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    return HttpResponseRedirect(reverse("bill_detail", args=[pay.bill_id]))


@never_cache
def quick_expense(request):
    u = request.user
    if not (u.has_perm("core.add_bill") and u.has_perm("core.add_billpayment")):
        raise PermissionDenied
    error = ""
    post = request.POST if request.method == "POST" else None
    if post is not None:
        try:
            supplier = Supplier.objects.filter(pk=post["vendor"]).first() if post.get("vendor", "").isdigit() else None
            account = ExpenseAccount.objects.filter(pk=post.get("account") or 0, active=True).first()
            if account is None:
                raise ValidationError("Choose an expense account.")
            try:
                on = date.fromisoformat(post.get("date", ""))
            except ValueError:
                raise ValidationError("Choose the date of the purchase.")
            job = None
            if post.get("job", "").strip():
                job = Job.objects.filter(job_number__iexact=post["job"].strip()).first()
                if job is None:
                    raise ValidationError(f"No job has the number {post['job'].strip()}. Leave it empty if this is not for one job.")
            bill = bills.quick_expense(u, supplier=supplier, new_vendor=post.get("new_vendor", ""), on=on, amount_cents=bills.to_cents(post.get("amount", "")),
                                       account=account, method=post.get("method", ""), job=job, description=post.get("description", ""),
                                       reference=post.get("reference", ""), receipt=request.FILES.get("receipt"))
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, f"Expense saved: {money(bill.total_cents)} paid to {bill.vendor_name}.")
            return HttpResponseRedirect(reverse("bill_detail", args=[bill.pk]))
    f = {k: (post.get(k, "") if post is not None else "") for k in ("vendor", "new_vendor", "date", "method", "amount", "account", "job", "description", "reference")}
    f["date"] = f["date"] or timezone.localdate().isoformat()
    f["method"] = f["method"] or "card"
    ctx = {**admin.site.each_context(request), "title": "Quick expense", "error": error, "f": f, "suppliers": Supplier.objects.order_by("name"),
           "accounts": ExpenseAccount.objects.filter(active=True), "methods": BillPayment.Method.choices, "jobs": bills.open_jobs()[:500],
           "locked_through": books.locked_through()}
    return render(request, "core/quick_expense.html", ctx)
