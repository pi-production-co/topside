"""A customer's statement page, printable (rules in core/statements.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.urls import reverse

from . import statements
from .models import Contact


def statement(request, pk):
    u = request.user
    if not (u.has_perm("core.view_invoice") or u.has_perm("core.change_invoice")):
        raise PermissionDenied
    contact = get_object_or_404(Contact, pk=pk)
    doc = statements.build(contact)
    return render(request, "core/statement.html", {**admin.site.each_context(request), "title": f"Statement for {contact.name}", "doc": doc, "back": reverse("unpaid_invoices")})
