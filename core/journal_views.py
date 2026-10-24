"""Accounting > Journal entries and Ledger check (rules in core/posting.py, core/ledger.py and core/ledger_check.py)."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import ledger_check, posting
from .bills import to_cents
from .models import Account, ChangeLog, Job, JournalEntry, JournalLine

ROWS = 8


def _need(user, perm="core.view_journalentry"):
    if not user.has_perm(perm):
        raise PermissionDenied


def journal_list(request):
    _need(request.user)
    f = request.GET
    qs = JournalEntry.objects.prefetch_related("lines")
    src = f.get("source", "")
    if src in dict(JournalEntry.Source.choices):
        qs = qs.filter(source=src)
    q = (f.get("q") or "").strip()[:100]
    if q:
        qs = qs.filter(Q(memo__icontains=q) | Q(lines__account__name__icontains=q) | Q(lines__memo__icontains=q)).distinct()
    for key, op in (("from", "gte"), ("to", "lte")):
        try:
            qs = qs.filter(**{f"date__{op}": date.fromisoformat(f.get(key, ""))})
        except ValueError:
            pass
    page = Paginator(qs, 50).get_page(f.get("page"))
    rows = [{"e": e, "total": sum(ln.debit_cents for ln in e.lines.all())} for e in page]
    return render(request, "core/journal_list.html", {
        **admin.site.each_context(request), "title": "Journal entries", "page": page, "rows": rows, "sources": JournalEntry.Source.choices,
        "f": {"source": src, "q": q, "from": f.get("from", ""), "to": f.get("to", "")}, "can_add": request.user.has_perm("core.add_journalentry"),
        "on": posting.is_on(),
    })


def journal_detail(request, pk):
    _need(request.user)
    try:
        e = JournalEntry.objects.select_related("reversal_of", "created_by").get(pk=pk)
    except JournalEntry.DoesNotExist:
        raise Http404
    if request.method == "POST":
        try:
            day = None
            raw = (request.POST.get("date") or "").strip()
            if raw:
                day = date.fromisoformat(raw)
            m = posting.reverse_manual(e, request.user, request.POST.get("reason"), day)
            messages.success(request, f"Reversed. {m.number} undoes {e.number}.")
        except PermissionDenied:
            raise
        except ValueError:
            messages.error(request, "Pick a valid date.")
        except ValidationError as ex:
            messages.error(request, " ".join(ex.messages))
        return HttpResponseRedirect(reverse("journal_detail", args=[pk]))
    lines = list(e.lines.select_related("account", "job"))
    reversed_by = JournalEntry.objects.filter(reversal_of=e).first()
    can_reverse = (request.user.has_perm("core.change_journalentry") and e.source in ("manual", "opening") and reversed_by is None)
    return render(request, "core/journal_detail.html", {
        **admin.site.each_context(request), "title": e.number, "e": e, "lines": lines, "reversed_by": reversed_by, "can_reverse": can_reverse,
        "debit": sum(ln.debit_cents for ln in lines), "credit": sum(ln.credit_cents for ln in lines),
    })


def journal_new(request):
    _need(request.user, "core.add_journalentry")
    accounts = list(Account.objects.filter(active=True))
    blank = [{"account": "", "debit": "", "credit": "", "memo": "", "job": ""} for _ in range(ROWS)]
    rows, form = blank, {"date": timezone.localdate().isoformat(), "memo": ""}
    if request.method == "POST":
        p = request.POST
        form = {"date": p.get("date", ""), "memo": p.get("memo", "")}
        rows = [{"account": p.get(f"account_{i}", ""), "debit": p.get(f"debit_{i}", ""), "credit": p.get(f"credit_{i}", ""), "memo": p.get(f"memo_{i}", ""),
                 "job": p.get(f"job_{i}", "")} for i in range(ROWS)]
        try:
            try:
                day = date.fromisoformat(form["date"])
            except ValueError:
                raise ValidationError("Pick the date of the entry.")
            by_id = {str(a.pk): a for a in accounts}
            lines = []
            for r in rows:
                if not (r["account"] or r["debit"].strip() or r["credit"].strip()):
                    continue
                if r["account"] not in by_id:
                    raise ValidationError("Every line with an amount needs an account.")
                job = None
                if r["job"].strip():
                    job = Job.objects.filter(job_number=r["job"].strip()).first()
                    if job is None:
                        raise ValidationError(f"There is no job numbered {r['job'].strip()}.")
                d = to_cents(r["debit"]) if r["debit"].strip() else 0
                c = to_cents(r["credit"]) if r["credit"].strip() else 0
                lines.append({"account": by_id[r["account"]], "debit": d, "credit": c, "memo": r["memo"][:300], "job": job})
            entry = posting.post_manual(request.user, day, form["memo"], lines)
            messages.success(request, f"Posted {entry.number}.")
            return HttpResponseRedirect(reverse("journal_detail", args=[entry.pk]))
        except ValidationError as ex:
            messages.error(request, " ".join(ex.messages))
    return render(request, "core/journal_new.html", {**admin.site.each_context(request), "title": "New journal entry", "accounts": accounts, "rows": rows, "form": form,
                                                      "on": posting.is_on(), "start": posting.start()})


def ledger_check_page(request):
    _need(request.user)
    if request.method == "POST":
        if not request.user.has_perm("core.change_journalentry"):
            raise PermissionDenied
        try:
            n = ledger_check.fix(request.user)
            messages.success(request, f"Brought {n} record{'s' if n != 1 else ''} back in line." if n else "Nothing needed posting.")
        except ValidationError as ex:
            messages.error(request, " ".join(ex.messages))
        return HttpResponseRedirect(reverse("ledger_check"))
    res = ledger_check.run()
    return render(request, "core/ledger_check.html", {**admin.site.each_context(request), "title": "Ledger check", "res": res,
                                                       "can_fix": request.user.has_perm("core.change_journalentry")})
