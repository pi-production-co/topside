"""The two addresses behind the help button (rules in core/assistant.py). Plain JSON, for signed-in staff only."""
import json

from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import assistant
from .roles import may_hcp_import


def _staff(request):
    u = request.user
    return u.is_authenticated and u.is_staff and u.is_active


@never_cache
def status(request):
    """Whether to show the button at all, and the token the page needs to ask. Anyone not signed in gets a plain 403, so the button never appears on the login page."""
    if not _staff(request):
        return JsonResponse({"on": False}, status=403)
    return JsonResponse({"on": assistant.enabled(), "csrf": get_token(request)})


@never_cache
@require_POST
def ask(request):
    if not _staff(request):
        return JsonResponse({"error": "Please sign in."}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "That did not come through. Please try again."}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "That did not come through. Please try again."}, status=400)
    try:
        return JsonResponse(assistant.ask(request, data.get("question"), data.get("history")))
    except assistant.AssistantError as exc:
        out = {"error": str(exc)}
        if exc.detail and may_hcp_import(request.user):            # the owner sees the technical reason (a staff member just sees the friendly sentence)
            out["detail"] = exc.detail
        return JsonResponse(out)
