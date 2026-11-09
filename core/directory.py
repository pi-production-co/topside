"""
Customer directory: customers as parents, their jobs as children, upcoming
visits listed under each job. One search box finds a customer by name, phone
(any formatting), email, street address, zip, job number or claim number.

Pure data layer (no HTML) so it can be unit-tested. It reads everything with a
handful of queries and does the matching in Python: plenty fast for the few
thousand customers one roofing company has, and it behaves the same on any database.
"""
import re
from dataclasses import dataclass, field

from django.utils import timezone

from .models import Building, Contact, InsuranceClaim, Job, Property, ScheduleEntry

CLOSED_STAGE_KEYS = {"paid", "warranty", "lost", "closed_out"}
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


def _chunks(ids, size=5000):
    ids = list(ids)
    for k in range(0, len(ids), size):
        yield ids[k:k + size]


def _matching_contacts(toks):
    """Ids of customers where every search word is found somewhere: in their own details, an address of theirs, or a job
    (number, the job's address, claim number or carrier, building). Done in the database, so it never reads the whole list."""
    from django.db.models import Q

    result = None
    phones = None
    for t in toks:
        found = set()
        found.update(Contact.objects.filter(
            Q(name__icontains=t) | Q(email__icontains=t) | Q(hcp_id__icontains=t) | Q(phone__icontains=t)).values_list("id", flat=True))
        found.update(Property.objects.filter(
            Q(address__icontains=t) | Q(city__icontains=t) | Q(zip_code__icontains=t)).values_list("contact_id", flat=True))
        sites = Property.objects.filter(Q(address__icontains=t) | Q(city__icontains=t) | Q(zip_code__icontains=t)).values("pk")
        found.update(Job.objects.filter(
            Q(job_number__icontains=t) | Q(name__icontains=t) | Q(building__name__icontains=t) | Q(site_id__in=sites)).values_list("primary_contact_id", flat=True))
        found.update(InsuranceClaim.objects.filter(
            Q(claim_number__icontains=t) | Q(carrier__icontains=t)).values_list("job__primary_contact_id", flat=True))
        d = digits(t)
        if len(d) >= 3:                       # phone numbers match in any formatting, so compare digits only
            if phones is None:
                phones = [(pk, digits(ph)) for pk, ph in Contact.objects.exclude(phone="").values_list("id", "phone")]
            found.update(pk for pk, ph in phones if d in ph)
        result = found if result is None else result & found
        if not result:
            break
    return result or set()


def build_directory(q="", sort="recent", open_only=False, upcoming_only=False, page=1, per_page=PER_PAGE):
    sort = sort if sort in dict(SORTS) else "recent"
    toks = tokens_of(q)
    now = timezone.now()

    # ---- step 1: light pass over every matching customer (names, job numbers, dates) to filter, rank and count ----------
    wanted = _matching_contacts(toks) if toks else None
    contacts = []
    if wanted is None:
        contacts = list(Contact.objects.filter(back_to_prospect_at__isnull=True).order_by("id").values_list("id", "name", "created_at"))   # moved-back prospects show up in a search only
    else:
        for part in _chunks(sorted(wanted)):
            contacts.extend(Contact.objects.filter(id__in=part).order_by("id").values_list("id", "name", "created_at"))
    jobs_light = {}
    job_rows_light = []
    if wanted is None:
        job_rows_light = list(Job.objects.values_list("id", "primary_contact_id", "job_number", "created_at", "stage__key"))
    else:
        for part in _chunks(sorted(wanted)):
            job_rows_light.extend(Job.objects.filter(primary_contact_id__in=part).values_list("id", "primary_contact_id", "job_number", "created_at", "stage__key"))
    for jid, cid, number, created, stage_key in job_rows_light:
        jobs_light.setdefault(cid, []).append((jid, number, created, stage_key))
    upcoming_jobs = set()
    if upcoming_only:
        upcoming_jobs = set(ScheduleEntry.objects.filter(ends_at__gte=now).exclude(status__in=SKIP_VISIT_STATUSES).values_list("job_id", flat=True))

    ranked = []
    joined = " ".join(toks)
    for cid, name, created in contacts:
        cj = jobs_light.get(cid, [])
        if open_only and not any(sk not in CLOSED_STAGE_KEYS for _, _, _, sk in cj):
            continue
        if upcoming_only and not any(jid in upcoming_jobs for jid, _, _, _ in cj):
            continue
        score = 0
        if toks:
            lname = name.lower()
            if any((number or "").lower() == t for _, number, _, _ in cj for t in toks):
                score = 3
            elif lname == joined:
                score = 3
            elif lname.startswith(toks[0]):
                score = 2
            elif any(t in lname for t in toks):
                score = 1
        activity = max([created] + [c for _, _, c, _ in cj])
        ranked.append((cid, name, activity, score))

    if sort == "name" and not toks:
        ranked.sort(key=lambda r: r[1].lower())
    else:
        ranked.sort(key=lambda r: r[2], reverse=True)
        if toks:
            ranked.sort(key=lambda r: r[3], reverse=True)   # stable: best matches first, recent first within a tier

    total = len(ranked)
    pages = max((total + per_page - 1) // per_page, 1)
    page = min(max(int(page or 1), 1), pages)
    shown_ids = [r[0] for r in ranked[(page - 1) * per_page: page * per_page]]
    meta = {r[0]: r for r in ranked}

    # ---- step 2: full details, only for the customers on this page -----------------------------------------------------
    contacts_full = {c["id"]: c for c in Contact.objects.filter(id__in=shown_ids).values("id", "name", "phone", "email", "hcp_id", "created_at")}
    props = {}
    for p in Property.objects.filter(contact_id__in=shown_ids).values("id", "contact_id", "address", "city", "zip_code"):
        props.setdefault(p["contact_id"], []).append(p)
    job_qs = Job.objects.filter(primary_contact_id__in=shown_ids).values(
        "id", "job_number", "name", "primary_contact_id", "site_id", "building_id", "job_type", "stage__label", "stage__key",
        "sales_rep__name", "contract_total_cents", "created_at",
    ).order_by("-created_at")
    jobs_by_contact = {}
    job_ids = []
    site_ids = set()
    for j in job_qs:
        jobs_by_contact.setdefault(j["primary_contact_id"], []).append(j)
        job_ids.append(j["id"])
        site_ids.add(j["site_id"])
    prop_by_id = {p["id"]: p for plist in props.values() for p in plist}
    missing = site_ids - set(prop_by_id)                    # a job can sit at an address filed under another customer
    if missing:
        for p in Property.objects.filter(id__in=missing).values("id", "contact_id", "address", "city", "zip_code"):
            prop_by_id[p["id"]] = p
    claims = {c["job_id"]: c for c in InsuranceClaim.objects.filter(job_id__in=job_ids).values("job_id", "claim_number", "carrier")}
    building_ids = {j["building_id"] for js in jobs_by_contact.values() for j in js if j["building_id"]}
    buildings = {b["id"]: b["name"] for b in Building.objects.filter(id__in=building_ids).values("id", "name")}
    visits = {}
    upcoming = ScheduleEntry.objects.filter(job_id__in=job_ids, ends_at__gte=now).exclude(status__in=SKIP_VISIT_STATUSES).order_by("starts_at")
    for v in upcoming.values("job_id", "kind", "starts_at", "status"):
        visits.setdefault(v["job_id"], []).append(v)
    kind_labels = dict(ScheduleEntry._meta.get_field("kind").choices)
    status_labels = dict(ScheduleEntry._meta.get_field("status").choices)
    type_labels = dict(Job.JobType.choices)

    shown = []
    for cid in shown_ids:
        c = contacts_full[cid]
        cj = jobs_by_contact.get(cid, [])
        cp = props.get(cid, [])
        job_hits = {}
        child_hit = False
        if toks:
            for j in cj:
                site = prop_by_id.get(j["site_id"], {})
                cl = claims.get(j["id"], {})
                hay = " ".join([
                    j["job_number"] or "", j["name"] or "", site.get("address", ""), site.get("city", ""), site.get("zip_code", ""),
                    cl.get("claim_number", ""), cl.get("carrier", ""), buildings.get(j["building_id"], ""),
                ]).lower()
                if any(t in hay for t in toks):
                    job_hits[j["id"]] = True
            addr_hit = any(any(t in " ".join([p["address"], p["city"], p["zip_code"]]).lower() for t in toks) for p in cp)
            child_hit = bool(job_hits) or addr_hit
        job_rows = []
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
        open_count = sum(1 for r in job_rows if r.is_open)
        used_sites = {j["site_id"] for j in cj}
        empty = [_address(p) for p in cp if p["id"] not in used_sites]
        groups = _group_by_building(job_rows, prop_by_id) if any(r.building for r in job_rows) else []
        shown.append(CustomerRow(
            groups=groups, id=cid, name=c["name"], phone=c["phone"], email=c["email"], jobs=job_rows, empty_properties=empty,
            open_count=open_count, next_visit=_when(next_dt) if next_dt else "", child_hit=child_hit,
            _activity=meta[cid][2], _score=meta[cid][3], _has_upcoming=has_upcoming,
        ))

    all_open = bool(toks) and total <= AUTO_OPEN_AT
    for r in shown:
        r.expanded = all_open or (bool(toks) and r.child_hit)
    return Directory(shown, total, page, pages, q or "", sort, open_only, upcoming_only, all_open)
