"""
Data layer for the lane-style schedule board.

Turns ScheduleEntry rows into lanes (one per person, crew, or subcontractor),
places each entry on a day grid, stacks overlapping bars, and flags real
time conflicts. Kept free of any HTML so it can be unit-tested.

Two lane modes:
  people - every crew member gets a lane; a crew entry shows in each member's lane
  crews  - one lane per crew; individuals only appear for entries with no crew
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from .models import Crew, Employee, ScheduleEntry, Subcontractor

PEOPLE = "people"
CREWS = "crews"
FIELD_ROLES = (
    Employee.Role.CREW_LEAD,
    Employee.Role.LABORER,
    Employee.Role.SALES,
    Employee.Role.PROJECT_MANAGER,
)
ROLE_ORDER = {r: i for i, r in enumerate(FIELD_ROLES)}

# Entries with no assignee are normal for these kinds (supplier-driven).
UNASSIGNED_OK_KINDS = {ScheduleEntry.Kind.DELIVERY}
# Statuses that don't occupy anyone's time.
NON_BLOCKING = {ScheduleEntry.Status.RAINED_OUT, ScheduleEntry.Status.CANCELLED}
PRIORITY_KINDS = {ScheduleEntry.Kind.EMERGENCY}     # r405: added on top of whatever the crew has that day: never a clash, shown first

# Weather-sensitive work: these are what a rain day affects.
WEATHER_KINDS = {
    ScheduleEntry.Kind.ESTIMATE,
    ScheduleEntry.Kind.INSPECTION,
    ScheduleEntry.Kind.TEAROFF,
    ScheduleEntry.Kind.INSTALL,
    ScheduleEntry.Kind.CLEANUP,
    ScheduleEntry.Kind.PUNCH_LIST,
    ScheduleEntry.Kind.PMP,
}
RAINABLE_STATUSES = {
    ScheduleEntry.Status.PLANNED,
    ScheduleEntry.Status.CONFIRMED,
    ScheduleEntry.Status.IN_PROGRESS,
}

GROUP_ATTENTION = "Needs assignment"
GROUP_DELIVERIES = "Deliveries"
GROUP_PEOPLE = "Crew & field staff"
GROUP_CREWS = "Crews"
GROUP_INDIVIDUALS = "Individuals"
GROUP_OTHER = "Other staff"
GROUP_SUBS = "Subcontractors"


def snap_to_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


@dataclass
class Bar:
    entry: ScheduleEntry
    col: int  # 1-based day column
    span: int
    row: int = 0
    first: date = None  # true first / last local day of the visit (may lie outside the range)
    last: date = None
    starts_before: bool = False  # continues from before the visible range
    ends_after: bool = False  # continues past the visible range
    conflict: bool = False

    @property
    def start_local(self):
        return timezone.localtime(self.entry.starts_at)

    @property
    def end_local(self):
        return timezone.localtime(self.entry.ends_at)

    @property
    def rainable(self):
        return self.entry.kind in WEATHER_KINDS and self.entry.status in RAINABLE_STATUSES

    @property
    def time_label(self):
        s, e = self.start_local, self.end_local
        # Avoid %-I: it is Linux-only and crashes on Windows.
        fmt = lambda d: d.strftime("%I:%M%p").lstrip("0").lower().replace(":00", "")  # noqa: E731
        if s.date() == e.date():
            return f"{fmt(s)}-{fmt(e)}"
        return f"{s:%a} {fmt(s)} - {e:%a} {fmt(e)}"


    @property
    def tooltip(self):
        e = self.entry
        site = e.job.site
        who = []
        if e.assigned_crew_id:
            who.append(f"Crew: {e.assigned_crew.name}")
        if e.assigned_subcontractor_id:
            who.append(f"Sub: {e.assigned_subcontractor.company}")
        people = [p.name for p in e.employees.all()]
        if people:
            who.append("People: " + ", ".join(people))
        lines = [
            f"{e.get_kind_display()} - {e.job.job_number}",
            *([f"HEADS-UP: {e.job.heads_up}"] if e.job.heads_up else []),
            str(site),
            self.time_label,
            f"Status: {e.get_status_display()}",
            *who,
        ]
        if e.notes:
            lines.append(f"Notes: {e.notes[:140]}")
        return "\n".join(lines)


@dataclass
class Lane:
    key: str
    label: str
    group: str
    kind: str  # person | crew | sub | deliveries | attention
    sublabel: str = ""
    add_params: dict = field(default_factory=dict)
    bars: list = field(default_factory=list)
    rows: int = 1
    conflicts: int = 0

    @property
    def checks_conflicts(self):
        return self.kind in ("person", "crew", "sub")


@dataclass
class Board:
    start: date
    days: list
    lanes: list
    mode: str
    conflict_pairs: int = 0
    entry_count: int = 0
    choices: list = field(default_factory=list)  # every lane that could be shown: (key, label, group)
    shown: list = field(default_factory=list)    # the lane keys picked, empty = everyone
    hidden: int = 0

    @property
    def end(self):
        return self.days[-1]["date"]

    @property
    def ndays(self):
        return len(self.days)


def _overlap(a: ScheduleEntry, b: ScheduleEntry) -> bool:
    return a.starts_at < b.ends_at and a.ends_at > b.starts_at


def _day_span(entry: ScheduleEntry):
    """First and last local calendar day an entry touches."""
    s = timezone.localtime(entry.starts_at)
    e = timezone.localtime(entry.ends_at)
    first = s.date()
    last = (e - timedelta(microseconds=1)).date()  # ending exactly at midnight stays on the prior day
    return first, max(first, last)


def _person_sort(emp: Employee):
    return (ROLE_ORDER.get(emp.role, 99), emp.name.lower())


def build_board(start: date, days: int = 7, mode: str = PEOPLE, only=None) -> Board:
    """`only` is an optional set of lane keys to show (see pickable_lanes); lanes that need attention are always kept."""
    mode = mode if mode in (PEOPLE, CREWS) else PEOPLE
    start = snap_to_monday(start)
    end = start + timedelta(days=days)
    tz = timezone.get_current_timezone()
    range_start = timezone.make_aware(datetime.combine(start, time.min), tz)
    range_end = timezone.make_aware(datetime.combine(end, time.min), tz)
    today = timezone.localdate()

    day_headers = [
        {
            "date": start + timedelta(days=i),
            "col": i + 1,
            "is_today": (start + timedelta(days=i)) == today,
            "is_weekend": (start + timedelta(days=i)).weekday() >= 5,
        }
        for i in range(days)
    ]

    entries = list(
        ScheduleEntry.objects.filter(starts_at__lt=range_end, ends_at__gt=range_start)
        .exclude(status=ScheduleEntry.Status.CANCELLED)
        .select_related("job__site", "assigned_crew__lead", "assigned_subcontractor")
        .prefetch_related("employees", "assigned_crew__members")
        .order_by("starts_at")
    )

    # ---- lane registry -----------------------------------------------------
    lanes: dict[str, Lane] = {}

    def person_lane(emp: Employee) -> Lane:
        key = f"emp:{emp.pk}"
        if key not in lanes:
            in_field = emp.role in FIELD_ROLES
            lanes[key] = Lane(
                key=key,
                label=emp.name,
                sublabel=emp.get_role_display(),
                group=(GROUP_PEOPLE if mode == PEOPLE else GROUP_INDIVIDUALS) if in_field else GROUP_OTHER,
                kind="person",
                add_params={"employees": emp.pk},
            )
        return lanes[key]

    def crew_lane(crew: Crew) -> Lane:
        key = f"crew:{crew.pk}"
        if key not in lanes:
            lead = crew.lead.name if crew.lead_id else ""
            lanes[key] = Lane(
                key=key,
                label=crew.name,
                sublabel=f"Lead: {lead}" if lead else "Crew",
                group=GROUP_CREWS,
                kind="crew",
                add_params={"assigned_crew": crew.pk},
            )
        return lanes[key]

    def sub_lane(sub: Subcontractor) -> Lane:
        key = f"sub:{sub.pk}"
        if key not in lanes:
            lanes[key] = Lane(
                key=key,
                label=sub.company,
                sublabel=sub.trade or "Subcontractor",
                group=GROUP_SUBS,
                kind="sub",
                add_params={"assigned_subcontractor": sub.pk},
            )
        return lanes[key]

    special = {
        "attention": Lane("attention", "Needs assignment", GROUP_ATTENTION, "attention", "No crew, sub, or person yet"),
        "deliveries": Lane("deliveries", "Material deliveries", GROUP_DELIVERIES, "deliveries", "Supplier-driven"),
    }

    # Empty lanes should still show, so a dispatcher can see who is free.
    if mode == PEOPLE:
        for emp in Employee.objects.filter(active=True, role__in=FIELD_ROLES):
            person_lane(emp)
    else:
        for crew in Crew.objects.filter(active=True).select_related("lead"):
            crew_lane(crew)
    for sub in Subcontractor.objects.filter(active=True):
        sub_lane(sub)

    def roster(entry: ScheduleEntry):
        """Who actually works this entry: individual overrides win over the crew roster."""
        people = list(entry.employees.all())
        if people:
            return people
        crew = entry.assigned_crew
        if crew:
            members = sorted(crew.members.all(), key=lambda m: m.name.lower())   # r369: by name, the same on every database
            if crew.lead_id and crew.lead not in members:
                members.append(crew.lead)
            return members
        return []

    def lanes_for(entry: ScheduleEntry):
        out = []
        if mode == PEOPLE:
            people = roster(entry)
            if people:
                out += [person_lane(p) for p in people]
            elif entry.assigned_crew_id:
                out.append(crew_lane(entry.assigned_crew))  # crew with no roster entered yet
        else:
            if entry.assigned_crew_id:
                out.append(crew_lane(entry.assigned_crew))
            else:
                out += [person_lane(p) for p in entry.employees.all()]
        if entry.assigned_subcontractor_id:
            out.append(sub_lane(entry.assigned_subcontractor))
        if not out:
            out.append(special["deliveries"] if entry.kind in UNASSIGNED_OK_KINDS else special["attention"])
        return out

    # ---- place entries -----------------------------------------------------
    placed = 0
    for entry in entries:
        first, last = _day_span(entry)
        c0 = max((first - start).days, 0)
        c1 = min((last - start).days, days - 1)
        if c1 < c0:
            continue
        placed += 1
        for lane in lanes_for(entry):
            lane.bars.append(
                Bar(
                    entry=entry,
                    col=c0 + 1,
                    span=c1 - c0 + 1,
                    first=first,
                    last=last,
                    starts_before=first < start,
                    ends_after=last >= end,
                )
            )
            lanes.setdefault(lane.key, lane)
    for key, lane in special.items():
        if lane.bars:
            lanes[key] = lane

    # ---- the "who to show" filter -------------------------------------------
    choices = [(l.key, l.label, l.group) for l in lanes.values() if l.kind in ("person", "crew", "sub")]
    wanted = {k for k in (only or ()) if k in lanes and lanes[k].kind in ("person", "crew", "sub")}
    hidden = 0
    if wanted:
        for key in [k for k, l in lanes.items() if l.kind in ("person", "crew", "sub") and k not in wanted]:
            del lanes[key]
            hidden += 1
        placed = len({id(b.entry) for l in lanes.values() for b in l.bars})

    # ---- stack overlapping bars into sub-rows; flag time conflicts -----------
    pairs = set()
    for lane in lanes.values():
        lane.bars.sort(key=lambda b: (b.col, b.entry.kind not in PRIORITY_KINDS, -b.span, b.entry.starts_at))
        row_ends: list[int] = []
        for bar in lane.bars:
            for r, last_col in enumerate(row_ends):
                if last_col < bar.col:
                    bar.row = r
                    row_ends[r] = bar.col + bar.span - 1
                    break
            else:
                bar.row = len(row_ends)
                row_ends.append(bar.col + bar.span - 1)
        lane.rows = max(len(row_ends), 1)

        if lane.checks_conflicts:
            live = [b for b in lane.bars if b.entry.status not in NON_BLOCKING and b.entry.kind not in PRIORITY_KINDS]
            for i, a in enumerate(live):
                for b in live[i + 1:]:
                    if _overlap(a.entry, b.entry):
                        a.conflict = b.conflict = True
                        pairs.add(frozenset((a.entry.pk, b.entry.pk)))
            lane.conflicts = sum(1 for b in live if b.conflict)

    # ---- order lanes -------------------------------------------------------
    group_order = {
        GROUP_ATTENTION: 0,
        GROUP_DELIVERIES: 1,
        GROUP_PEOPLE: 2,
        GROUP_CREWS: 2,
        GROUP_INDIVIDUALS: 3,
        GROUP_OTHER: 4,
        GROUP_SUBS: 5,
    }
    emp_ids = [int(k.split(":")[1]) for k in lanes if k.startswith("emp:")]
    emps = {e.pk: e for e in Employee.objects.filter(pk__in=emp_ids)}

    def lane_sort(lane: Lane):
        if lane.key.startswith("emp:"):
            return (group_order[lane.group], _person_sort(emps[int(lane.key.split(":")[1])]))
        return (group_order[lane.group], (0, lane.label.lower()))

    ordered = sorted(lanes.values(), key=lane_sort)
    choices.sort(key=lambda c: (group_order[c[2]], c[1].lower()))
    return Board(start=start, days=day_headers, lanes=ordered, mode=mode, conflict_pairs=len(pairs), entry_count=placed,
                 choices=choices, shown=sorted(wanted), hidden=hidden)
