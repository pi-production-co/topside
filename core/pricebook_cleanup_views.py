"""Materials > Price book clean-up: undo an import or keep only the materials you order (rules and safety notes in core/pricebook_cleanup.py)."""
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import pricebook_cleanup as pc
from . import pricebook_from_qb as fq

DEFAULT_HEADER = "P.O. Items"


def may_clean(user):
    from .roles import is_executive
    return user.has_perm("core.change_pricebookitem") and not is_executive(user)


@never_cache
def cleanup_page(request):
    u = request.user
    if not may_clean(u):
        raise PermissionDenied
    src = request.POST if request.method == "POST" else request.GET
    scope, header, batch = src.get("scope", ""), src.get("header", DEFAULT_HEADER), src.get("batch", "")
    item_type = src.get("type", "")
    keep = {"scope": scope, "header": header, "batch": batch, "type": item_type}

    if request.method == "POST":
        try:
            items, _note = pc.scope_items(scope, header, batch, item_type)
            if str(len(items)) != (request.POST.get("expect") or ""):
                raise pc.CleanupError("The list changed since you previewed it. Look at it again, then choose.")
            ids = [pb.pk for pb in items]
            act = request.POST.get("action")
            if act == "hide":
                n = pc.hide(u, ids)
                messages.success(request, f"Hid {n} item{'s' if n != 1 else ''}. They are switched off, not gone: pick Hidden items to bring them back.")
            elif act == "show":
                n = pc.show(u, ids)
                messages.success(request, f"Showed {n} item{'s' if n != 1 else ''} again.")
            elif act == "delete":
                if not u.has_perm("core.delete_pricebookitem"):
                    raise PermissionDenied
                deletable = pc.preview(items)["deletable"]
                if (request.POST.get("confirm") or "").strip() != f"DELETE {deletable}":
                    raise pc.CleanupError(f"To delete, type exactly: DELETE {deletable}")
                deleted, skipped = pc.delete_unused(u, ids)
                messages.success(request, f"Deleted {deleted} item{'s' if deleted != 1 else ''} for good." + (f" {skipped} were left alone because something still uses them." if skipped else ""))
            else:
                raise pc.CleanupError("Unknown action.")
        except pc.CleanupError as e:
            messages.error(request, str(e))
        return HttpResponseRedirect(reverse("pricebook_cleanup") + "?" + urlencode({k: v for k, v in keep.items() if v}))

    ctx = {**admin.site.each_context(request), "title": "Price book clean-up", "scope": scope, "header": header, "batch": batch, "item_type": item_type, "types": fq.type_counts(), "batches": pc.batches(),
           "can_delete": u.has_perm("core.delete_pricebookitem"), "total_items": pc.PriceBookItem.objects.count(), "preview": None, "note": ""}
    if scope:
        try:
            items, note = pc.scope_items(scope, header, batch, item_type)
            ctx.update(preview=pc.preview(items), note=note)
        except pc.CleanupError as e:
            messages.error(request, str(e))
    return render(request, "core/pricebook_cleanup.html", ctx)
