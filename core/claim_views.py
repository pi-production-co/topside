"""The Insurance claims page: what the insurers owe us and who needs a call (see core/claims.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse

from . import claims, moves
from .roles import may_claims
from .views import _fail, _json_body


def _can_edit(user):
    return user.has_perm("core.change_insuranceclaim")


def claims_tracker(request):
    if not may_claims(request.user):
        raise PermissionDenied
    data = claims.build(group=request.GET.get("show", "open"), carrier=request.GET.get("carrier", "").strip(),
                        search=request.GET.get("q", ""))
    context = {
        **admin.site.each_context(request),
        "title": "Insurance claims", "d": data, "act_url": reverse("claims_act"),
        "can_edit": _can_edit(request.user),
        "can_amount": request.user.has_perm("core.add_claimamount"),
        "can_note": request.user.has_perm("core.add_note"),
        "can_add": request.user.has_perm("core.add_insuranceclaim"),
        "kinds": claims.ClaimAmount.Kind.choices,
        "statuses": claims.InsuranceClaim.Status.choices,
        "quiet_days": claims.QUIET_DAYS,
    }
    return render(request, "core/claims.html", context)


def claims_act(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    user = request.user
    if not _can_edit(user):
        return _fail("You don't have permission to change claims.", 403)
    try:
        data = _json_body(request)
        claim_id, action = data.get("claim"), data.get("action")
        if isinstance(claim_id, bool) or not isinstance(claim_id, int):
            return _fail("The request was not understood. Refresh the page and try again.")
        if action == "status":
            c = claims.set_status(claim_id, data.get("status"))
            summary = f"{c.job.primary_contact.name}: {c.get_status_display()}."
        elif action == "follow_up":
            c = claims.set_follow_up(claim_id, data.get("date"), data.get("note"))
            summary = "Follow-up saved." if c.next_follow_up else "Follow-up cleared."
        elif action == "contact":
            if not user.has_perm("core.add_note"):
                return _fail("You don't have permission to add notes to jobs.", 403)
            c = claims.log_contact(claim_id, user, data.get("what"), data.get("next_date"), data.get("next_note"))
            summary = "Logged. The note is on the job."
        elif action == "amount":
            if not user.has_perm("core.add_claimamount"):
                return _fail("You don't have permission to add claim amounts.", 403)
            c, _ = claims.add_amount(claim_id, data.get("kind"), data.get("dollars"), data.get("note"), data.get("date"))
            summary = "Amount added."
        else:
            return _fail("The request was not understood. Refresh the page and try again.")
    except (claims.ClaimError, moves.MoveError) as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "summary": summary})
