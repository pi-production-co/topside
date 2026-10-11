"""
Visit list: visits grouped customer -> job -> visit, for sorting out who is
going where and which visits still need somebody.

Search narrows the visits themselves: every word must match something about the
visit (customer name, phone, address, job number, crew, sub, person, kind or
status), so "hayes install" shows only Hayes's installs. A customer only appears
when at least one of their visits survives.

Pure data layer (no HTML) so it can be unit-tested.
"""
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.utils import timezone

from .directory import digits, tokens_of
from .moves import _entry_days, actions_for_status
from .models import Job, ScheduleEntry
from . import weather
from .schedule import RAINABLE_STATUSES, UNASSIGNED_OK_KINDS, WEATHER_KINDS

PER_PAGE = 40
AUTO_OPEN_AT = 10
ACTIVE = ("planned", "confirmed", "in_progress")
WHENS = [("upcoming", "Upcoming"), ("past", "Past"), ("all", "All time")]
STATUS_FILTERS = [("active", "Active (not done or cancelled)"), ("done", "Done"), ("rained_out", "Rained out"), ("cancelled", "Cancelled"), ("all", "Every status")]
SORTS = [("soonest", "Soonest visit"), ("name", "Customer A-Z"), ("added", "Recently added")]


@dataclass
class VisitItem:
    id: int
    kind: str
    kind_key: str
    status: str
    status_key: str
    when: str
    day: str
    who: str
    unassigned: bool
    notes: str
    actions: list = field(default_factory=list)
    rain_day: str = ""       # ISO date a Rain out click applies to; empty when the visit can't be rained out
    rain_label: str = ""
    weather: str = ""        # forecast warning for that day (e.g. "60% rain"), empty when fine or unknown


@dataclass
class JobGroup:
    id: int
    number: str
    type_key: str
    type_label: str
    stage: str
    address: str
    heads_up: str = ""
    visits: list = field(default_factory=list)


@dataclass
class CustomerGroup:
    id: int
    name: str
    phone: str
    jobs: list = field(default_factory=list)
    visit_count: int = 0
    unassigned_count: int = 0
    next_when: str = ""
    expanded: bool = False
    _first: object = None
    _last: object = None
    _added: object = None


@dataclass
class VisitList:
    customers: list
    total_customers: int
    total_visits: int
    unassigned_total: int
    page: int
    pages: int
    q: str
    sort: str
    when: str
    status: str
    kind: str
    needs_assignment: bool
    all_open: bool


def _clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0")   # no %-I: Windows


def _span(start, end):
    s, e = timezone.localtime(start), timezone.localtime(end)
    head = f"{s:%a} {s.month}/{s.day}, {_clock(s)}"
    if s.date() == e.date():
        return f"{head} - {_clock(e)}"
    return f"{head} to {e:%a} {e.month}/{e.day}, {_clock(e)}"


def build_visit_list(q="", sort="soonest", when="upcoming", status="active", kind="", needs_assignment=False, page=1, per_page=PER_PAGE):
    sort = sort if sort in dict(SORTS) else "soonest"
    when = when if when in dict(WHENS) else "upcoming"
    status = status if status in dict(STATUS_FILTERS) else "active"
    kind_labels = dict(ScheduleEntry.Kind.choices)
    status_labels = dict(ScheduleEntry.Status.choices)
    type_labels = dict(Job.JobType.choices)
    kind = kind if kind in kind_labels else ""
    toks = tokens_of(q)
    now = timezone.now()

    qs = ScheduleEntry.objects.all()
    if when == "upcoming":
        qs = qs.filter(ends_at__gte=now)
    elif when == "past":
        qs = qs.filter(ends_at__lt=now)
    if status == "active":
        qs = qs.filter(status__in=ACTIVE)
    elif status != "all":
        qs = qs.filter(status=status)
    if kind:
        qs = qs.filter(kind=kind)
    rows = list(qs.order_by("starts_at").values(
        "id", "kind", "status", "starts_at", "ends_at", "notes", "created_at",
        "assigned_crew__name", "assigned_subcontractor__company",
        "job_id", "job__job_number", "job__job_type", "job__stage__label", "job__heads_up",
        "job__primary_contact_id", "job__primary_contact__name", "job__primary_contact__phone", "job__primary_contact__email",
        "job__site__address", "job__site__city", "job__site__zip_code",
    ))
    people = {}
    for r in ScheduleEntry.employees.through.objects.filter(scheduleentry_id__in=[r["id"] for r in rows]).values("scheduleentry_id", "employee__name"):
        people.setdefault(r["scheduleentry_id"], []).append(r["employee__name"])

    customers = {}
    unassigned_total = visit_total = 0
    risky = weather.risky_days()
    for r in rows:
        crew, sub, names = r["assigned_crew__name"] or "", r["assigned_subcontractor__company"] or "", sorted(people.get(r["id"], []))
        who_parts = [p for p in [crew, f"{sub} (sub)" if sub else "", ", ".join(names)] if p]
        unassigned = not who_parts and r["kind"] not in UNASSIGNED_OK_KINDS
        if needs_assignment and not unassigned:
            continue
        address = ", ".join(x for x in [r["job__site__address"], r["job__site__city"]] if x)
        if toks:
            text = " ".join([
                r["job__primary_contact__name"], r["job__primary_contact__email"], r["job__primary_contact__phone"],
                r["job__job_number"] or "", r["job__site__address"], r["job__site__city"], r["job__site__zip_code"],
                crew, sub, " ".join(names), kind_labels.get(r["kind"], ""), status_labels.get(r["status"], ""),
                "unassigned" if unassigned else "",
            ]).lower()
            phone_digits = digits(r["job__primary_contact__phone"])

            def found(t):
                if t in text:
                    return True
                d = digits(t)
                return len(d) >= 3 and d in phone_digits
            if not all(found(t) for t in toks):
                continue
        visit_total += 1
        unassigned_total += unassigned
        cid = r["job__primary_contact_id"]
        cust = customers.get(cid)
        if not cust:
            cust = customers[cid] = CustomerGroup(id=cid, name=r["job__primary_contact__name"], phone=r["job__primary_contact__phone"],
                                                  _first=r["starts_at"], _last=r["starts_at"], _added=r["created_at"])
        job = next((j for j in cust.jobs if j.id == r["job_id"]), None)
        if not job:
            job = JobGroup(id=r["job_id"], number=r["job__job_number"] or f"#{r['job_id']}", type_key=r["job__job_type"],
                           type_label=type_labels.get(r["job__job_type"], r["job__job_type"]), stage=r["job__stage__label"], address=address, heads_up=r["job__heads_up"])
            cust.jobs.append(job)
        rain_day = rain_label = wx = ""
        if r["kind"] in WEATHER_KINDS and r["status"] in RAINABLE_STATUSES:
            first, last = _entry_days(SimpleNamespace(starts_at=r["starts_at"], ends_at=r["ends_at"]))
            d = min(max(timezone.localdate(), first), last)      # a visit under way rains out today; a future one on its first day
            rain_day, rain_label = d.isoformat(), f"{d:%a} {d.month}/{d.day}"
            wx = risky.get(d, {}).get("text", "")
        job.visits.append(VisitItem(
            id=r["id"], kind=kind_labels.get(r["kind"], r["kind"]), kind_key=r["kind"], status=status_labels.get(r["status"], r["status"]),
            status_key=r["status"], when=_span(r["starts_at"], r["ends_at"]), day=timezone.localtime(r["starts_at"]).date().isoformat(),
            who=" + ".join(who_parts), unassigned=unassigned, notes=r["notes"],
            actions=actions_for_status(r["status"]), rain_day=rain_day, rain_label=rain_label, weather=wx,
        ))
        cust.visit_count += 1
        cust.unassigned_count += unassigned
        cust._first = min(cust._first, r["starts_at"])
        cust._last = max(cust._last, r["starts_at"])
        cust._added = max(cust._added, r["created_at"])

    out = list(customers.values())
    for c in out:
        c.jobs.sort(key=lambda j: j.visits[0].day)          # rows arrive oldest-first, so each job's visits already are
        c.next_when = _head(c._last if when == "past" else c._first)   # "next" going forward, "latest" looking back
    if sort == "name":
        out.sort(key=lambda c: c.name.lower())
    elif sort == "added":
        out.sort(key=lambda c: c._added, reverse=True)
    elif when == "past":
        out.sort(key=lambda c: c._last, reverse=True)       # most recent first when looking back
    else:
        out.sort(key=lambda c: c._first)

    total = len(out)
    pages = max((total + per_page - 1) // per_page, 1)
    page = min(max(int(page or 1), 1), pages)
    shown = out[(page - 1) * per_page: page * per_page]
    all_open = total <= AUTO_OPEN_AT
    for c in shown:
        c.expanded = all_open
    return VisitList(shown, total, visit_total, unassigned_total, page, pages, q or "", sort, when, status, kind, needs_assignment, all_open)


def _head(dt):
    s = timezone.localtime(dt)
    return f"{s:%a} {s.month}/{s.day}, {_clock(s)}"
