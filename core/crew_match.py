"""
Match visits to crews.

A visit can name individual people ("Miguel and Cody") or a crew. When the people on a visit are all members of one of your
crews (and there are at least two of them), it is clearer to show the visit under that crew. This finds those visits and,
on request, sets their crew:
  * exact  - the people are the whole crew (members plus lead): the crew is set and the individual names are cleared, because
             the crew already means "all of them";
  * partial - the people are some of the crew: the crew is set and the names are kept (named people override the crew roster,
             so the visit still belongs to just those people).
If more than one crew could take a visit, it is left alone and listed so a person can decide.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/crew_views.py.
"""
from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from .models import Crew, ScheduleEntry

SCOPES = {"upcoming": "Upcoming visits only", "all": "All visits, including past ones"}
MIN_PEOPLE = 2


def rosters():
    """{crew id: (crew, set of employee ids)} for active crews with at least two people."""
    out = {}
    for crew in Crew.objects.filter(active=True).select_related("lead").prefetch_related("members"):
        ids = {m.pk for m in crew.members.all()}
        if crew.lead_id:
            ids.add(crew.lead_id)
        if len(ids) >= MIN_PEOPLE:
            out[crew.pk] = (crew, ids)
    return out


def classify(people, book):
    """What to do with a visit that names `people` (a set of employee ids): ("exact", crew id), ("partial", crew id),
    ("ambiguous", [crew names]) or None when it should be left alone."""
    if len(people) < MIN_PEOPLE:
        return None
    fits = [(cid, ids) for cid, (_, ids) in book.items() if people <= ids]
    if not fits:
        return None
    same = [cid for cid, ids in fits if ids == people]
    if len(same) == 1:
        return ("exact", same[0])
    if len(same) > 1:
        return ("ambiguous", sorted(book[c][0].name for c in same))
    smallest = min(len(ids) for _, ids in fits)
    best = [cid for cid, ids in fits if len(ids) == smallest]
    if len(best) == 1:
        return ("partial", best[0])
    return ("ambiguous", sorted(book[c][0].name for c in best))


def find(scope="upcoming", now=None):
    """Returns {"exact": {crew id: [visit ids]}, "partial": {...}, "ambiguous": [(visit, [crew names])], "examined": n, "crews": {id: crew}}."""
    now = now or timezone.now()
    scope = scope if scope in SCOPES else "upcoming"
    book = rosters()
    visits = ScheduleEntry.objects.filter(assigned_crew__isnull=True, employees__isnull=False).distinct().select_related("job__primary_contact")
    if scope == "upcoming":
        visits = visits.filter(starts_at__gte=now)
    visits = list(visits.prefetch_related("employees"))
    exact, partial, ambiguous = defaultdict(list), defaultdict(list), []
    for v in visits:
        people = {e.pk for e in v.employees.all()}
        verdict = classify(people, book)
        if verdict is None:
            continue
        kind, target = verdict
        if kind == "exact":
            exact[target].append(v.pk)
        elif kind == "partial":
            partial[target].append(v.pk)
        else:
            ambiguous.append((v, target))
    return {"exact": dict(exact), "partial": dict(partial), "ambiguous": ambiguous, "examined": len(visits),
            "crews": {cid: crew for cid, (crew, _) in book.items()}, "scope": scope, "crew_count": len(book)}


def apply(scope="upcoming", now=None):
    """Set the crew on every matching visit. Returns {"exact": n, "partial": n}."""
    found = find(scope, now)
    through = ScheduleEntry.employees.through
    done = {"exact": 0, "partial": 0}
    with transaction.atomic():
        for kind in ("exact", "partial"):
            for crew_id, ids in found[kind].items():
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    n = ScheduleEntry.objects.filter(pk__in=chunk, assigned_crew__isnull=True).update(assigned_crew_id=crew_id)
                    done[kind] += n
                    if kind == "exact" and n:
                        through.objects.filter(scheduleentry_id__in=chunk).delete()
    return done


def auto_match(visit_id):
    """Match one brand-new visit to a crew (used when a visit is added). Returns "exact", "partial" or "" (left alone)."""
    from . import branding
    if not branding.current().auto_crew_match:
        return ""
    visit = ScheduleEntry.objects.filter(pk=visit_id, assigned_crew__isnull=True, assigned_subcontractor__isnull=True).first()
    if visit is None:
        return ""
    people = set(visit.employees.values_list("pk", flat=True))
    if len(people) < MIN_PEOPLE:
        return ""
    verdict = classify(people, rosters())
    if verdict is None or verdict[0] == "ambiguous":
        return ""
    kind, crew_id = verdict
    with transaction.atomic():
        ScheduleEntry.objects.filter(pk=visit_id, assigned_crew__isnull=True).update(assigned_crew_id=crew_id)
        if kind == "exact":
            ScheduleEntry.employees.through.objects.filter(scheduleentry_id=visit_id).delete()
    return kind
