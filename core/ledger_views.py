"""Accounting > Chart of accounts and Trial balance (rules in core/ledger.py and core/chart.py)."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import chart, ledger, posting

from .models import Account, AccountMap, ChangeLog, ExpenseAccount

ROLE_KINDS = {"receivable": ("asset",), "payable": ("liability",), "income": ("income",), "tax": ("liability",), "bank": ("asset",)}
MAX_UPLOAD = 2 * 1024 * 1024


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(request, label, obj, action, repr_, changes):
    ChangeLog.objects.create(user=request.user, who=_who(request.user), action=action, model="account", label=label, object_id=obj.pk if obj else 0,
                             object_repr=repr_[:200], changes=changes)


def _may_change(user):
    return user.has_perm("core.change_account") and user.has_perm("core.add_account")


def chart_page(request):
    if not (request.user.has_perm("core.view_account") or request.user.has_perm("core.change_account")):
        raise PermissionDenied
    redirect = HttpResponseRedirect(reverse("chart_of_accounts"))
    if request.method == "POST":
        if not _may_change(request.user):
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "import":
                f = request.FILES.get("file")
                if not f:
                    raise ValidationError("Choose the exported account list (a .csv file).")
                if f.size > MAX_UPLOAD:
                    raise ValidationError("That file is too large to be an account list.")
                try:
                    text = f.read().decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise ValidationError("Save the list as CSV (UTF-8) and try again.")
                n = chart.import_accounts(text)
                matched = chart.match_expense_accounts()
                _log(request, "Chart of accounts", None, ChangeLog.Action.CHANGED, "Imported accounts", [{"field": "Imported", "old": "", "new": f"{n['added']} added, {n['updated']} updated"}])
                messages.success(request, f"{n['added']} added, {n['updated']} updated, {n['unchanged']} unchanged. {matched} expense accounts matched by name.")
            elif act == "add":
                name, kind = (request.POST.get("name") or "").strip()[:150], request.POST.get("kind")
                if not name or kind not in dict(Account.Kind.choices):
                    raise ValidationError("Give the account a name and a type.")
                if Account.objects.filter(name__iexact=name).exists():
                    raise ValidationError(f"There is already an account called {name}.")
                a = Account.objects.create(name=name, kind=kind, code=(request.POST.get("code") or "").strip()[:20])
                _log(request, "Ledger account", a, ChangeLog.Action.CREATED, str(a), [{"field": "Account", "old": "", "new": str(a)}])
                messages.success(request, f"Added {a}.")
            elif act == "toggle":
                a = Account.objects.get(pk=int(request.POST.get("account") or 0))
                if a.active and AccountMap.objects.filter(account=a).exists():
                    raise ValidationError(f"{a} is used for automatic postings. Pick another account for that first.")
                a.active = not a.active
                a.save(update_fields=["active", "updated_at"])
                _log(request, "Ledger account", a, ChangeLog.Action.CHANGED, str(a), [{"field": "Active", "old": str(not a.active), "new": str(a.active)}])
                messages.success(request, f"{a} is now {'active' if a.active else 'inactive'}.")
            elif act == "map":
                for role, kinds in ROLE_KINDS.items():
                    raw = request.POST.get(f"role_{role}") or ""
                    old = AccountMap.objects.filter(role=role).select_related("account").first()
                    if not raw:
                        if old and role != "tax":
                            continue
                        if old:
                            old.delete()
                            _log(request, "Account role", None, ChangeLog.Action.CHANGED, role, [{"field": role, "old": str(old.account), "new": "none"}])
                        continue
                    acct = Account.objects.get(pk=int(raw), active=True, kind__in=kinds)
                    if old and old.account_id == acct.pk:
                        continue
                    if old and ledger_started():
                        raise ValidationError("The ledger is already switched on, so these accounts cannot change.")
                    AccountMap.objects.update_or_create(role=role, defaults={"account": acct})
                    _log(request, "Account role", None, ChangeLog.Action.CHANGED, role, [{"field": role, "old": str(old.account) if old else "none", "new": str(acct)}])
                messages.success(request, "Saved.")
            elif act == "map_expense":
                targets = {a.pk: a for a in Account.objects.filter(kind=Account.Kind.EXPENSE, active=True)}
                changed = 0
                for ea in ExpenseAccount.objects.all():
                    raw = request.POST.get(f"ea_{ea.pk}") or ""
                    if not raw:
                        continue
                    acct = targets.get(int(raw))
                    if acct is None:
                        raise ValidationError("Pick an expense account from the list.")
                    if ea.ledger_account_id != acct.pk:
                        old = str(ea.ledger_account) if ea.ledger_account_id else "none"
                        ea.ledger_account = acct
                        ea.save(update_fields=["ledger_account", "updated_at"])
                        _log(request, "Expense account link", ea, ChangeLog.Action.CHANGED, ea.name, [{"field": ea.name, "old": old, "new": str(acct)}])
                        changed += 1
                messages.success(request, f"Linked {changed} expense account{'s' if changed != 1 else ''}.")
            elif act == "enable":
                if not request.user.has_perm("core.delete_account"):
                    raise PermissionDenied
                try:
                    day = date.fromisoformat((request.POST.get("start") or "").strip())
                except ValueError:
                    raise ValidationError("Pick the date the ledger starts.")
                done = posting.enable(day, request.user)
                messages.success(request, f"The ledger is on from {day:%b %d, %Y}. Posted {done['bills']} bills, {done['payments']} bill payments, {done['invoices']} invoices, {done['customer_payments']} customer payments and {done['credits']} credits.")
            else:
                raise ValidationError("Unknown action.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        except (Account.DoesNotExist, ValueError):
            messages.error(request, "Pick an account from the list.")
        return redirect
    accounts = list(Account.objects.all())
    roles = []
    for role, label in AccountMap.Role.choices:
        cur = AccountMap.objects.filter(role=role).first()
        roles.append({"role": role, "label": label, "current": cur.account_id if cur else None,
                      "options": [a for a in accounts if a.active and a.kind in ROLE_KINDS[role]], "optional": role == "tax"})
    expense_targets = [a for a in accounts if a.active and a.kind == Account.Kind.EXPENSE]
    expense_rows = [{"ea": ea, "pick": getattr(chart.suggest(ea, expense_targets), "pk", None), "saved": ea.ledger_account_id is not None}
                    for ea in ExpenseAccount.objects.filter(active=True)]
    return render(request, "core/chart_of_accounts.html", {
        "expense_rows": expense_rows, "expense_targets": expense_targets, "start": posting.start(), "problems": posting.problems(),
        "can_enable": request.user.has_perm("core.delete_account"),
        **admin.site.each_context(request), "title": "Chart of accounts", "groups": _grouped(accounts), "roles": roles, "can_change": _may_change(request.user),
        "kinds": Account.Kind.choices, "total": len(accounts), "unmapped_expenses": ExpenseAccount.objects.filter(active=True, ledger_account__isnull=True).count(),
        "locked": ledger_started(),
    })


def ledger_started():
    from .models import BrandSettings
    b = BrandSettings.objects.filter(pk=1).first()
    return bool(b and b.ledger_start)


def _grouped(accounts):
    out = []
    for kind, label in Account.Kind.choices:
        rows = [a for a in accounts if a.kind == kind]
        if rows:
            out.append({"label": label, "rows": rows})
    return out


def trial_balance_page(request):
    if not request.user.has_perm("core.view_journalentry"):
        raise PermissionDenied
    raw = (request.GET.get("as_of") or "").strip()
    try:
        as_of = date.fromisoformat(raw) if raw else None
    except ValueError:
        as_of = None
    tb = ledger.trial_balance(as_of)
    return render(request, "core/trial_balance.html", {**admin.site.each_context(request), "title": "Trial balance", "tb": tb, "as_of": as_of})
