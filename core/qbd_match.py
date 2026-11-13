"""
QuickBooks Desktop: tie Topside's customers and jobs to the records QuickBooks already holds.

QuickBooks keeps Customer:Job. Topside keeps a customer (Contact) and that customer's jobs. Before anything is sent to QuickBooks, each live Topside customer and job
has to point at the QuickBooks record it really is (the ListID), so invoices land on the right job. This works on the copy of QuickBooks' lists pulled by core/qbd.py.

Rules:
  * Names are built the same way as the QuickBooks Online push: "Hayes, Pat and Sam" for the customer and the job's own name ("Re-roof 2026.10.02") for the job.
  * An exact same-name match is confirmed automatically. A near match (same words, different punctuation or spacing, or a close spelling) is only a suggestion:
    a person has to say yes. A "no" is remembered.
  * A job is only matched under the QuickBooks customer its Topside customer was matched to.
  * Nothing is created in QuickBooks here. Whatever has no match is listed so the office can see it.
  * Vendors work the same way: Topside's suppliers and subcontractors are matched to QuickBooks vendors by name (same rules, nothing created).
  * Only "live" customers are looked at: ones with an open job or an unpaid sent invoice, so a 27,000-customer history does not drown the screen.
"""
import difflib
import re

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q

from .models import Contact, Invoice, Job, QbdMatch, QbdRecord, Subcontractor, Supplier  # noqa: F401
from .pipeline import CLOSED_KEYS
from .qbo_invoices import _name_options, job_name

CUTOFF = 0.86
MAX_SUGGESTIONS = 3


class MatchError(Exception):
    pass


def norm(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _squash(text):
    return " ".join((text or "").replace(":", " -").split())


def _tokens(text):
    return [t for t in norm(text).split() if len(t) >= 3]


class _Index:
    """The QuickBooks names we can match against, with a word index so near matches are quick to find."""

    def __init__(self, records):
        self.records = list(records)
        self.by_exact = {}
        self.by_norm = {}
        self.by_token = {}
        for r in self.records:
            self.by_exact.setdefault(_squash(r.name or r.full_name), []).append(r)
            n = norm(r.name or r.full_name)
            self.by_norm.setdefault(n, []).append(r)
            for t in _tokens(r.name or r.full_name):
                self.by_token.setdefault(t, set()).add(n)

    def exact(self, names):
        for n in names:
            hit = self.by_exact.get(_squash(n))
            if hit:
                return hit[0]
        return None

    def close(self, names):
        for n in names:
            hit = self.by_norm.get(norm(n))
            if hit:
                return hit[0]
        return None

    def maybe(self, names, exclude=()):
        pool = set()
        for n in names:
            for t in _tokens(n):
                pool |= self.by_token.get(t, set())
        if len(pool) > 400:
            return []
        out = []
        for want in {norm(n) for n in names}:
            for got in difflib.get_close_matches(want, pool, n=MAX_SUGGESTIONS, cutoff=CUTOFF):
                rec = self.by_norm[got][0]
                if rec.pk not in exclude and rec not in out:
                    out.append(rec)
        return out[:MAX_SUGGESTIONS]


def live_contacts():
    open_job = Job.objects.filter(primary_contact=OuterRef("pk")).exclude(stage__key__in=CLOSED_KEYS)
    owed = Invoice.objects.filter(job__primary_contact=OuterRef("pk"), status=Invoice.Status.SENT)
    return Contact.objects.filter(Exists(open_job) | Exists(owed)).order_by("pk")


def _save(kind, target, record, how, user=None):
    """Make or update the match row for this target; never touches a decided 'no'."""
    field = {"contact": "contact", "job": "job", "supplier": "supplier", "subcontractor": "subcontractor"}[kind]
    existing = QbdMatch.objects.filter(**{field: target}, record=record).first()
    if existing:
        return existing
    confirmed = how == QbdMatch.How.EXACT
    return QbdMatch.objects.create(**{field: target}, record=record, how=how, confirmed=confirmed, decided_by=user if how == QbdMatch.How.MANUAL else None)


def run(user=None):
    """Match every live customer, then their jobs. Returns counts. Safe to run again: confirmed matches stay, 'no' answers stay."""
    if not QbdRecord.objects.filter(kind="customer").exists():
        raise MatchError("QuickBooks has not sent its customer list yet. Use \"Check the connection\" on the QuickBooks link page first.")
    customers = [r for r in QbdRecord.objects.filter(kind="customer", active=True) if not r.parent_name]
    jobs_by_parent = {}
    for r in QbdRecord.objects.filter(kind="customer", active=True).exclude(parent_name=""):
        jobs_by_parent.setdefault(r.parent_name, []).append(r)
    cust_index = _Index(customers)
    stats = {"customers": 0, "customers_suggested": 0, "jobs": 0, "jobs_suggested": 0, "vendors": 0, "vendors_suggested": 0}
    with transaction.atomic():
        for contact in live_contacts().iterator(chunk_size=500):
            if QbdMatch.objects.filter(contact=contact, confirmed=True).exists():
                continue
            rejected = set(QbdMatch.objects.filter(contact=contact, rejected=True).values_list("record_id", flat=True))
            names = [_squash(n) for n in _name_options(contact)]
            rec = cust_index.exact(names)
            if rec and rec.pk not in rejected:
                _save("contact", contact, rec, QbdMatch.How.EXACT)
                stats["customers"] += 1
                continue
            rec = cust_index.close(names)
            if rec and rec.pk not in rejected:
                if not QbdMatch.objects.filter(contact=contact, record=rec).exists():
                    _save("contact", contact, rec, QbdMatch.How.CLOSE)
                    stats["customers_suggested"] += 1
                continue
            for rec in cust_index.maybe(names, exclude=rejected):
                if not QbdMatch.objects.filter(contact=contact, record=rec).exists():
                    _save("contact", contact, rec, QbdMatch.How.MAYBE)
                    stats["customers_suggested"] += 1
        matched = {m.contact_id: m.record for m in QbdMatch.objects.filter(contact__isnull=False, confirmed=True).select_related("record")}
        label_for = _job_label()
        for job in Job.objects.filter(primary_contact_id__in=matched.keys()).exclude(stage__key__in=CLOSED_KEYS).select_related("primary_contact").iterator(chunk_size=500):
            if QbdMatch.objects.filter(job=job, confirmed=True).exists():
                continue
            parent = matched[job.primary_contact_id]
            pool = jobs_by_parent.get(parent.full_name, [])
            idx = _Index(pool)
            rejected = set(QbdMatch.objects.filter(job=job, rejected=True).values_list("record_id", flat=True))
            want = [_squash(job_name(job, label_for))]
            rec = idx.exact(want)
            if rec and rec.pk not in rejected:
                _save("job", job, rec, QbdMatch.How.EXACT)
                stats["jobs"] += 1
                continue
            rec = idx.close(want)
            if rec and rec.pk not in rejected:
                if not QbdMatch.objects.filter(job=job, record=rec).exists():
                    _save("job", job, rec, QbdMatch.How.CLOSE)
                    stats["jobs_suggested"] += 1
                continue
            for rec in idx.maybe(want, exclude=rejected):
                if not QbdMatch.objects.filter(job=job, record=rec).exists():
                    _save("job", job, rec, QbdMatch.How.MAYBE)
                    stats["jobs_suggested"] += 1
        _match_vendors(stats)
    return stats


VENDOR_TARGETS = (("supplier", Supplier, "name"), ("subcontractor", Subcontractor, "company"))


def _vendor_rows():
    """[(kind, object, name)] for every supplier and every active subcontractor."""
    for kind, model, attr in VENDOR_TARGETS:
        qs = model.objects.all() if kind == "supplier" else model.objects.filter(active=True)
        for obj in qs.order_by("pk"):
            yield kind, obj, getattr(obj, attr)


def _match_vendors(stats):
    records = list(QbdRecord.objects.filter(kind="vendor", active=True))
    if not records:
        return
    index = _Index(records)
    for kind, obj, name in _vendor_rows():
        field = kind
        if QbdMatch.objects.filter(**{field: obj, "confirmed": True}).exists():
            continue
        rejected = set(QbdMatch.objects.filter(**{field: obj, "rejected": True}).values_list("record_id", flat=True))
        names = [_squash(name)]
        rec = index.exact(names)
        if rec and rec.pk not in rejected:
            _save(kind, obj, rec, QbdMatch.How.EXACT)
            stats["vendors"] += 1
            continue
        rec = index.close(names)
        if rec and rec.pk not in rejected:
            if not QbdMatch.objects.filter(**{field: obj, "record": rec}).exists():
                _save(kind, obj, rec, QbdMatch.How.CLOSE)
                stats["vendors_suggested"] += 1
            continue
        for rec in index.maybe(names, exclude=rejected):
            if not QbdMatch.objects.filter(**{field: obj, "record": rec}).exists():
                _save(kind, obj, rec, QbdMatch.How.MAYBE)
                stats["vendors_suggested"] += 1


def pick(kind, obj_id, text, user):
    """The owner picks the QuickBooks record by hand, by typing part of its name. Needs exactly one hit; otherwise says which names it found."""
    from django.core.exceptions import PermissionDenied, ValidationError
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    text = (text or "").strip()
    if len(text) < 2:
        raise ValidationError("Type part of the name QuickBooks uses.")
    pool = QbdRecord.objects.filter(kind="customer", active=True)
    if kind in ("supplier", "subcontractor"):
        target = (Supplier if kind == "supplier" else Subcontractor).objects.get(pk=obj_id)
        pool = QbdRecord.objects.filter(kind="vendor", active=True)
    elif kind == "contact":
        target = Contact.objects.get(pk=obj_id)
        pool = pool.filter(parent_name="")
    else:
        target = Job.objects.select_related("primary_contact").get(pk=obj_id)
        parent = QbdMatch.objects.filter(contact=target.primary_contact, confirmed=True, rejected=False).select_related("record").first()
        if parent is None:
            raise ValidationError("Match the customer first; the job is picked from the jobs under that customer.")
        pool = pool.filter(parent_name=parent.record.full_name)
    words = text.lower().split()
    q = Q()
    for w in words:
        q &= Q(full_name__icontains=w) | Q(name__icontains=w)
    hits = list(pool.filter(q)[:60])                      # the database does the searching; 90,000 records are never loaded
    exact = [r for r in hits if (r.name or "").lower() == text.lower() or (r.full_name or "").lower() == text.lower()]
    if len(exact) == 1:
        hits = exact
    if not hits and kind == "job":
        eq = Q()
        for w in words:
            eq &= Q(full_name__icontains=w) | Q(name__icontains=w)
        elsewhere = list(QbdRecord.objects.filter(eq, kind="customer", active=True).exclude(parent_name="")[:5])
        if elsewhere:
            raise ValidationError("Not under this customer, but QuickBooks has: " + "; ".join(r.full_name for r in elsewhere[:5]) + ". If that is the right one, the Topside customer is matched to a different QuickBooks customer than you expected.")
    if not hits:
        raise ValidationError(f'QuickBooks has nothing called "{text}"{" under that customer" if kind == "job" else ""}. Check the spelling, and that the Web Connector has run since you added it.')
    if len(hits) > 1:
        raise ValidationError("More than one fits: " + "; ".join((r.full_name or r.name) for r in hits[:6]) + (" ..." if len(hits) > 6 else "") + ". Type more of the name.")
    rec = hits[0]
    field = kind if kind in ("contact", "supplier", "subcontractor") else "job"
    with transaction.atomic():
        QbdMatch.objects.filter(**{field: target}).delete()
        QbdMatch.objects.create(**{field: target}, record=rec, how=QbdMatch.How.MANUAL, confirmed=True, decided_by=user)
    return target, rec


def counts():
    """What QuickBooks has actually sent, so a missing job can be told from a list that is incomplete."""
    r = QbdRecord.objects.filter(kind="customer").aggregate(all=Count("pk"), top=Count("pk", filter=Q(parent_name="")), inactive=Count("pk", filter=Q(active=False)))
    return {"all": r["all"], "top": r["top"], "jobs": r["all"] - r["top"], "inactive": r["inactive"]}


def matched_name(contact):
    m = QbdMatch.objects.filter(contact=contact, confirmed=True, rejected=False).select_related("record").first()
    return (m.record.full_name or m.record.name) if m else ""


def details_for(jobs):
    """[(job, names of the QuickBooks jobs under its customer, that QuickBooks customer's name)] for the match page: three queries in all, however many jobs."""
    contact_ids = {j.primary_contact_id for j in jobs}
    parent = {}
    for m in QbdMatch.objects.filter(contact_id__in=contact_ids, confirmed=True, rejected=False).select_related("record").order_by("-pk"):
        parent[m.contact_id] = m.record.full_name or m.record.name
    kids = {}
    for name, child in QbdRecord.objects.filter(kind="customer", active=True, parent_name__in=set(parent.values())).order_by("name").values_list("parent_name", "name"):
        kids.setdefault(name, [])
        if len(kids[name]) < 12:
            kids[name].append(child)
    return [(j, kids.get(parent.get(j.primary_contact_id, ""), []), parent.get(j.primary_contact_id, "")) for j in jobs]


def children_of(contact):
    """The QuickBooks jobs listed under this customer's matched QuickBooks customer (so the office can see what names QuickBooks has)."""
    m = QbdMatch.objects.filter(contact=contact, confirmed=True, rejected=False).select_related("record").first()
    return [r.name for r in QbdRecord.objects.filter(kind="customer", active=True, parent_name=m.record.full_name).order_by("name")[:12]] if m else []


def _job_label():
    from .models import QboConnection
    return QboConnection.current().job_label


def decide(match_id, yes, user):
    from django.core.exceptions import PermissionDenied
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    m = QbdMatch.objects.select_related("contact", "job", "supplier", "subcontractor").get(pk=match_id)
    with transaction.atomic():
        if yes:
            field = next(f for f in ("contact", "job", "supplier", "subcontractor") if getattr(m, f + "_id"))
            QbdMatch.objects.filter(**{field: getattr(m, field)}).exclude(pk=m.pk).filter(confirmed=False).delete()
            m.confirmed, m.rejected, m.decided_by = True, False, user
        else:
            m.confirmed, m.rejected, m.decided_by = False, True, user
        m.save(update_fields=["confirmed", "rejected", "decided_by", "updated_at"])
    return m


def review():
    """Everything the review screen shows: suggestions to decide, and live customers/jobs with no match at all."""
    pending = list(QbdMatch.objects.filter(confirmed=False, rejected=False).select_related("contact", "job__primary_contact", "supplier", "subcontractor", "record").order_by("contact__name", "job__primary_contact__name", "supplier__name", "subcontractor__company", "-id"))
    live = live_contacts()
    done = set(QbdMatch.objects.filter(contact__isnull=False, confirmed=True).values_list("contact_id", flat=True))
    waiting = {m.contact_id for m in pending if m.contact_id}
    no_match = [c for c in live if c.pk not in done and c.pk not in waiting]
    jdone = set(QbdMatch.objects.filter(job__isnull=False, confirmed=True).values_list("job_id", flat=True))
    jwait = {m.job_id for m in pending if m.job_id}
    parents = set(done)
    jobs_no_match = [j for j in Job.objects.filter(primary_contact_id__in=parents).exclude(stage__key__in=CLOSED_KEYS).select_related("primary_contact")
                     if j.pk not in jdone and j.pk not in jwait]
    vdone = set(QbdMatch.objects.filter(confirmed=True).exclude(supplier=None, subcontractor=None).values_list("supplier_id", "subcontractor_id"))
    vdone_s = {a for a, _ in vdone if a}
    vdone_c = {b for _, b in vdone if b}
    vwait = {(m.supplier_id, m.subcontractor_id) for m in pending if m.supplier_id or m.subcontractor_id}
    vendors_no_match = [(kind, obj, name) for kind, obj, name in _vendor_rows()
                        if obj.pk not in (vdone_s if kind == "supplier" else vdone_c) and ((obj.pk, None) if kind == "supplier" else (None, obj.pk)) not in vwait]
    return {
        "vendors_no_match": vendors_no_match, "vendors_done": len(vdone), "has_vendors": QbdRecord.objects.filter(kind="vendor").exists(),
        "pending": pending, "customers_no_match": no_match, "jobs_no_match": jobs_no_match,
        "customers_done": len(done), "jobs_done": len(jdone), "live_customers": live.count(),
    }
