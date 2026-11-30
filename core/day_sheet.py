"""
The crew day sheet: everything a crew needs for one day on paper, one page per crew.
Times, customer, address, phone, gate codes and notes. Never prices or costs.
Pure data layer (no HTML) so it can be unit-tested.
"""
from django.utils import timezone

from .models import ScheduleEntry
from .myday import _day_bounds


def _clock(dt):
    return timezone.localtime(dt).strftime("%I:%M %p").lstrip("0")        # no %-I: Windows


def _people(entry):
    named = list(entry.employees.all())
    if named:
        return named
    crew = entry.assigned_crew
    if not crew:
        return []
    people = sorted(crew.members.all(), key=lambda m: m.name.lower())      # r369: by name, the same on every database
    if crew.lead and crew.lead.pk not in {p.pk for p in people}:
        people.insert(0, crew.lead)
    return people


def _visit(e):
    job, site, c = e.job, e.job.site, e.job.primary_contact
    where = ", ".join(x for x in (site.address, site.city, site.state, site.zip_code) if x)
    return {
        "id": e.pk, "time": f"{_clock(e.starts_at)} - {_clock(e.ends_at)}", "kind": e.get_kind_display(),
        "status": e.status, "status_label": e.get_status_display(), "flag": e.status in (e.Status.RAINED_OUT,),
        "job": job.job_number or "", "customer": c.name, "phone": c.phone, "address": where,
        "heads_up": job.heads_up, "site_notes": (site.notes or "").strip(), "visit_notes": (e.notes or "").strip(),
        "named": sorted(p.name for p in e.employees.all()),
        "multi_day": timezone.localtime(e.ends_at).date() != timezone.localtime(e.starts_at).date(),
        "ends_on": f"{timezone.localtime(e.ends_at):%a %b} {timezone.localtime(e.ends_at).day}",
    }


def build(day):
    """Groups of visits for `day`: each crew, then each subcontractor, then anything nobody is assigned to."""
    lo, hi = _day_bounds(day)
    entries = (
        ScheduleEntry.objects.filter(starts_at__lt=hi, ends_at__gt=lo)
        .exclude(status=ScheduleEntry.Status.CANCELLED)
        .select_related("job__primary_contact", "job__site", "assigned_crew__lead", "assigned_subcontractor")
        .prefetch_related("employees", "assigned_crew__members")
        .order_by("starts_at", "pk")
    )
    groups = {}
    for e in entries:
        if e.assigned_crew_id:
            key, order, title, kind = ("crew", e.assigned_crew_id), (0, e.assigned_crew.name.lower()), e.assigned_crew.name, "crew"
        elif e.assigned_subcontractor_id:
            key, order, title, kind = ("sub", e.assigned_subcontractor_id), (1, e.assigned_subcontractor.company.lower()), e.assigned_subcontractor.company, "sub"
        else:
            key, order, title, kind = ("none", 0), (2, ""), "Not assigned to anyone yet", "none"
        g = groups.setdefault(key, {"title": title, "kind": kind, "order": order, "visits": [], "people": {}, "phone": ""})
        g["visits"].append(_visit(e))
        if kind == "crew":
            for p in _people(e):
                g["people"][p.pk] = {"name": p.name, "phone": p.phone}
        if kind == "sub":
            s = e.assigned_subcontractor
            g["phone"] = s.phone
            g["people"] = {0: {"name": s.contact_name or s.company, "phone": s.phone}}
    out = sorted(groups.values(), key=lambda g: g["order"])
    for g in out:
        g["people"] = sorted(g["people"].values(), key=lambda p: p["name"])
    return {"day": day, "groups": out, "visit_count": sum(len(g["visits"]) for g in out)}
