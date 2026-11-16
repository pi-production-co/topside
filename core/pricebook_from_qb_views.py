"""Materials > Add from QuickBooks: make price book items from the QuickBooks item list (rules in core/pricebook_from_qb.py)."""
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import pricebook_from_qb as fq


def may_add(user):
    from .roles import is_executive
    return user.has_perm("core.add_pricebookitem") and user.has_perm("core.change_pricebookitem") and not is_executive(user)


@never_cache
def from_quickbooks(request):
    u = request.user
    if not may_add(u):
        raise PermissionDenied
    src = request.POST if request.method == "POST" else request.GET
    item_type, header, rematch = src.get("type", "NonInventory"), src.get("header", ""), bool(src.get("rematch"))
    keep = {"type": item_type, "header": header, "go": "1", **({"rematch": "1"} if rematch else {})}

    if request.method == "POST":
        try:
            plan = fq.make_plan(item_type, header, rematch)
            if str(plan["new"] + plan["link"] + plan["relink"]) != (request.POST.get("expect") or ""):
                raise fq.FromQbError("The list changed since you previewed it. Look at it again, then choose.")
            if not plan["new"] and not plan["link"] and not plan["relink"]:
                raise fq.FromQbError("Nothing to do: every one of them is already in the price book and matched.")
            made = fq.apply(u, item_type, header, rematch)
            messages.success(request, f"Added {made['new']} item{'s' if made['new'] != 1 else ''} to the price book, matched {made['link']} that were already there"
                                      + (f" and moved {made['relink']} from another QuickBooks item" if made["relink"] else "") + ". "
                                      "They are matched to their QuickBooks items, so purchase orders can use them right away.")
        except fq.FromQbError as e:
            messages.error(request, str(e))
        return HttpResponseRedirect(reverse("pricebook_from_qb") + "?" + urlencode(keep))

    ctx = {**admin.site.each_context(request), "title": "Add price book items from QuickBooks", "type": item_type, "header": header, "rematch": rematch, "types": fq.type_counts(), "plan": None, "shown": fq.SHOW}
    if src.get("go"):
        try:
            plan = fq.make_plan(item_type, header, rematch)
            ctx["plan"] = {**plan, "rows": plan["rows"][:fq.SHOW], "to_do": plan["new"] + plan["link"] + plan["relink"]}
        except fq.FromQbError as e:
            messages.error(request, str(e))
    return render(request, "core/pricebook_from_qb.html", ctx)
