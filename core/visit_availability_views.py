"""r398: the availability calendar on the Add schedule entry form (data in core/visit_availability.py)."""
from django.http import JsonResponse

from . import visit_availability as va


def availability(request):
    """GET ?day=YYYY-MM-DD&kind=estimate&exclude=12&picked=emp:3,crew:2 -> the week's bookings for the people who can be picked."""
    u = request.user
    if not (u.has_perm("core.add_scheduleentry") or u.has_perm("core.change_scheduleentry")):
        return JsonResponse({"error": "Not allowed."}, status=403)
    day = va.parse_day(request.GET.get("day"))
    exclude = request.GET.get("exclude")
    exclude = int(exclude) if exclude and exclude.isdigit() else None
    picked = [p for p in (request.GET.get("picked") or "").split(",") if p.count(":") == 1 and p.split(":")[1].isdigit()][:50]
    return JsonResponse(va.week(day, request.GET.get("kind", ""), exclude_id=exclude, picked=picked))
