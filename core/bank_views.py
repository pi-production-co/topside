"""Banking pages: accounts and import, the review list, and reconciliation (rules in core/banking.py and core/reconcile.py)."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import banking, posting, reconcile
from .bills import to_cents
from .models import Account, BankAccount, BankImport, BankTransaction, Reconciliation


def _may_view(user):
    if not user.has_perm("core.view_banktransaction"):
        raise PermissionDenied


def _dollars(text):
    """'1,234.56' or '-1234.56' or '(12.00)' -> cents, any sign. Blank is not allowed."""
    try:
        v = banking.parse_amount(text)
    except ValueError:
        v = None
    if v is None:
        raise ValidationError("Type the balance as a number, like 5280.14.")
    return v


def bank_home(request):
    _may_view(request.user)
    if request.method == "POST":
        act = request.POST.get("action")
        try:
            if act == "add":
                acct = Account.objects.filter(pk=int(request.POST.get("ledger") or 0), active=True).first()
                if acct is None:
                    raise ValidationError("Choose the ledger account this belongs to.")
                ba = banking.add_account(request.user, request.POST.get("name"), acct, request.POST.get("kind"), bool(request.POST.get("charges_positive")))
                messages.success(request, f"Added {ba}.")
            elif act == "import":
                ba = BankAccount.objects.filter(pk=int(request.POST.get("account") or 0)).first()
                f = request.FILES.get("file")
                if ba is None:
                    raise ValidationError("Choose which account the file is for.")
                if not f:
                    raise ValidationError("Choose the statement file (a .csv).")
                if f.size > banking.MAX_FILE:
                    raise ValidationError("That file is too large to be a statement.")
                try:
                    text = f.read().decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise ValidationError("Save the statement as CSV (UTF-8) and try again.")
                imp = banking.import_file(request.user, ba, text, f.name)
                messages.success(request, f"{imp.rows_added} new line{'s' if imp.rows_added != 1 else ''} added to {ba}; {imp.rows_skipped} already here.")
                return HttpResponseRedirect(reverse("bank_review") + f"?account={ba.pk}")
            else:
                raise ValidationError("Unknown action.")
        except ValueError:
            messages.error(request, "Choose from the list.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("bank_home"))
    accounts = list(BankAccount.objects.annotate(new=Count("transactions", filter=Q(transactions__status="new")), last=Max("imports__created_at")))
    for a in accounts:
        r = reconcile.last_done(a)
        a.reconciled_to = r.statement_date if r else None
    used = BankAccount.objects.values_list("account_id", flat=True)
    return render(request, "core/bank_home.html", {
        **admin.site.each_context(request), "title": "Bank accounts", "accounts": accounts, "imports": BankImport.objects.select_related("bank_account")[:10],
        "ledger_accounts": [a for a in Account.objects.filter(active=True, kind__in=["asset", "liability"]) if a.pk not in set(used)],
        "can_add": request.user.has_perm("core.add_bankaccount"), "can_import": request.user.has_perm("core.add_banktransaction"),
    })


def _back(request):
    return HttpResponseRedirect(request.get_full_path())


def bank_review(request):
    _may_view(request.user)
    status = request.GET.get("status", "new")
    if request.method == "POST":
        p = request.POST
        try:
            act = p.get("action")
            if act == "auto":
                ba = BankAccount.objects.filter(pk=p.get("account") or 0).first()
                n = banking.auto_match(request.user, ba)
                messages.success(request, f"Matched {n} line{'s' if n != 1 else ''}." if n else "Nothing was clear enough to match by itself.")
            else:
                txn = BankTransaction.objects.select_related("bank_account__account").get(pk=int(p.get("txn") or 0))
                if act == "match":
                    banking.match(request.user, txn, p.get("kind"), int(p.get("record") or 0))
                elif act == "categorize":
                    acct = Account.objects.filter(pk=int(p.get("account") or 0)).first()
                    if acct is None:
                        raise ValidationError("Choose an account for this line.")
                    banking.categorize(request.user, txn, acct, p.get("memo", ""))
                elif act == "transfer":
                    banking.pair_transfer(request.user, txn, BankTransaction.objects.get(pk=int(p.get("other") or 0)))
                elif act == "ignore":
                    banking.ignore(request.user, txn, p.get("memo", ""))
                elif act == "undo":
                    banking.undo(request.user, txn, p.get("memo", ""))
                else:
                    raise ValidationError("Unknown action.")
        except (ValueError, BankTransaction.DoesNotExist):
            messages.error(request, "That line could not be found.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(request.get_full_path())
    qs = BankTransaction.objects.select_related("bank_account", "entry", "customer_payment__invoice__job__primary_contact", "bill_payment__bill")
    acct = BankAccount.objects.filter(pk=request.GET.get("account") or 0).first()
    if acct:
        qs = qs.filter(bank_account=acct)
    if status in dict(BankTransaction.Status.choices):
        qs = qs.filter(status=status)
    q = (request.GET.get("q") or "").strip()[:100]
    if q:
        qs = qs.filter(description__icontains=q)
    page = Paginator(qs, 40).get_page(request.GET.get("page"))
    rows = [{"t": t, "sugg": banking.suggestions(t), "pair": banking.transfer_candidates(t)} for t in page]
    from .posting import _control_ids
    control = _control_ids()
    return render(request, "core/bank_review.html", {
        **admin.site.each_context(request), "title": "Bank review", "rows": rows, "page": page, "accounts": BankAccount.objects.filter(active=True),
        "f": {"account": acct.pk if acct else "", "status": status, "q": q}, "statuses": BankTransaction.Status.choices,
        "targets": [a for a in Account.objects.filter(active=True) if a.pk not in control], "ledger_on": posting.is_on(),
        "can_change": request.user.has_perm("core.change_banktransaction"), "query": request.GET.urlencode(),
    })


def reconcile_home(request):
    _may_view(request.user)
    if request.method == "POST":
        try:
            ba = BankAccount.objects.get(pk=int(request.POST.get("account") or 0))
            try:
                day = date.fromisoformat((request.POST.get("statement_date") or "").strip())
            except ValueError:
                raise ValidationError("Pick the statement's end date.")
            ending = _dollars(request.POST.get("ending"))
            raw = (request.POST.get("beginning") or "").strip()
            rec = reconcile.start(request.user, ba, day, ending, _dollars(raw) if raw else None)
            return HttpResponseRedirect(reverse("reconcile_work", args=[rec.pk]))
        except (ValueError, BankAccount.DoesNotExist):
            messages.error(request, "Choose an account.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("reconcile_home"))
    accounts = list(BankAccount.objects.filter(active=True))
    for a in accounts:
        a.beginning = reconcile.suggested_beginning(a)
        a.open_rec = Reconciliation.objects.filter(bank_account=a, status="open").first()
    return render(request, "core/reconcile_home.html", {
        **admin.site.each_context(request), "title": "Reconcile", "accounts": accounts, "done": Reconciliation.objects.filter(status="done").select_related("bank_account")[:20],
        "can_add": request.user.has_perm("core.add_reconciliation"),
    })


def reconcile_work(request, pk):
    _may_view(request.user)
    try:
        rec = Reconciliation.objects.select_related("bank_account__account").get(pk=pk)
    except Reconciliation.DoesNotExist:
        raise Http404
    ticked = [int(x) for x in request.POST.getlist("tick") if x.isdigit()] if request.method == "POST" else None
    if request.method == "POST":
        act = request.POST.get("action")
        try:
            if act == "finish":
                reconcile.finish(request.user, rec, ticked)
                messages.success(request, "Reconciled. Those lines are now locked.")
                return HttpResponseRedirect(reverse("reconcile_home"))
            if act == "cancel":
                reconcile.cancel(request.user, rec)
                return HttpResponseRedirect(reverse("reconcile_home"))
            if act == "reopen":
                reconcile.reopen(request.user, rec)
                messages.success(request, "Reopened.")
                return HttpResponseRedirect(reverse("reconcile_work", args=[rec.pk]))
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
    done = rec.status == Reconciliation.Status.DONE
    if done:
        lines = list(rec.transactions.order_by("date", "id"))
        ids = [t.pk for t in lines]
        s = {"total": sum(t.amount_cents for t in lines)}
        s["cleared"] = rec.beginning_cents + s["total"]
        s["difference"] = rec.ending_cents - s["cleared"]
        s["new_left"] = 0
    else:
        lines = list(reconcile.candidates(rec))
        ids = ticked if ticked is not None else [t.pk for t in lines]       # everything starts ticked; untick what is not on the statement
        s = reconcile.summary(rec, ids)
    return render(request, "core/reconcile_work.html", {
        **admin.site.each_context(request), "title": "Reconcile " + rec.bank_account.name, "rec": rec, "lines": lines, "ticked": set(ids), "s": s, "done": done,
        "ledger_bal": reconcile.ledger_balance(rec) if posting.is_on() else None, "can_change": request.user.has_perm("core.change_reconciliation"),
        "can_reopen": request.user.has_perm("core.delete_reconciliation") and done and reconcile.last_done(rec.bank_account).pk == rec.pk,
    })
