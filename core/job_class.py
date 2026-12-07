"""
Work type and customer type on jobs, and the review screen that fills them in for the jobs we already have.

The old Job type (Retail, Insurance, Repair, Commercial, PMP) is not touched: it still decides the stages, the insurance steps and the
automatic job names. Work type (Re-roof, Repair, General construction, PMP) and Customer type (Residential, Commercial) are separate
labels for reports. Nothing is filled in behind anyone's back except the three cases where the old type already says it for sure
(Repair -> Repair work, PMP -> PMP work, Commercial -> Commercial customer), and only on a new job.

Everything else is a suggestion on the review screen. Someone looks, then applies.

Pure data layer (no HTML) so it can be unit-tested.
"""
from decimal import Decimal, InvalidOperation

from django.db.models import Q
from django.utils import timezone

from .models import EstimateLine, Job

W, C = Job.WorkType, Job.CustomerType
MAX_BULK = 2000
PAGE = 50
EMERGENCY_PRICE_CENTS = 50_000          # r405: an emergency tarp is always $500


def emergency_price(work_type, contract_cents):
    """r405: the contract total an emergency tarp job should carry: $500 when nothing else was entered."""
    if work_type == W.EMERGENCY and not contract_cents:
        return EMERGENCY_PRICE_CENTS
    return contract_cents

# What the old type tells us. "sure" parts are filled on new jobs; the rest are only suggested.
SURE = {
    Job.JobType.REPAIR: (W.REPAIR, None),
    Job.JobType.CONSTRUCTION: (W.CONSTRUCTION, None),
    Job.JobType.PMP: (W.PMP, None),
    Job.JobType.COMMERCIAL: (None, C.COMMERCIAL),
}
GUESS = {
    Job.JobType.RETAIL: (W.REROOF, C.RESIDENTIAL),
    Job.JobType.INSURANCE: (W.REROOF, C.RESIDENTIAL),
    Job.JobType.REPAIR: (W.REPAIR, C.RESIDENTIAL),
    Job.JobType.CONSTRUCTION: (W.CONSTRUCTION, C.RESIDENTIAL),
    Job.JobType.COMMERCIAL: (W.REROOF, C.COMMERCIAL),
    Job.JobType.PMP: (W.PMP, None),
}

# Words on an estimate that say what the work really was.
REROOF_WORDS = ("tear-off", "tear off", "tearoff", "re-roof", "reroof", "re roof", "roof replacement", "replace roof", "full replacement")
REPAIR_WORDS = ("repair", "patch", "leak", "reseal", "re-seal")


class ReviewError(Exception):
    """Something the person can fix; the message is shown to them."""


def sure_for(job_type):
    """(work, customer) the old type settles by itself; each may be None."""
    return SURE.get(job_type, (None, None))


def job_type_for(work_type, customer_type, insurance):
    """r396: the stored (old) job type from what the job form asks: Job type, Residential or Commercial, and Insurance claim.
    Insurance wins (it brings the insurance stages); then PMP and Repair; then a commercial customer; then General construction; else a re-roof."""
    if insurance:
        return Job.JobType.INSURANCE
    if work_type == W.PMP:
        return Job.JobType.PMP
    if work_type in (W.REPAIR, W.EMERGENCY):           # r405: an emergency tarp follows the repair stages
        return Job.JobType.REPAIR
    if customer_type == C.COMMERCIAL:
        return Job.JobType.COMMERCIAL
    if work_type == W.CONSTRUCTION:
        return Job.JobType.CONSTRUCTION
    return Job.JobType.RETAIL


def form_values(job):
    """(work, customer, insurance) to show on the job form: what the job has, else the best guess from its stored type."""
    gw, gc = GUESS.get(job.job_type, (None, None))
    work = job.work_type or (gw.value if gw else "")
    cust = job.customer_type or (gc.value if gc else C.RESIDENTIAL.value)
    return work, cust, job.job_type == Job.JobType.INSURANCE


def fill_new_job(job):
    """Called when a job is first saved: set only what the old type settles, and only where nothing was chosen."""
    work, cust = sure_for(job.job_type)
    if work and not job.work_type:
        job.work_type = work
    if cust and not job.customer_type:
        job.customer_type = cust


def estimate_hint(descriptions):
    """'reroof', 'repair' or '' from the wording on a job's estimate lines."""
    text = " ".join(descriptions).lower()
    re_hit = any(w in text for w in REROOF_WORDS)
    rp_hit = any(w in text for w in REPAIR_WORDS)
    if re_hit and not rp_hit:
        return W.REROOF.value
    if rp_hit and not re_hit:
        return W.REPAIR.value
    return ""


def suggest(job_type, descriptions=()):
    """-> (work, customer, why). Empty strings where there is no suggestion."""
    gw, gc = GUESS.get(job_type, (None, None))
    work, cust, why = (gw.value if gw else ""), (gc.value if gc else ""), ""
    sw, sc = sure_for(job_type)
    if sw or sc:
        why = "The job type says so."
    elif gw:
        why = "A guess from the job type."
    hint = estimate_hint(descriptions)
    if hint and job_type in (Job.JobType.RETAIL, Job.JobType.INSURANCE, Job.JobType.COMMERCIAL) and hint != work:
        work, why = hint, "The estimate wording says " + ("repair." if hint == W.REPAIR else "re-roof.")
    elif hint and hint == work and not (sw or sc):
        why = "The job type and the estimate wording agree."
    return work, cust, why


# --------------------------------------------------------------------------
# Filters
# --------------------------------------------------------------------------
def _money(text):
    text = (text or "").replace("$", "").replace(",", "").strip()
    if not text:
        return None
    try:
        return int((Decimal(text) * 100).to_integral_value())
    except InvalidOperation:
        raise ReviewError(f"'{text}' is not a dollar amount.")


def _year(text):
    text = (text or "").strip()
    if not text:
        return None
    if not (text.isdigit() and len(text) == 4 and 1990 <= int(text) <= 2100):
        raise ReviewError(f"'{text}' is not a year. Use four digits, like 2025.")
    return int(text)


def filters_from(params):
    """Clean the filter box values (a dict-like, e.g. request.GET). Raises ReviewError for a value that can't be used."""
    get = lambda k: (params.get(k) or "").strip()                                   # noqa: E731
    f = {
        "show": get("show") or "blank", "jtype": get("jtype"), "work": get("work"), "customer": get("customer"),
        "q": get("q"), "words": get("words"), "min": get("min"), "max": get("max"), "year": get("year"),
    }
    if f["show"] not in ("blank", "all"):
        f["show"] = "blank"
    if f["jtype"] and f["jtype"] not in dict(Job.JobType.choices):
        raise ReviewError("Pick a job type from the list.")
    if f["work"] and f["work"] not in dict(Job.WorkType.choices):
        raise ReviewError("Pick a work type from the list.")
    if f["customer"] and f["customer"] not in dict(Job.CustomerType.choices):
        raise ReviewError("Pick a customer type from the list.")
    f["_min"], f["_max"], f["_year"] = _money(f["min"]), _money(f["max"]), _year(f["year"])
    if f["_min"] is not None and f["_max"] is not None and f["_min"] > f["_max"]:
        raise ReviewError("The smallest contract is more than the largest. Swap them.")
    return f


def matching(f):
    """Jobs that fit the filters, newest first."""
    jobs = Job.objects.all()
    if f["show"] == "blank":
        jobs = jobs.filter(Q(work_type="") | Q(customer_type=""))
    if f["jtype"]:
        jobs = jobs.filter(job_type=f["jtype"])
    if f["work"]:
        jobs = jobs.filter(work_type=f["work"])
    if f["customer"]:
        jobs = jobs.filter(customer_type=f["customer"])
    for word in f["q"].split():
        jobs = jobs.filter(Q(job_number__icontains=word) | Q(name__icontains=word) | Q(primary_contact__name__icontains=word)
                           | Q(site__address__icontains=word) | Q(site__city__icontains=word))
    if f["words"]:
        # every comma-separated phrase must show on some estimate line of the job ("tear-off, squares")
        for phrase in [p.strip() for p in f["words"].split(",") if p.strip()]:
            ids = EstimateLine.objects.filter(description__icontains=phrase).values("estimate__job_id")
            jobs = jobs.filter(pk__in=ids)
    if f["_min"] is not None:
        jobs = jobs.filter(contract_total_cents__gte=f["_min"])
    if f["_max"] is not None:
        jobs = jobs.filter(contract_total_cents__lte=f["_max"])
    if f["_year"]:
        jobs = jobs.filter(created_at__year=f["_year"])
    return jobs.select_related("primary_contact", "site").order_by("-created_at", "-pk").distinct()


def descriptions_for(job_ids):
    """{job_id: [estimate line descriptions]} for a page of jobs, in one query."""
    out = {}
    for jid, text in EstimateLine.objects.filter(estimate__job_id__in=job_ids).values_list("estimate__job_id", "description"):
        out.setdefault(jid, []).append(text)
    return out


# --------------------------------------------------------------------------
# Applying
# --------------------------------------------------------------------------
def _clean(work, customer):
    work, customer = (work or "").strip(), (customer or "").strip()
    if work and work not in dict(Job.WorkType.choices):
        raise ReviewError("That work type is not on the list. Refresh the page.")
    if customer and customer not in dict(Job.CustomerType.choices):
        raise ReviewError("That customer type is not on the list. Refresh the page.")
    return work, customer


def apply_rows(rows):
    """rows = [(job_id, work, customer)]. A blank value leaves that field alone. Returns the number of jobs changed."""
    changed = 0
    for jid, work, customer in rows:
        work, customer = _clean(work, customer)
        if not (work or customer):
            continue
        job = Job.objects.filter(pk=jid).first()
        if not job:
            continue
        before = (job.work_type, job.customer_type)
        job.work_type, job.customer_type = work or job.work_type, customer or job.customer_type
        if (job.work_type, job.customer_type) != before:
            job.save(update_fields=["work_type", "customer_type", "updated_at"])
            changed += 1
    return changed


def apply_bulk(job_ids, work, customer):
    """The same values for every chosen job. Blank leaves that field alone."""
    work, customer = _clean(work, customer)
    if not (work or customer):
        raise ReviewError("Pick a work type or a customer type to apply.")
    if len(job_ids) > MAX_BULK:
        raise ReviewError(f"That is more than {MAX_BULK} jobs at once. Narrow the filters first.")
    changed = 0
    for job in Job.objects.filter(pk__in=job_ids):
        new_w, new_c = work or job.work_type, customer or job.customer_type
        if (new_w, new_c) != (job.work_type, job.customer_type):
            job.work_type, job.customer_type = new_w, new_c
            job.save(update_fields=["work_type", "customer_type", "updated_at"])
            changed += 1
    return changed


def apply_bulk_all(f, work, customer, only_blank=True):
    """The same work type / customer type for EVERY job that matches the filters, however many (no limit). With only_blank (the default),
    a value already set is kept. Returns the number of jobs changed."""
    work, customer = _clean(work, customer)
    if not (work or customer):
        raise ReviewError("Pick a work type or a customer type to apply.")
    ids = matching(f).values("pk")
    stamp = timezone.now()
    todo = Q(pk__in=[])
    if work:
        todo |= Q(work_type="") if only_blank else ~Q(work_type=work)
    if customer:
        todo |= Q(customer_type="") if only_blank else ~Q(customer_type=customer)
    qs = Job.objects.filter(pk__in=ids).filter(todo)
    changed = qs.count()
    if work:
        (qs.filter(work_type="") if only_blank else qs).update(work_type=work, updated_at=stamp)
    if customer:
        (Job.objects.filter(pk__in=ids, customer_type="") if only_blank else Job.objects.filter(pk__in=ids)).update(customer_type=customer, updated_at=stamp)
    return changed


def apply_sure(f):
    """Fill the blanks the old job type settles by itself (see SURE) on every job that matches the filters, however many there are
    (one update per old type, no 2000 limit). Returns the number of jobs changed."""
    ids = matching(f).values("pk")
    stamp = timezone.now()
    todo = Q(pk__in=[])
    for jtype, (work, cust) in SURE.items():
        if work:
            todo |= Q(job_type=jtype, work_type="")
        if cust:
            todo |= Q(job_type=jtype, customer_type="")
    changed = Job.objects.filter(pk__in=ids).filter(todo).count()
    for jtype, (work, cust) in SURE.items():
        base = Job.objects.filter(pk__in=ids, job_type=jtype)
        if work:
            base.filter(work_type="").update(work_type=work, updated_at=stamp)
        if cust:
            base.filter(customer_type="").update(customer_type=cust, updated_at=stamp)
    return changed


def counts():
    """For the top of the page."""
    total = Job.objects.count()
    done = Job.objects.exclude(work_type="").exclude(customer_type="").count()
    return {"total": total, "done": done, "left": total - done}


def year_choices():
    now = timezone.localdate().year
    return [str(y) for y in range(now, now - 8, -1)]
