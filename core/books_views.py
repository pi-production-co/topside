"""Setup > Accounting setup: the month lock and a link to the expense accounts (rules in core/books.py)."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import books
from .models import ExpenseAccount


def may_view(user):
    return user.has_perm("core.view_expenseaccount") or user.has_perm("core.change_expenseaccount")


def setup_page(request):
    if not may_view(request.user):
        raise PermissionDenied
    if request.method == "POST":
        raw = (request.POST.get("through") or "").strip()
        try:
            through = date.fromisoformat(raw) if raw else None
            saved = books.set_lock(through, request.user)
            messages.success(request, f"Books are locked through {saved:%b %d, %Y}." if saved else "The books are unlocked.")
        except PermissionDenied as e:
            messages.error(request, str(e) or "You cannot change this.")
        except (ValidationError, ValueError) as e:
            messages.error(request, " ".join(getattr(e, "messages", None) or ["Pick a month from the list."]))
        return HttpResponseRedirect(reverse("books_setup"))
    through = books.locked_through()
    options = books.past_month_ends()
    if through and through not in options:
        options.append(through)
    ok_any, _ = books.may_change_lock(request.user, None if through is None else through)
    return render(request, "core/books_setup.html", {
        **admin.site.each_context(request), "title": "Accounting setup", "through": through, "options": sorted(options, reverse=True),
        "can_change": request.user.has_perm("core.change_expenseaccount"), "can_reopen": request.user.has_perm("core.delete_expenseaccount"),
        "accounts": ExpenseAccount.objects.filter(active=True), "two_step_needed": books.needs_two_step(request.user),
    })
