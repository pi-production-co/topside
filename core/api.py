"""
Read-only API: other tools (a spreadsheet, Zapier, a reporting dashboard) can read Topside's data. It can never change anything.

  - Keys are made on Setup > API access by someone who may add them; a key has a name and a list of what it may read
    (jobs, customers, estimates, invoices, schedule). Only a fingerprint (SHA-256) of the key is stored; the key is shown once.
  - Every request sends the key as  Authorization: Bearer tsk_...  (never in the address, which ends up in logs).
  - GET only. Lists are in id order, `limit` (default 100, at most 500) and `after` (the last id seen) page through them, and
    `updated_since` (an ISO date or time) returns only what changed. Money is in cents.
  - 120 requests a minute per key (429 with Retry-After beyond that).
Pure data layer (no HTTP) so it can be unit-tested; the views are in core/api_views.py.
"""
import hashlib
import secrets
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from . import invoices
from .models import ApiKey, Contact, Estimate, Invoice, Job, ScheduleEntry

SCOPES = (("jobs", "Jobs"), ("customers", "Customers"), ("estimates", "Estimates"), ("invoices", "Invoices"), ("schedule", "Schedule"))
SCOPE_KEYS = tuple(k for k, _ in SCOPES)
DEFAULT_LIMIT, MAX_LIMIT = 100, 500
RATE, WINDOW = 120, timedelta(minutes=1)
PREFIX = "tsk_"


class ApiError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def make_key(name, scopes, user=None):
    """Returns (ApiKey, the key text). The text cannot be recovered later."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the key a name, so you know what it is for.")
    scopes = [s for s in SCOPE_KEYS if s in set(scopes or [])]
    if not scopes:
        raise ValueError("Pick at least one thing the key may read.")
    key = PREFIX + secrets.token_urlsafe(32)
    row = ApiKey.objects.create(name=name[:100], prefix=key[:12], key_hash=_hash(key), scopes=",".join(scopes), created_by=user)
    return row, key


def scopes_of(row):
    return [s for s in (row.scopes or "").split(",") if s in SCOPE_KEYS]


def authenticate(header, now=None):
    """The ApiKey for an Authorization header, after the rate limit. Raises ApiError(401/429)."""
    now = now or timezone.now()
    parts = (header or "").split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].startswith(PREFIX):
        raise ApiError(401, "Send your key as 'Authorization: Bearer tsk_...'.")
    with transaction.atomic():
        row = ApiKey.objects.select_for_update().filter(key_hash=_hash(parts[1].strip()), active=True).first()
        if row is None:
            raise ApiError(401, "That key is not valid, or it has been turned off.")
        if row.window_start is None or now - row.window_start >= WINDOW:
            row.window_start, row.window_count = now, 0
        if row.window_count >= RATE:
            wait = max(1, int((row.window_start + WINDOW - now).total_seconds()) + 1)
            raise ApiError(429, f"Too many requests. The limit is {RATE} a minute.", retry_after=wait)
        row.window_count += 1
        row.last_used_at = now
        row.save(update_fields=["window_start", "window_count", "last_used_at"])
    return row


def _iso(dt):
    return timezone.localtime(dt).isoformat() if dt else None


def _day(d):
    return d.isoformat() if d else None


def _job(j):
    s, c = j.site, j.primary_contact
    return {"id": j.pk, "job_number": j.job_number, "name": j.name, "job_type": j.job_type, "work_type": j.work_type, "customer_type": j.customer_type,
            "stage": j.stage.label, "stage_key": j.stage.key, "customer": {"id": c.pk, "name": c.name}, "address": s.address, "city": s.city, "state": s.state, "zip": s.zip_code,
            "estimator": j.sales_rep.name if j.sales_rep_id else None, "lead_source": j.lead_source, "contract_total_cents": j.contract_total_cents,
            "is_callback": j.is_callback, "sold_at": _day(j.sold_at), "completed_at": _day(j.completed_at), "created_at": _iso(j.created_at), "updated_at": _iso(j.updated_at)}


def _customer(c):
    return {"id": c.pk, "name": c.name, "contact_person": c.contact_person, "phone": c.phone, "email": c.email, "source": c.source,
            "do_not_text": c.sms_opt_out, "created_at": _iso(c.created_at), "updated_at": _iso(c.updated_at)}


def _estimate(e):
    return {"id": e.pk, "job_id": e.job_id, "job_number": e.job.job_number, "version": e.version, "tier": e.tier, "status": e.status,
            "total_cents": e.total_cents, "sent_at": _iso(e.sent_at), "accepted_at": _iso(e.accepted_at), "declined_at": _iso(e.declined_at),
            "created_at": _iso(e.created_at), "updated_at": _iso(e.updated_at)}


def _invoice(i):
    return {"id": i.pk, "job_id": i.job_id, "job_number": i.job.job_number, "number": invoices.number(i), "kind": i.kind, "status": i.status,
            "total_cents": i.total_cents, "paid_cents": i.paid_cents, "balance_cents": i.balance_cents, "due_date": _day(i.due_date),
            "sent_at": _iso(i.sent_at), "created_at": _iso(i.created_at), "updated_at": _iso(i.updated_at)}


def _visit(v):
    who = [p.name for p in v.employees.all()] or ([m.name for m in sorted(v.assigned_crew.members.all(), key=lambda m: m.name.lower())] if v.assigned_crew_id else [])
    return {"id": v.pk, "job_id": v.job_id, "job_number": v.job.job_number, "kind": v.kind, "status": v.status, "starts_at": _iso(v.starts_at), "ends_at": _iso(v.ends_at),
            "customer": v.job.primary_contact.name, "address": v.job.site.address, "crew": v.assigned_crew.name if v.assigned_crew_id else None,
            "subcontractor": v.assigned_subcontractor.company if v.assigned_subcontractor_id else None, "people": who,
            "created_at": _iso(v.created_at), "updated_at": _iso(v.updated_at)}


def _jobs_qs():
    return Job.objects.select_related("site", "primary_contact", "stage", "sales_rep")


def _estimates_qs():
    return Estimate.objects.select_related("job").prefetch_related("lines")


def _invoices_qs():
    return Invoice.objects.select_related("job").prefetch_related("lines", "payments")


def _schedule_qs():
    return ScheduleEntry.objects.select_related("job__site", "job__primary_contact", "assigned_crew", "assigned_subcontractor").prefetch_related("employees", "assigned_crew__members")


RESOURCES = {"jobs": (_jobs_qs, _job), "customers": (lambda: Contact.objects.all(), _customer), "estimates": (_estimates_qs, _estimate),
             "invoices": (_invoices_qs, _invoice), "schedule": (_schedule_qs, _visit)}


def _when(text, name):
    if not text:
        return None
    dt = parse_datetime(text)
    if dt is None:
        d = parse_date(text)
        dt = datetime.combine(d, datetime.min.time()) if d else None
    if dt is None:
        raise ApiError(400, f"'{name}' must be a date like 2026-10-01 or a time like 2026-10-01T08:00:00.")
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


def _int(text, name, low, high=None):
    try:
        v = int(text)
    except (TypeError, ValueError):
        raise ApiError(400, f"'{name}' must be a whole number.")
    if v < low or (high is not None and v > high):
        raise ApiError(400, f"'{name}' must be at least {low}" + (f" and at most {high}." if high else "."))
    return v


def check_scope(row, resource):
    if resource not in RESOURCES:
        raise ApiError(404, "There is no such resource.")
    if resource not in scopes_of(row):
        raise ApiError(403, f"This key may not read {resource}.")


def listing(resource, params):
    """{'data': [...], 'next_after': id or None}"""
    make, ser = RESOURCES[resource]
    qs = make()
    limit = _int(params.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)
    if params.get("after"):
        qs = qs.filter(pk__gt=_int(params["after"], "after", 0))
    since = _when(params.get("updated_since"), "updated_since")
    if since:
        qs = qs.filter(updated_at__gte=since)
    if resource == "schedule":
        lo, hi = _when(params.get("from"), "from"), _when(params.get("to"), "to")
        if lo:
            qs = qs.filter(ends_at__gte=lo)
        if hi:
            qs = qs.filter(starts_at__lt=hi)
    rows = list(qs.order_by("pk")[: limit + 1])
    more = len(rows) > limit
    rows = rows[:limit]
    return {"data": [ser(r) for r in rows], "next_after": rows[-1].pk if more else None}


def detail(resource, pk):
    make, ser = RESOURCES[resource]
    row = make().filter(pk=pk).first()
    if row is None:
        raise ApiError(404, "Not found.")
    return {"data": ser(row)}
