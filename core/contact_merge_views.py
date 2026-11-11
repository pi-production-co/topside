"""Imports & cleanup > Merge duplicate customers: owner-only, approval only (rules in core/contact_merge.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from urllib.parse import quote

from . import contact_merge
from .roles import may_hcp_import


def merge_customers_page(request):
    if not (may_hcp_import(request.user) and request.user.has_perm("core.delete_contact")):         # it deletes the duplicates: owner only
        raise PermissionDenied
    term = " ".join((request.POST.get("term") or request.GET.get("term") or "").split())[:60]
    if request.method == "POST":
        action = request.POST.get("action")
        members = request.POST.getlist("member")
        if action == "separate":
            n = contact_merge.mark_separate(members)
            messages.success(request, f"Left {n} customer{'s' if n != 1 else ''} as separate customers.") if n else messages.info(request, "Nothing was ticked, so nothing changed.")
        else:
            try:
                if not request.POST.get("sure"):
                    raise contact_merge.MergeError("Tick the box to confirm. A merge cannot be undone.")
                keeper = request.POST.get("keeper", "")
                if not keeper.isdigit():
                    raise contact_merge.MergeError("Pick the customer to keep.")
                r = contact_merge.merge(int(keeper), members, request.user)
                messages.success(request, f"Merged {r['customers']} customer{'s' if r['customers'] != 1 else ''} into the one you kept. {r['jobs']} job{'s' if r['jobs'] != 1 else ''} and {r['addresses']} address{'es' if r['addresses'] != 1 else ''} moved over.")
            except contact_merge.MergeError as e:
                messages.error(request, str(e))
        return HttpResponseRedirect(reverse("merge_customers") + (f"?term={quote(term)}" if term else ""))
    groups = contact_merge.find(term)
    context = {**admin.site.each_context(request), "title": "Merge duplicate customers", "groups": groups, "term": term, "capped": not term and len(groups) >= contact_merge.MAX_GROUPS}
    return render(request, "core/merge_customers.html", context)
