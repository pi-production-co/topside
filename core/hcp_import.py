"""
One-time import of customers and jobs from Housecall Pro exports.

Two steps, so nothing is created until the person has looked at what would happen:
  1. `make_plan(customers_csv, jobs_csv)` reads the two CSV files, keeps only the columns we use, matches each job to its
     customer, and returns a plain-data "plan" (stored on a HcpImport row) with a summary and a list of things worth a look.
  2. `run(import_id)` creates the records in batches. It can be stopped and started again: anything already imported is
     recognised by its Housecall Pro ID (Contact.hcp_id / Job.hcp_id) and skipped, so nobody is ever duplicated.

Rules (agreed with the owner):
  * Every open job is imported; finished jobs only when the job amount is above $0.
  * Finished jobs land in the Paid stage, so they stay off the busy boards. Any balance owed is kept as a note on the job.
  * Jobs belong to a customer found by NAME (street address breaks ties). People who only appear on jobs (old history) become
    customers with a name and address only.
  * Open jobs with a start date still in the future get a visit on the schedule; past ones do not.
  * Nothing is overwritten: existing customers are only linked (by Housecall Pro ID, or the same mobile number).

Pure data layer (no HTML) so it can be unit-tested; the pages are in core/hcp_views.py.
"""
import base64
import csv
import gc
import hashlib
import io
import json
import logging
import re
import threading
import time
import zlib
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import OperationalError, InterfaceError, close_old_connections, connection, transaction
from django.utils import timezone

from . import job_names, job_numbers, insurance_scan, job_merge, label_names
from .models import Contact, ContactAlias, Employee, HcpImport, Job, Note, Property, ReviewRequest, ScheduleEntry, StageDefinition

log = logging.getLogger(__name__)

MAX_ROWS = 250_000
MAX_PROPERTIES_PER_CUSTOMER = 500      # property managers can have many (r260: was 25)
VISIT_HOURS = 4
BATCH = 300
STALE_SECONDS = 120
NOTE_CAP = 2000

CUSTOMER_NEEDS = ["ID", "Display Name"]
JOB_NEEDS = ["Job #", "Customer name", "Job status", "Address", "Job created date", "Job amount", "Due amount"]
STATUS_STAGE = {"completed": None, "scheduled": "scheduled", "needs scheduling": "contracted", "in progress": "in_progress"}
SECRET_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class ImportFileError(Exception):
    """A file that isn't the export we expected; the message is shown to the person."""


# --------------------------------------------------------------------------
# Small cleaners
# --------------------------------------------------------------------------
def clean(value, limit=None):
    text = SECRET_BAD_CHARS.sub("", (value or "")).strip()
    text = re.sub(r"[ \t]+", " ", text)
    return text[:limit] if limit else text


def norm_street(value):
    return re.sub(r"[^a-z0-9]", "", (value or "").split(",")[0].lower())


def tokens(value):
    return " ".join(sorted(set(re.findall(r"[a-z]+", (value or "").lower()))))


def digits(value):
    return re.sub(r"\D", "", value or "")


def phone(value):
    d = digits(value)
    if len(d) == 11 and d[0] == "1":
        d = d[1:]
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else clean(value, 40)


def cents(value):
    text = (value or "").replace("$", "").replace(",", "").strip()
    if not text:
        return 0, True
    try:
        n = Decimal(text)
    except InvalidOperation:
        return 0, False
    if not n.is_finite():
        return 0, False
    return int((n * 100).quantize(Decimal(1))), True


def job_number(value):
    """Housecall Pro writes numbers like ="18-1" so Excel keeps them as text."""
    text = clean(value)
    m = re.fullmatch(r'=?"?(.*?)"?', text)
    return (m.group(1) if m else text).strip()


def to_local(value):
    """'2020-11-23T07:51:21-06:00' -> an aware datetime, or None."""
    text = clean(value)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return timezone.localtime(dt)


def name_and_person(first, last, display, company="", business=False):
    """(what shows as the customer's name, the person to greet). A business shows under its company name, with the person kept as the contact.
    A company with only a first name (an apartment complex entered as 'Dee' at 'Willow Creek') is treated as a business too."""
    person = f"{first} {last}".strip()
    if not person:
        display = display.strip()
        if "," in display:
            a, b = display.split(",", 1)
            display = f"{b.strip()} {a.strip()}".strip()
        person = display
    company = company.strip()
    if company and label_names.is_label(company):                 # a work category ("Repair", "Home Solutions"), not a business name
        company = ""
    if company and (business or not last.strip()):
        return clean(company, 200), (clean(person, 200) if person and person.lower() != company.lower() else "")
    return clean(person, 200) or "Unnamed customer", ""


def person_name(first, last, display, company="", business=False):
    return name_and_person(first, last, display, company, business)[0]


def drop_date_suffix(name):
    return re.sub(r"\s+\d{4}\.\d{2}(\.\d{2})?$", "", name).strip() or name


def unique_hid(base, day, seen):
    """The Housecall Pro ID we store for a job. A number used twice gets the day added, so every job keeps its own ID."""
    seen[base] += 1
    hid = base
    if seen[base] > 1:
        hid = f"{base}~{day:%Y%m%d}"
        while hid in seen:
            hid += "+"
        seen[hid] += 1
    return hid[:100]


def split_address(raw):
    """'2609 Shenandoah Valley Dr, Little Rock, AR 72212' -> street, city, state, zip"""
    raw = clean(raw)
    m = re.fullmatch(r"(?P<street>.+?),\s*(?P<city>[^,]+),\s*(?P<st>[A-Za-z]{2})\s*(?P<zip>\d{5}(?:-\d{4})?)?", raw)
    if m:
        return m["street"], m["city"], m["st"].upper(), m["zip"] or ""
    return raw, "", "", ""


def pack(plan):
    """The plan is stored compressed: 15 MB of JSON becomes about 2 MB, which a small database server handles comfortably."""
    raw = json.dumps(plan, separators=(",", ":")).encode()
    return {"gz": base64.b64encode(zlib.compress(raw, 6)).decode()}


def unpack(payload):
    if isinstance(payload, dict) and "gz" in payload:
        return json.loads(zlib.decompress(base64.b64decode(payload["gz"])))
    return payload


def fresh_connection():
    """Reading a big file keeps this request busy for a while; the database may have hung up on the idle connection meanwhile."""
    if not connection.in_atomic_block:
        connection.close()


# --------------------------------------------------------------------------
# Reading the files
# --------------------------------------------------------------------------
def _rows(stream, needs, what):
    csv.field_size_limit(10 ** 8)
    try:
        reader = csv.reader(stream)
        header = next(reader)
    except (StopIteration, csv.Error, UnicodeDecodeError):
        raise ImportFileError(f"The {what} file looks empty or isn't a CSV file.")
    header = [h.strip().lstrip("﻿") for h in header]
    have = {_norm_header(h) for h in header}
    missing = [n for n in needs if _norm_header(n) not in have]
    if missing:
        raise ImportFileError(f"That doesn't look like the {what} export. Missing columns: {', '.join(missing)}.")
    index = {h: i for i, h in enumerate(header)}
    for i, h in enumerate(header):                           # the same column found whatever the capitals, spaces or underscores
        index.setdefault(_norm_header(h), i)
    count = 0
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            count += 1
            if count > MAX_ROWS:
                raise ImportFileError(f"The {what} file has too many rows (over {MAX_ROWS:,}).")
            yield index, row
    except (csv.Error, UnicodeDecodeError):
        raise ImportFileError(f"The {what} file couldn't be read. Export it again as CSV.")


def _norm_header(name):
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _cell(index, row, name):
    i = index.get(name)
    if i is None:
        i = index.get(_norm_header(name))
    return row[i] if i is not None and i < len(row) else ""


# Housecall Pro has labelled these columns a few ways over time; the first one found with something in it wins.
CONTACT_ALIASES = {
    "mobile": ["Mobile Number", "Mobile Phone", "Mobile", "Cell Number", "Cell Phone", "Cell"],
    "home": ["Home Number", "Home Phone", "Home"],
    "work": ["Work Number", "Work Phone", "Work"],
    "email": ["Email", "E-mail", "Email Address", "Primary Email", "Additional Email"],
    "company": ["Company", "Company Name"],
}


class ParsedCustomers(list):
    """The customer rows, plus which phone and email columns the file really had (so a missing column can be called out)."""
    columns = frozenset()


def _first(index, row, names):
    for n in names:
        v = _cell(index, row, n)
        if v and v.strip():
            return v
    return ""


def parse_customers(stream):
    out = ParsedCustomers()
    address_cols = None
    for index, row in _rows(stream, CUSTOMER_NEEDS, "customer"):
        if address_cols is None:
            slots = sorted({int(m.group(1)) for h in index for m in [re.fullmatch(r"address (\d+) street line 1", _norm_header(h))] if m})
            address_cols = slots
            out.columns = frozenset(k for k, names in CONTACT_ALIASES.items() if any(n in index or _norm_header(n) in index for n in names))
        g = lambda name: _cell(index, row, name)
        addresses = []
        for n in address_cols:
            street, line2 = clean(g(f"Address_{n} Street Line 1")), clean(g(f"Address_{n} Street Line 2"))
            if not street:
                continue
            addresses.append({"s": clean(f"{street}, {line2}" if line2 else street, 200), "c": clean(g(f"Address_{n} City"), 100),
                              "st": clean(g(f"Address_{n} State"))[:2].upper(), "z": clean(g(f"Address_{n} Postal Code"), 10),
                              "n": clean(g(f"Address_{n} Notes"))})
        business = g("Customer Type").strip().lower() == "business"
        tags = g("Tags").lower()
        out.append({
            "id": clean(g("ID"), 100), "first": clean(g("First Name")), "last": clean(g("Last Name")), "display": clean(g("Display Name")),
            "company": clean(_first(index, row, CONTACT_ALIASES["company"])), "business": business, "mobile": _first(index, row, CONTACT_ALIASES["mobile"]),
            "home": _first(index, row, CONTACT_ALIASES["home"]), "work": _first(index, row, CONTACT_ALIASES["work"]),
            "email": clean(_first(index, row, CONTACT_ALIASES["email"])), "source": clean(g("Lead Source"), 100), "notes": clean(g("Notes")),
            "notify": g("Customer notifications enabled").strip().lower() != "false",
            "dns": g("Do Not Service").strip().lower() == "true", "created": g("Customer created at"),
            "no_review": "no review" in tags, "commercial": business or "commercial" in tags, "addresses": addresses,
        })
    return out


def parse_jobs(stream):
    out = []
    for index, row in _rows(stream, JOB_NEEDS, "job"):
        g = lambda name: _cell(index, row, name)
        out.append({
            "num": job_number(g("Job #")), "customer": clean(g("Customer name")), "desc": clean(g("Job description")),
            "status": clean(g("Job status")), "address": clean(g("Address")), "created": g("Job created date"),
            "start": g("Job scheduled start date"), "employees": [clean(p) for p in g("Assigned employees").split(",") if clean(p)],
            "amount": g("Job amount"), "due": g("Due amount"),
        })
    return out


# --------------------------------------------------------------------------
# Building the plan
# --------------------------------------------------------------------------
def job_type_for(desc, commercial):
    if commercial:
        return Job.JobType.COMMERCIAL
    if insurance_scan.detect(desc)[0]:
        return Job.JobType.INSURANCE
    low = desc.lower()
    if "pmp" in low or "gutter clean" in low:
        return Job.JobType.PMP                      # gutter cleanings and other work that needs no materials
    if any(w in low for w in ("repair", "callback", "maintenance")):
        return Job.JobType.REPAIR
    return Job.JobType.RETAIL


def make_plan(customers, jobs, now=None):
    """Returns {"customers": [...], "jobs": [...], "problems": {...}, "counts": {...}} (all plain data, JSON-safe)."""
    now = now or timezone.now()
    problems = {"bad_email": 0, "bad_phone": 0, "no_address_job": 0, "ambiguous": 0, "bad_amount": 0, "bad_date": 0,
                "truncated_addresses": 0, "unknown_status": Counter(), "duplicate_numbers": []}
    plan_customers, by_tokens, by_id = [], defaultdict(list), {}

    for raw in customers:
        if not raw["id"] or raw["id"] in by_id:
            continue
        name, contact_person = name_and_person(raw["first"], raw["last"], raw["display"], raw["company"], raw["business"])
        mobile, home, work = phone(raw["mobile"]), phone(raw["home"]), phone(raw["work"])
        number = next((p for p in (mobile, home, work) if p), "")
        if number and len(digits(number)) != 10:
            problems["bad_phone"] += 1
        email = raw["email"]
        if email:
            try:
                validate_email(email)
            except ValidationError:
                problems["bad_email"] += 1
                email = ""
        props, seen = [], set()
        for a in raw["addresses"]:
            key = norm_street(a["s"])
            if key and key not in seen:
                seen.add(key)
                props.append(a)
        if len(props) > MAX_PROPERTIES_PER_CUSTOMER:
            problems["truncated_addresses"] += 1
            props = props[:MAX_PROPERTIES_PER_CUSTOMER]
        created = to_local(raw["created"])
        c = {
            "id": raw["id"], "name": name, "cp": contact_person, "ph": number, "em": email[:254], "so": raw["source"] or "Housecall Pro",
            "oo": not raw["notify"], "nt": raw["notes"][:NOTE_CAP], "dns": raw["dns"], "cr": created.isoformat() if created else "",
            "nr": raw["no_review"], "cm": raw["commercial"], "derived": False,
            "pr": [{"s": a["s"], "c": a["c"], "st": a["st"], "z": a["z"], "n": a["n"]} for a in props],
            "pk": {norm_street(a["s"]): i for i, a in enumerate(props)},
            "pref": "sms" if mobile else ("email" if email else "call"),
        }
        by_id[raw["id"]] = len(plan_customers)
        plan_customers.append(c)
        for label in {tokens(raw["display"]), tokens(f"{raw['first']} {raw['last']}")}:
            if label:
                by_tokens[label].append(len(plan_customers) - 1)

    derived = {}
    plan_jobs, seen_numbers, selected_numbers = [], Counter(), Counter()
    skipped_zero = Counter()
    # Housecall Pro "segments" (1800-1, 1800-2 ...) are extra days of one job: the lowest number stands for the job, the rest become its days.
    families = defaultdict(list)
    for j in jobs:
        parts = job_merge.split_number(j["num"])
        if parts and j["status"].strip().lower() in STATUS_STAGE:
            families[(parts[0], tokens(j["customer"]), norm_street(split_address(j["address"])[0]))].append((parts[1], j))
    family_of, family_members = {}, {}
    for key, members in families.items():
        members.sort(key=lambda m: (m[0], m[1]["num"]))
        main_amount = cents(members[0][1]["amount"])[0]
        members = [m for i, m in enumerate(members) if i == 0 or not job_merge.stays_separate(main_amount, cents(m[1]["amount"])[0])]
        if len({n for n, _ in members}) >= 2:
            family_members[key] = members
            for _n, mj in members:
                family_of[id(mj)] = key
    for j in jobs:
        status = j["status"].strip().lower()
        if status not in STATUS_STAGE:
            problems["unknown_status"][j["status"] or "(blank)"] += 1
            continue
        members = family_members.get(family_of.get(id(j)))
        if members and members[0][1] is not j:
            continue                                         # a later segment: it becomes a day of the family's main job
        amount, ok_a = cents(j["amount"])
        due, ok_d = cents(j["due"])
        if not (ok_a and ok_d):
            problems["bad_amount"] += 1
        day_list = []
        naive = amount
        if members:
            naive = sum(cents(m["amount"])[0] for _n, m in members)
            amount, _rep = job_merge.counted([cents(m["amount"])[0] for _n, m in members])
            due, _rep = job_merge.counted([cents(m["due"])[0] for _n, m in members])
            open_ones = [m for _n, m in members if m["status"].strip().lower() != "completed"]
            if open_ones and status == "completed":
                j = dict(j, status=open_ones[-1]["status"], start=open_ones[-1]["start"], employees=open_ones[-1]["employees"])
                status = j["status"].strip().lower()
            for _n, m in members:
                when = to_local(m["start"]) or to_local(m["created"]) or now
                day_list.append({"r": m["num"], "d": when.isoformat(), "ds": m["desc"][:300], "e": m["employees"],
                                 "o": m["status"].strip().lower() != "completed"})
        done = status == "completed"
        if done and amount <= 0:
            skipped_zero["completed"] += 1
            continue
        street, city, st, zipc = split_address(j["address"])
        label = tokens(j["customer"])
        cands = by_tokens.get(label, [])
        idx = None
        if len(cands) == 1:
            idx = cands[0]
        elif len(cands) > 1:
            same = [i for i in cands if norm_street(street) in plan_customers[i]["pk"]]
            idx = same[0] if same else cands[0]
            if len(same) != 1:
                problems["ambiguous"] += 1
        if idx is None:
            name = drop_date_suffix(clean(j["customer"], 200)) or "Unnamed customer"
            key = f"{label or j['customer'].lower()}|{norm_street(street)}"
            if key not in derived:
                hid = "job-" + hashlib.sha1(key.encode()).hexdigest()[:16]
                derived[key] = len(plan_customers)
                plan_customers.append({"id": hid, "name": name, "ph": "", "em": "", "so": "Housecall Pro (old job)", "oo": False, "nt": "",
                                       "dns": False, "cr": "", "nr": False, "cm": False, "derived": True, "pr": [], "pk": {}, "pref": "sms"})
            idx = derived[key]
        c = plan_customers[idx]
        pkey = norm_street(street)
        if not street:
            problems["no_address_job"] += 1
            pidx = 0 if c["pr"] else None
            if pidx is None:
                c["pr"].append({"s": "(no address on file)", "c": "", "st": "", "z": "", "n": ""})
                c["pk"][""] = 0
                pidx = 0
        else:
            if pkey not in c["pk"]:
                if len(c["pr"]) >= MAX_PROPERTIES_PER_CUSTOMER:
                    pidx = 0
                else:
                    c["pk"][pkey] = len(c["pr"])
                    c["pr"].append({"s": clean(street, 200), "c": clean(city, 100), "st": st, "z": zipc, "n": ""})
                    pidx = c["pk"][pkey]
            else:
                pidx = c["pk"][pkey]
        created = to_local(j["created"])
        start = to_local(j["start"])
        if not created:
            problems["bad_date"] += 1
        base = j["num"] or f"row-{len(plan_jobs) + 1}"
        selected_numbers[base] += 1
        hid = unique_hid(base, (created or start or now).date(), seen_numbers)
        stage = STATUS_STAGE[status] or "paid"
        cdate = (created or start or now)
        plan_jobs.append({
            "n": j["num"], "h": hid[:100], "c": idx, "p": pidx, "t": job_type_for(j["desc"], c["cm"]), "s": stage, "a": amount, "d": due,
            "cr": cdate.isoformat(), "dn": (start or cdate).date().isoformat() if done else "", "st": start.isoformat() if start and not done else "",
            "e": j["employees"], "ds": j["desc"][:300], "nr": c["nr"] and done,
            **({"days": day_list, "an": naive} if day_list else {}),
        })
    problems["duplicate_numbers"] = sorted(k for k, v in selected_numbers.items() if v > 1)
    for c in plan_customers:
        c.pop("pk", None)
    counts = {
        "customers_in_file": len(customers), "jobs_in_file": len(jobs), "jobs_selected": len(plan_jobs),
        "jobs_skipped_zero": skipped_zero["completed"], "segment_jobs": sum(1 for j in plan_jobs if j.get("days")),
        "segment_days": sum(len(j["days"]) for j in plan_jobs if j.get("days")), "customers_from_jobs": sum(1 for c in plan_customers if c["derived"]),
    }
    problems["unknown_status"] = dict(problems["unknown_status"])
    return {"customers": plan_customers, "jobs": plan_jobs, "problems": problems, "counts": counts}


# --------------------------------------------------------------------------
# The summary shown on the review page (compares the plan with what is already in the CRM)
# --------------------------------------------------------------------------
def summarize(plan, now=None):
    now = now or timezone.now()
    cust, jobs = plan["customers"], plan["jobs"]
    ids = [c["id"] for c in cust]
    have = set()
    for i in range(0, len(ids), 5000):
        have |= set(Contact.objects.filter(hcp_id__in=ids[i:i + 5000]).values_list("hcp_id", flat=True))
        have |= set(ContactAlias.objects.filter(hcp_id__in=ids[i:i + 5000]).values_list("hcp_id", flat=True))      # merged-away customers are already here under another record
    fill_phone = fill_email = 0
    wanted = {c["id"]: c for c in cust if c["ph"] or c["em"]}
    for i in range(0, len(ids), 5000):
        for hid, ph, em in Contact.objects.filter(hcp_id__in=ids[i:i + 5000]).values_list("hcp_id", "phone", "email"):
            c = wanted.get(hid)
            if c:
                fill_phone += bool(not ph and c["ph"])
                fill_email += bool(not em and c["em"])
    phones = {digits(p): pk for pk, p in Contact.objects.filter(hcp_id="").exclude(phone="").values_list("pk", "phone")}
    linkable = sum(1 for c in cust if c["id"] not in have and c["ph"] and digits(c["ph"]) in phones)
    hids = [j["h"] for j in jobs]
    jobs_have = set()
    for i in range(0, len(hids), 5000):
        jobs_have |= set(Job.objects.filter(hcp_id__in=hids[i:i + 5000]).values_list("hcp_id", flat=True))
    names = {e.name.strip().lower() for e in Employee.objects.all()}
    stage_keys = set(StageDefinition.objects.values_list("key", flat=True))
    need = {j["s"] for j in jobs}
    open_jobs = [j for j in jobs if j["st"] or j["s"] in ("scheduled", "contracted", "in_progress")]
    visits = [j for j in open_jobs if j["st"] and datetime.fromisoformat(j["st"]) >= now]
    past = [j for j in open_jobs if j["st"] and datetime.fromisoformat(j["st"]) < now]
    unmatched = Counter(n for j in visits for n in j["e"] if n.strip().lower() not in names)
    by_stage = Counter(j["s"] for j in jobs)
    return {
        "customers": len(cust), "customers_new": len(cust) - len(have) - linkable, "customers_have": len(have), "customers_linked": linkable,
        "fill_phone": fill_phone, "fill_email": fill_email,
        "customers_from_jobs": plan["counts"]["customers_from_jobs"], "properties": sum(len(c["pr"]) for c in cust),
        "jobs": len(jobs), "jobs_new": len(jobs) - len(jobs_have & set(hids)), "jobs_have": len(jobs_have & set(hids)),
        "jobs_open": sum(1 for j in jobs if j["s"] != "paid"), "jobs_done": sum(1 for j in jobs if j["s"] == "paid"),
        "owing": sum(1 for j in jobs if j["d"] > 0), "owing_cents": sum(j["d"] for j in jobs if j["d"] > 0),
        "segment_jobs": plan["counts"].get("segment_jobs", 0), "segment_days": plan["counts"].get("segment_days", 0),
        "visits": len(visits), "past_open": len(past), "unmatched_employees": dict(unmatched.most_common(30)),
        "missing_stages": sorted(need - stage_keys), "by_stage": dict(by_stage), "skipped_zero": plan["counts"]["jobs_skipped_zero"],
        "problems": plan["problems"], "opted_out": sum(1 for c in cust if c["oo"]), "do_not_service": sum(1 for c in cust if c["dns"]),
    }


def build_import(user, customers_stream, jobs_stream):
    """Read both files and save a plan for review. Raises ImportFileError for a wrong or unreadable file."""
    began = time.monotonic()
    customers = parse_customers(customers_stream)
    contact_cols = customers.columns
    jobs = parse_jobs(jobs_stream)
    log.warning("HCP import: read %s customers and %s jobs in %.1fs", len(customers), len(jobs), time.monotonic() - began)
    if not customers:
        raise ImportFileError("The customer file has no customers in it.")
    if not jobs:
        raise ImportFileError("The job file has no jobs in it.")
    plan = make_plan(customers, jobs)
    del customers, jobs                       # free the raw rows before the plan is saved (keeps memory down on a small server)
    gc.collect()
    log.warning("HCP import: plan built at %.1fs (%s customers, %s jobs)", time.monotonic() - began, len(plan["customers"]), len(plan["jobs"]))
    fresh_connection()
    summary = summarize(plan)
    summary["no_phone_column"] = not ({"mobile", "home", "work"} & contact_cols)
    summary["no_email_column"] = "email" not in contact_cols
    packed = pack(plan)
    log.warning("HCP import: plan packed at %.1fs (%.1f MB stored)", time.monotonic() - began, len(packed["gz"]) / 1e6)
    imp = HcpImport.objects.create(created_by=user if getattr(user, "pk", None) else None, payload=packed, summary=summary,
                                   total_steps=len(plan["customers"]))
    log.warning("HCP import: saved for review at %.1fs", time.monotonic() - began)
    return imp


# --------------------------------------------------------------------------
# Doing the import
# --------------------------------------------------------------------------
def is_running(imp):
    return imp.status == HcpImport.Status.RUNNING and imp.heartbeat and (timezone.now() - imp.heartbeat).total_seconds() < STALE_SECONDS


def start(import_id):
    """Start (or restart) the import. Returns an error message, or '' when started."""
    imp = HcpImport.objects.filter(pk=import_id).first()
    if imp is None:
        return "That import no longer exists."
    if HcpImport.objects.filter(status=HcpImport.Status.RUNNING, heartbeat__gte=timezone.now() - timedelta(seconds=STALE_SECONDS)).exclude(pk=imp.pk).exists():
        return "Another import is still running. Wait for it to finish."
    if imp.summary.get("kind") == "people":
        return "That upload is for adding people, not for the main import."
    if is_running(imp):
        return ""
    if imp.status not in (HcpImport.Status.PREVIEW, HcpImport.Status.RUNNING, HcpImport.Status.FAILED) or not imp.payload:
        return "That import can't be started."
    if imp.summary.get("missing_stages"):
        return "Some job stages are missing (" + ", ".join(imp.summary["missing_stages"]) + "). Add them under Setup > Stages first."
    HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.RUNNING, heartbeat=timezone.now(), message="Starting…")
    if getattr(settings, "HCP_IMPORT_SYNC", False):
        run(imp.pk)
    else:
        threading.Thread(target=_thread, args=(imp.pk,), daemon=True, name=f"hcp-import-{imp.pk}").start()
    return ""


def _thread(import_id):
    try:
        run(import_id)
    finally:
        close_old_connections()


class Tally(Counter):
    """Counts for one batch, plus the merged jobs whose total differs from Housecall Pro's (for the person to review)."""
    def __init__(self):
        super().__init__()
        self.review = []


def run(import_id, batch=BATCH):
    imp = HcpImport.objects.get(pk=import_id)
    plan = unpack(imp.payload)
    try:
        customers, jobs = plan["customers"], plan["jobs"]
        by_customer = defaultdict(list)
        for j in jobs:
            by_customer[j["c"]].append(j)
        stages = {s.key: s for s in StageDefinition.objects.all()}
        missing = {j["s"] for j in jobs} - set(stages)
        if missing:
            raise RuntimeError("Missing job stages: " + ", ".join(sorted(missing)))
        employees = {e.name.strip().lower(): e for e in Employee.objects.all()}
        linked_phone = {digits(p): pk for pk, p in Contact.objects.filter(hcp_id="").exclude(phone="").values_list("pk", "phone")}
        now = timezone.now()
        totals, review = Counter(), []
        for start in range(0, len(customers), batch):
            rows = list(range(start, min(start + batch, len(customers))))
            for attempt in range(1, 4):                       # a dropped database connection is retried; each batch is all-or-nothing
                batch_totals = Tally()
                try:
                    with transaction.atomic():
                        _batch(rows, customers, by_customer, stages, employees, linked_phone, now, batch_totals)
                    break
                except (OperationalError, InterfaceError):
                    if attempt == 3:
                        raise
                    log.warning("HCP import: database connection dropped, retrying (attempt %s)", attempt)
                    fresh_connection()
                    time.sleep(2 * attempt)
            totals.update(batch_totals)
            review.extend(batch_totals.review)
            HcpImport.objects.filter(pk=imp.pk).update(done_steps=rows[-1] + 1, heartbeat=timezone.now(), result=dict(totals),
                                                       message=f"{rows[-1] + 1:,} of {len(customers):,} customers done")
        HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.DONE, payload={}, result={**dict(totals), "review": review[:500]}, done_steps=len(customers),
                                                   heartbeat=timezone.now(), message="Finished.")
    except Exception as exc:  # noqa: BLE001 - shown to the person, who can press Continue
        HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.FAILED, message=f"Stopped: {str(exc)[:240]}", heartbeat=timezone.now())


def _fill_blanks(contact, c, totals):
    """A customer already in Topside gets a phone number or email from the file only where Topside has none. Nothing that is filled in is ever overwritten."""
    changed = []
    if not contact.phone and c["ph"]:
        contact.phone = c["ph"][:40]
        changed.append("phone")
        totals["phones_filled"] += 1
    if not contact.email and c["em"]:
        contact.email = c["em"][:254]
        changed.append("email")
        totals["emails_filled"] += 1
    if changed:
        contact.save(update_fields=changed + ["updated_at"])


def _batch(rows, customers, by_customer, stages, employees, linked_phone, now, totals):
    chunk = [(i, customers[i]) for i in rows]
    have = {c.hcp_id: c for c in Contact.objects.filter(hcp_id__in=[c["id"] for _, c in chunk])}
    for a in ContactAlias.objects.filter(hcp_id__in=[c["id"] for _, c in chunk]).select_related("contact"):          # a customer merged into another one: file under the kept one
        have.setdefault(a.hcp_id, a.contact)
    fresh = []
    for _, c in chunk:
        if c["id"] in have:
            totals["customers_existing"] += 1
            _fill_blanks(have[c["id"]], c, totals)
            continue
        pk = linked_phone.get(digits(c["ph"])) if c["ph"] else None
        if pk:
            contact = Contact.objects.filter(pk=pk, hcp_id="").first()
            if contact:
                contact.hcp_id = c["id"]
                contact.save(update_fields=["hcp_id", "updated_at"])
                have[c["id"]] = contact
                linked_phone.pop(digits(c["ph"]), None)
                totals["customers_linked"] += 1
                _fill_blanks(contact, c, totals)
                continue
        fresh.append(c)
    if fresh:
        Contact.objects.bulk_create([Contact(name=c["name"], contact_person=c.get("cp", "")[:200], phone=c["ph"][:40], email=c["em"], preferred_contact=c["pref"], sms_opt_out=c["oo"], no_review=bool(c.get("nr")),
                                             source=c["so"][:100], hcp_id=c["id"]) for c in fresh])
        made = {c.hcp_id: c for c in Contact.objects.filter(hcp_id__in=[c["id"] for c in fresh])}
        stamp = []
        for c in fresh:
            obj = made[c["id"]]
            when = datetime.fromisoformat(c["cr"]) if c["cr"] else None
            if when:
                obj.created_at = when
                stamp.append(obj)
            have[c["id"]] = obj
        if stamp:
            Contact.objects.bulk_update(stamp, ["created_at"])
        totals["customers_created"] += len(fresh)

    # properties
    cids = [have[c["id"]].pk for _, c in chunk]
    props = {(p.contact_id, norm_street(p.address)): p for p in Property.objects.filter(contact_id__in=cids)}
    new_props = []
    for _, c in chunk:
        contact = have[c["id"]]
        for n, a in enumerate(c["pr"]):
            if (contact.pk, norm_street(a["s"])) in props:
                continue
            notes = a["n"]
            if n == 0 and c["nt"]:
                notes = (notes + "\n\n" if notes else "") + "From Housecall Pro: " + c["nt"]
            if n == 0 and c["dns"]:
                notes = "DO NOT SERVICE (marked in Housecall Pro).\n" + notes
            new_props.append(Property(contact=contact, address=a["s"][:200], city=a["c"][:100], state=a["st"][:2], zip_code=a["z"][:10], notes=notes))
            props[(contact.pk, norm_street(a["s"]))] = None
    if new_props:
        Property.objects.bulk_create(new_props)
        totals["properties_created"] += len(new_props)
    props = {(p.contact_id, norm_street(p.address)): p for p in Property.objects.filter(contact_id__in=cids)}

    # jobs
    wanted = [(c, j) for i, c in chunk for j in by_customer.get(i, [])]
    if not wanted:
        return
    existing = set(Job.objects.filter(hcp_id__in=[j["h"] for _, j in wanted]).values_list("hcp_id", flat=True))
    todo = [(c, j) for c, j in wanted if j["h"] not in existing]
    totals["jobs_existing"] += len(wanted) - len(todo)
    _add_days([j for _, j in wanted if j["h"] in existing and j.get("days")], employees, now, totals)
    if not todo:
        return
    objs = []
    for c, j in todo:
        contact = have[c["id"]]
        prop = props.get((contact.pk, norm_street(c["pr"][j["p"]]["s"]))) or next(p for (cid, _), p in props.items() if cid == contact.pk and p)
        objs.append(Job(site=prop, primary_contact=contact, job_type=j["t"], stage=stages[j["s"]], contract_total_cents=max(j["a"], 0),
                        sold_at=datetime.fromisoformat(j["cr"]).date(), completed_at=date.fromisoformat(j["dn"]) if j["dn"] else None,
                        hcp_id=j["h"], lead_source=c["so"][:100]))
    seen = Counter()
    for o in objs:                                                   # bulk_create skips save(), so the usual name is filled in here, from the day it started
        base = job_names.suggest(o.job_type, o.sold_at, o.work_type)
        seen[(o.primary_contact_id, base)] += 1
        o.name = base if seen[(o.primary_contact_id, base)] == 1 else f"{base} {seen[(o.primary_contact_id, base)]}"
    Job.objects.bulk_create(objs)
    made = {job.hcp_id: job for job in Job.objects.filter(hcp_id__in=[j["h"] for _, j in todo])}
    notes, visits, skips, stamp = [], [], [], []
    taken = set(Job.objects.exclude(job_number__startswith="J").exclude(job_number__isnull=True).filter(job_number__in=[job_numbers.wanted(j["h"]) for _, j in todo]).values_list("job_number", flat=True))
    for c, j in todo:
        job = made[j["h"]]
        job.job_number = job_numbers.pick(j["h"], taken) or f"J{job.pk:05d}"
        job.created_at = datetime.fromisoformat(j["cr"])
        stamp.append(job)
        body = f"Imported from Housecall Pro job #{j['n'] or j['h']}" + (f": {j['ds']}" if j["ds"] else "") + (f". Balance due when imported: ${j['d'] / 100:,.2f}." if j["d"] > 0 else ".")
        notes.append((job, body, j["n"] or j["h"] if j.get("days") else ""))
        if j.get("days"):
            for d in j["days"]:
                visits.append(_day_entry(job, d, now))
                if d["r"] != (j["n"] or j["h"]) and d["ds"]:
                    notes.append((job, f"Housecall Pro job #{d['r']}: {d['ds']}", d["r"]))
        elif j["st"] and datetime.fromisoformat(j["st"]) >= now:
            start_at = datetime.fromisoformat(j["st"])
            visits.append((ScheduleEntry(job=job, kind=ScheduleEntry.Kind.INSTALL, starts_at=start_at, ends_at=start_at + timedelta(hours=VISIT_HOURS),
                                         notes="Imported from Housecall Pro. The length of the visit is a guess."), j["e"]))
        if j["nr"] and j["dn"] and date.fromisoformat(j["dn"]) >= (now - timedelta(days=90)).date():
            skips.append(ReviewRequest(job=job, token=hashlib.sha256(f"hcp{job.pk}{now}".encode()).hexdigest()[:40], status=ReviewRequest.Status.SKIPPED))
    Job.objects.bulk_update(stamp, ["job_number", "created_at"])
    if skips:
        ReviewRequest.objects.bulk_create(skips)
    day_of = _make_visits(visits, employees, totals)
    Note.objects.bulk_create([Note(job=job, body=body, visit=day_of.get((job.pk, ref)) if ref else None) for job, body, ref in notes])
    totals["jobs_created"] += len(todo)


def _day_entry(job, d, now):
    """(visit, employee names) for one segment day of a job."""
    when = datetime.fromisoformat(d["d"])
    if when.hour == 0 and when.minute == 0:
        when = when.replace(hour=7)
    finished = not d["o"] or when < now - timedelta(hours=job_merge.DAY_HOURS)
    return (ScheduleEntry(job=job, kind=ScheduleEntry.Kind.INSTALL, starts_at=when, ends_at=when + timedelta(hours=job_merge.DAY_HOURS), hcp_ref=d["r"][:100],
                          status=ScheduleEntry.Status.DONE if finished else ScheduleEntry.Status.PLANNED,
                          notes="Day from Housecall Pro job " + d["r"] + ". The length of the day is a guess."), d["e"])


def _make_visits(visits, employees, totals):
    """Save (visit, names) pairs. Returns {(job id, hcp_ref): saved visit}."""
    if not visits:
        return {}
    ScheduleEntry.objects.bulk_create([v for v, _ in visits])
    saved = {(e.job_id, e.hcp_ref): e for e in ScheduleEntry.objects.filter(job_id__in={v.job_id for v, _ in visits})}
    through = ScheduleEntry.employees.through
    rows = []
    for v, names in visits:
        entry = saved[(v.job_id, v.hcp_ref)]
        for name in names:
            emp = employees.get(name.strip().lower())
            if emp:
                rows.append(through(scheduleentry_id=entry.pk, employee_id=emp.pk))
            else:
                totals["employee_names_unmatched"] += 1
    through.objects.bulk_create(rows, ignore_conflicts=True)
    totals["visits_created"] += len(visits)
    return saved


def _add_days(plan_jobs, employees, now, totals):
    """For jobs that were imported before: add the segment days that are not there yet (re-importing the same files)."""
    if not plan_jobs:
        return
    parents = {j.hcp_id: j for j in Job.objects.select_related("primary_contact").filter(hcp_id__in=[p["h"] for p in plan_jobs])}
    visits, notes = [], []
    for p in plan_jobs:
        job = parents[p["h"]]
        # Earlier runs added a repeated amount twice. Fix only a total that is exactly that doubled figure (never one edited by hand).
        if p.get("an") and p["an"] != p["a"] and job.contract_total_cents == p["an"]:
            job.contract_total_cents = p["a"]
            job.save(update_fields=["contract_total_cents", "updated_at"])
            totals["totals_fixed"] += 1
        if p.get("days") and job.contract_total_cents != p["a"] and hasattr(totals, "review"):
            totals.review.append({"pk": job.pk, "n": p["n"] or p["h"], "who": job.primary_contact.name, "now": job.contract_total_cents, "hcp": p["a"]})
        have = set(ScheduleEntry.objects.filter(job=job).exclude(hcp_ref="").values_list("hcp_ref", flat=True))
        has_visit = ScheduleEntry.objects.filter(job=job).exists()
        main = p["n"] or p["h"]
        refs = [d["r"] for d in p["days"]]
        separate = set(Job.objects.filter(hcp_id__in=[r for r in refs if r != main]).values_list("hcp_id", flat=True))
        for d in p["days"]:
            if d["r"] in have:
                continue
            if d["r"] == main and has_visit:
                continue                                       # the main job already has its own visit(s)
            if d["r"] in separate:
                totals["days_waiting_for_merge"] += 1          # it is still its own job: merge it first (Setup > Merge job segments)
                continue
            visits.append(_day_entry(job, d, now))
            if d["ds"] and d["r"] != main:
                notes.append((job, f"Housecall Pro job #{d['r']}: {d['ds']}", d["r"]))
    day_of = _make_visits(visits, employees, totals)
    Note.objects.bulk_create([Note(job=job, body=body, visit=day_of.get((job.pk, ref))) for job, body, ref in notes])
    totals["days_added"] += len(visits)


def discard(import_id):
    HcpImport.objects.filter(pk=import_id).exclude(status=HcpImport.Status.RUNNING).update(status=HcpImport.Status.DISCARDED, payload={})


# --------------------------------------------------------------------------
# People: add employees named in the jobs report, then put them on the visits that were imported without anyone
# --------------------------------------------------------------------------
RECENT_DAYS = 365


def plan_people(jobs, now=None):
    """From the parsed jobs report: every employee name (with how often and when last seen) and who belongs on which future visit."""
    now = now or timezone.now()
    count, last = Counter(), {}
    visits, seen, kept = {}, Counter(), 0
    for j in jobs:
        status = j["status"].strip().lower()
        if status not in STATUS_STAGE:
            continue
        amount, _ = cents(j["amount"])
        done = status == "completed"
        if done and amount <= 0:
            continue
        kept += 1
        created, start = to_local(j["created"]), to_local(j["start"])
        hid = unique_hid(j["num"] or f"row-{kept}", (created or start or now).date(), seen)
        day = (start or created or now).date()
        for name in j["employees"]:
            count[name] += 1
            if name not in last or day > last[name]:
                last[name] = day
        if j["employees"] and not done and start and start >= now:
            visits[hid] = j["employees"]
    cutoff = (now - timedelta(days=RECENT_DAYS)).date()
    names = [{"n": n, "jobs": count[n], "last": last[n].isoformat(), "recent": last[n] >= cutoff} for n in sorted(count, key=lambda x: (-count[x], x))]
    return {"kind": "people", "names": names, "visits": visits}


def people_summary(plan):
    have = {e.name.strip().lower() for e in Employee.objects.all()}
    names = [dict(n, exists=n["n"].strip().lower() in have) for n in plan["names"]]
    hids = list(plan["visits"])
    waiting = 0
    for i in range(0, len(hids), 5000):
        waiting += ScheduleEntry.objects.filter(job__hcp_id__in=hids[i:i + 5000], employees__isnull=True, assigned_crew__isnull=True,
                                                starts_at__gte=timezone.now()).count()
    return {"kind": "people", "names": names, "visits_in_file": len(hids), "visits_waiting": waiting}


def build_people(user, jobs_stream):
    jobs = parse_jobs(jobs_stream)
    if not jobs:
        raise ImportFileError("The job file has no jobs in it.")
    plan = plan_people(jobs)
    if not plan["names"]:
        raise ImportFileError("No employee names were found in that file. Is the 'Assigned employees' column filled in?")
    fresh_connection()
    return HcpImport.objects.create(created_by=user if getattr(user, "pk", None) else None, payload=pack(plan), summary=people_summary(plan),
                                    total_steps=len(plan["names"]))


def apply_people(import_id, chosen):
    """chosen = {name: role} for the people to add. Adds them (skipping anyone already there), then fills in empty future visits."""
    imp = HcpImport.objects.get(pk=import_id)
    if imp.status != HcpImport.Status.PREVIEW or imp.summary.get("kind") != "people":
        raise ImportFileError("That upload has already been used or thrown away.")
    plan = unpack(imp.payload)
    roles = dict(Employee.Role.choices)
    known = {n["n"] for n in plan["names"]}
    result = Counter()
    with transaction.atomic():
        by_name = {e.name.strip().lower(): e for e in Employee.objects.all()}
        for name, role in chosen.items():
            if name not in known:
                continue
            if role not in roles:
                raise ImportFileError(f"'{role}' isn't a role.")
            if name.strip().lower() in by_name:
                result["people_existing"] += 1
                continue
            by_name[name.strip().lower()] = Employee.objects.create(name=clean(name, 200), role=role)
            result["people_added"] += 1
        through = ScheduleEntry.employees.through
        hids = list(plan["visits"])
        now = timezone.now()
        rows = []
        for i in range(0, len(hids), 2000):
            entries = (ScheduleEntry.objects.filter(job__hcp_id__in=hids[i:i + 2000], employees__isnull=True, assigned_crew__isnull=True, starts_at__gte=now)
                       .select_related("job"))
            for entry in entries:
                ids = {by_name[n.strip().lower()].pk for n in plan["visits"].get(entry.job.hcp_id, []) if n.strip().lower() in by_name}
                if ids:
                    rows += [through(scheduleentry_id=entry.pk, employee_id=pk) for pk in ids]
                    result["visits_filled"] += 1
        through.objects.bulk_create(rows, ignore_conflicts=True)
    HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.DONE, payload={}, result=dict(result), done_steps=imp.total_steps,
                                               message="Finished.")
    return result
