"""
Customer directory: customers as parents, their jobs as children, upcoming
visits listed under each job. One search box finds a customer by name, phone
(any formatting), email, street address, zip, job number or claim number.

Pure data layer (no HTML) so it can be unit-tested. It reads everything with a
handful of queries and does the matching in Python: plenty fast for the few
thousand customers one roofing company has, and it behaves the same on any database.
"""
import re  # a frozen copy of the pre-r146 Customers search, kept only so a test can prove the faster one gives identical answers
from dataclasses import dataclass, field

from django.utils import timezone

from core.models import Building, Contact, InsuranceClaim, Job, Property, ScheduleEntry

CLOSED_STAGE_KEYS = {"paid", "warranty", "lost"}
SKIP_VISIT_STATUSES = ("cancelled", "rained_out", "done")
PER_PAGE = 40
AUTO_OPEN_AT = 10          # when a search leaves this many results or fewer, open them all
MAX_VISITS_PER_JOB = 3
SORTS = [("recent", "Recent activity"), ("name", "Name A-Z")]

_DIGITS = re.compile(r"\D+")


def digits(text):
    return _DIGITS.sub("", text or "")


def tokens_of(q):
    return [t for t in (q or "").lower().split() if t]


@dataclass
class VisitRow:
    kind: str
    when: str
    day: str          # ISO date, for linking to the schedule board
    status: str


@dataclass
class JobRow:
    id: int
    number: str
    type_key: str
    type_label: str
    stage: str
    stage_key: str
    address: str
    rep: str
    value_cents: int
    visits: list = field(default_factory=list)
    hit: bool = False
    name: str = ""
    is_open: bool = True
    building: str = ""
    site_id: int = 0


@dataclass
class AddressGroup:
    address: str
    buildings: list = field(default_factory=list)          # [(building name, [JobRow])]
    loose: list = field(default_factory=list)              # jobs at this address with no building picked


@dataclass
class CustomerRow:
    id: int
    name: str
    phone: str
    email: str
    jobs: list = field(default_factory=list)
    empty_properties: list = field(default_factory=list)   # addresses with no job yet
    groups: list = field(default_factory=list)             # address > building > jobs; filled only when a job has a building
    open_count: int = 0
    next_visit: str = ""
    child_hit: bool = False      # the search matched a job/address/claim, not just the name
    expanded: bool = False
    _activity: object = None
    _score: int = 0
    _has_upcoming: bool = False


@dataclass
class Directory:
    customers: list
    total: int
    page: int
    pages: int
    q: str
    sort: str
    open_only: bool
    upcoming_only: bool
    all_open: bool


def _address(p):
    return ", ".join(x for x in [p["address"], p["city"]] if x)


def _group_by_building(job_rows, prop_by_id):
    """Jobs grouped under their address, then their building. Jobs with no building sit directly under the address."""
    order, by_site = [], {}
    for r in job_rows:
        if r.site_id not in by_site:
            p = prop_by_id.get(r.site_id)
            by_site[r.site_id] = AddressGroup(address=_address(p) if p else "No address")
            order.append(r.site_id)
        g = by_site[r.site_id]
        if not r.building:
            g.loose.append(r)
            continue
        for name, kids in g.buildings:
            if name == r.building:
                kids.append(r)
                break
        else:
            g.buildings.append((r.building, [r]))
    for g in by_site.values():
        g.buildings.sort(key=lambda b: b[0].lower())
    return [by_site[k] for k in order]


def _when(dt):
    local = timezone.localtime(dt)
    t = local.strftime("%I:%M %p").lstrip("0")   # no %-I: Windows
    return f"{local:%a} {local.month}/{local.day}, {t}"


def build_directory(q="", sort="recent", open_only=False, upcoming_only=False, page=1, per_page=PER_PAGE):
    sort = sort if sort in dict(SORTS) else "recent"
    toks = tokens_of(q)
    now = timezone.now()

    contacts = list(Contact.objects.values("id", "name", "phone", "email", "hcp_id", "created_at").order_by("id"))   # r369: id order, like core/directory.py (PostgreSQL has no default order)
    props = {}
    for p in Property.objects.values("id", "contact_id", "address", "city", "zip_code"):
        props.setdefault(p["contact_id"], []).append(p)
    buildings = {b["id"]: b["name"] for b in Building.objects.values("id", "name")}
    claims = {c["job_id"]: c for c in InsuranceClaim.objects.values("job_id", "claim_number", "carrier")}
    visits = {}
    upcoming = ScheduleEntry.objects.filter(ends_at__gte=now).exclude(status__in=SKIP_VISIT_STATUSES).order_by("starts_at")
    for v in upcoming.values("job_id", "kind", "starts_at", "status"):
        visits.setdefault(v["job_id"], []).append(v)
    kind_labels = dict(ScheduleEntry._meta.get_field("kind").choices)
    status_labels = dict(ScheduleEntry._meta.get_field("status").choices)

    jobs_by_contact = {}
    job_qs = Job.objects.values(
        "id", "job_number", "name", "primary_contact_id", "site_id", "building_id", "job_type", "stage__label", "stage__key",
        "sales_rep__name", "contract_total_cents", "created_at",
    ).order_by("-created_at")
    prop_by_id = {p["id"]: p for plist in props.values() for p in plist}
    type_labels = dict(Job.JobType.choices)
    for j in job_qs:
        jobs_by_contact.setdefault(j["primary_contact_id"], []).append(j)

    rows = []
    for c in contacts:
        cj = jobs_by_contact.get(c["id"], [])
        cp = props.get(c["id"], [])
        # --- search -------------------------------------------------------
        child_hit = False
        job_hits = {}
        score = 0
        if toks:
            top = " ".join([c["name"], c["email"], c["hcp_id"], c["phone"]]).lower()
            phone_digits = digits(c["phone"])
            hay_parts = [top]
            for p in cp:
                hay_parts.append(" ".join([p["address"], p["city"], p["zip_code"]]).lower())
            job_hay = {}
            for j in cj:
                site = prop_by_id.get(j["site_id"], {})
                cl = claims.get(j["id"], {})
                job_hay[j["id"]] = " ".join([
                    j["job_number"] or "", j["name"] or "", site.get("address", ""), site.get("city", ""), site.get("zip_code", ""),
                    cl.get("claim_number", ""), cl.get("carrier", ""), buildings.get(j["building_id"], ""),
                ]).lower()
                hay_parts.append(job_hay[j["id"]])
            hay = " | ".join(hay_parts)

            def found(token):
                if token in hay:
                    return True
                d = digits(token)
                return len(d) >= 3 and d in phone_digits

            if not all(found(t) for t in toks):
                continue
            for j in cj:
                if any(t in job_hay[j["id"]] for t in toks):
                    job_hits[j["id"]] = True
            addr_hit = any(any(t in " ".join([p["address"], p["city"], p["zip_code"]]).lower() for t in toks) for p in cp)
            child_hit = bool(job_hits) or addr_hit
            name = c["name"].lower()
            if any((j["job_number"] or "").lower() == t for j in cj for t in toks):
                score = 3
            elif name == " ".join(toks):
                score = 3
            elif name.startswith(toks[0]):
                score = 2
            elif any(t in name for t in toks):
                score = 1
        # --- children -----------------------------------------------------
        job_rows = []
        activity = c["created_at"]
        has_upcoming = False
        next_dt = None
        for j in cj:
            site = prop_by_id.get(j["site_id"], {})
            row = JobRow(
                id=j["id"], number=j["job_number"] or f"#{j['id']}", type_key=j["job_type"],
                type_label=type_labels.get(j["job_type"], j["job_type"]), stage=j["stage__label"], stage_key=j["stage__key"],
                address=_address(site) if site else "", rep=j["sales_rep__name"] or "", value_cents=j["contract_total_cents"] or 0,
                hit=j["id"] in job_hits, is_open=j["stage__key"] not in CLOSED_STAGE_KEYS,
                building=buildings.get(j["building_id"], ""), site_id=j["site_id"], name=j["name"] or "",
            )
            for v in visits.get(j["id"], [])[:MAX_VISITS_PER_JOB]:
                row.visits.append(VisitRow(
                    kind=kind_labels.get(v["kind"], v["kind"]), when=_when(v["starts_at"]),
                    day=timezone.localtime(v["starts_at"]).date().isoformat(), status=status_labels.get(v["status"], v["status"]),
                ))
            if visits.get(j["id"]):
                has_upcoming = True
                first = visits[j["id"]][0]["starts_at"]
                next_dt = first if next_dt is None or first < next_dt else next_dt
            job_rows.append(row)
            if j["created_at"] > activity:
                activity = j["created_at"]
        open_count = sum(1 for r in job_rows if r.is_open)
        if open_only and not open_count:
            continue
        if upcoming_only and not has_upcoming:
            continue
        used_sites = {j["site_id"] for j in cj}
        empty = [_address(p) for p in cp if p["id"] not in used_sites]
        groups = _group_by_building(job_rows, prop_by_id) if any(r.building for r in job_rows) else []
        rows.append(CustomerRow(
            groups=groups, id=c["id"], name=c["name"], phone=c["phone"], email=c["email"], jobs=job_rows, empty_properties=empty,
            open_count=open_count, next_visit=_when(next_dt) if next_dt else "", child_hit=child_hit,
            _activity=activity, _score=score, _has_upcoming=has_upcoming,
        ))

    if sort == "name" and not toks:
        rows.sort(key=lambda r: r.name.lower())
    else:
        rows.sort(key=lambda r: r._activity, reverse=True)
        if toks:
            rows.sort(key=lambda r: r._score, reverse=True)   # stable: best matches first, recent first within a tier

    total = len(rows)
    pages = max((total + per_page - 1) // per_page, 1)
    page = min(max(int(page or 1), 1), pages)
    shown = rows[(page - 1) * per_page: page * per_page]
    all_open = bool(toks) and total <= AUTO_OPEN_AT
    for r in shown:
        r.expanded = all_open or (bool(toks) and r.child_hit)
    return Directory(shown, total, page, pages, q or "", sort, open_only, upcoming_only, all_open)
