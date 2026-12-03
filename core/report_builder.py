"""
Report builder: pick what to report on (jobs in any stage, estimates, invoices, customers, prospects, tasks), add filters, choose columns, sort, group, save, download.

Each subject lists its fields once (label, kind, database path). Filters are checked against that list, so only known fields and
operators ever reach the database. A saved report is just its cleaned query string. Pure data layer (no HTML) so it can be tested.
"""
import csv
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from urllib.parse import urlencode

from django.db.models import BooleanField, Count, DecimalField, DurationField, ExpressionWrapper, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Round
from django.utils import timezone

from .models import Contact, Employee, Estimate, EstimateLine, Invoice, InvoiceLine, Job, JobHold, JobPhase, MaterialOrder, Payment, Property, Prospect, StageDefinition, Task

MAX_SCREEN = 500
MAX_CSV = 50000

OPS = {
    "text": [("contains", "contains"), ("eq", "is exactly"), ("ne", "is not"), ("blank", "is blank"), ("filled", "is filled in")],
    "num": [("eq", "="), ("gte", "at least"), ("lte", "at most"), ("blank", "is blank"), ("filled", "is filled in")],
    "money": [("eq", "="), ("gte", "at least"), ("lte", "at most"), ("blank", "is blank"), ("filled", "is filled in")],
    "date": [("on", "on"), ("after", "on or after"), ("before", "on or before"), ("last", "in the last (days)"), ("blank", "is blank"), ("filled", "is filled in")],
    "choice": [("is", "is"), ("isnot", "is not")],
    "bool": [("yes", "is yes"), ("no", "is no")],
}
NO_VALUE = {"blank", "filled", "yes", "no"}


def _f(label, kind, orm, **kw):
    return {"label": label, "kind": kind, "orm": orm, **kw}


def _stage_choices():
    return [(s.key, s.label) for s in StageDefinition.objects.all()]


def _rep_choices():
    return [(str(e.pk), e.name) for e in Employee.objects.order_by("name")]


def _anyone_on_job(raw):
    """r394: the job's Estimator, Project manager, an inspector, or anyone added on the job page (core/job_team.py)."""
    from . import job_team
    return job_team.jobs_with(int(raw)) if str(raw).isdigit() else Q(pk__in=[])


def _job_fields():
    return {
        "number": _f("Job number", "text", "job_number"), "name": _f("Job name", "text", "name"),
        "customer": _f("Customer", "text", "primary_contact__name"), "phone": _f("Customer phone", "text", "primary_contact__phone"),
        "address": _f("Address", "text", "site__address"), "city": _f("City", "text", "site__city"), "zip": _f("ZIP", "text", "site__zip_code"),
        "type": _f("Job type", "choice", "job_type", choices=lambda: list(Job.JobType.choices)),
        "stage": _f("Stage", "choice", "stage__key", show="stage__label", choices=_stage_choices),
        "rep": _f("Estimator", "choice", "sales_rep_id", show="sales_rep__name", choices=_rep_choices),
        "pm": _f("Project manager", "choice", "project_manager_id", show="project_manager__name", choices=_rep_choices),
        "source": _f("Lead source", "text", "lead_source"),
        "contract": _f("Contract total", "money", "contract_total_cents"), "qbo_cost": _f("QuickBooks cost", "money", "qbo_cost_cents"),
        "anyone": _f("Anyone on the job (any role)", "choice", "pk", choices=_rep_choices, nocol=True, q=_anyone_on_job),
        "created": _f("Created", "date", "created_at", dt=True), "sold": _f("Sold on", "date", "sold_at"), "completed": _f("Completed on", "date", "completed_at"),
        "waiting": _f("Waiting on something", "bool", "is_waiting"),
        "waiting_for": _f("Waiting on", "choice", "hold_reason", choices=lambda: list(JobHold.Reason.choices)),
        "waiting_note": _f("Waiting details", "text", "hold_note"),
        "waiting_since": _f("Waiting since", "date", "hold_since", dt=True), "waiting_until": _f("Expected to clear", "date", "hold_expected"),
    }


def _jobs_qs():
    open_hold = JobHold.objects.filter(job=OuterRef("pk"), cleared_at__isnull=True).order_by("-started_at")
    return Job.objects.annotate(
        hold_reason=Subquery(open_hold.values("reason")[:1]), hold_note=Subquery(open_hold.values("note")[:1]),
        hold_since=Subquery(open_hold.values("started_at")[:1]), hold_expected=Subquery(open_hold.values("expected_on")[:1]),
        is_waiting=ExpressionWrapper(Q(hold_reason__isnull=False), output_field=BooleanField()))


def _estimate_fields():
    return {
        "number": _f("Job number", "text", "job__job_number"), "customer": _f("Customer", "text", "job__primary_contact__name"),
        "address": _f("Address", "text", "job__site__address"),
        "jtype": _f("Job type", "choice", "job__job_type", choices=lambda: list(Job.JobType.choices)),
        "rep": _f("Estimator", "choice", "job__sales_rep_id", show="job__sales_rep__name", choices=_rep_choices),
        "version": _f("Version", "num", "version"),
        "tier": _f("Option", "choice", "tier", choices=lambda: list(Estimate.Tier.choices)),
        "status": _f("Status", "choice", "status", choices=lambda: list(Estimate.Status.choices)),
        "amount": _f("Amount before tax", "money", "subtotal_c"), "cost": _f("Estimated cost", "money", "cost_c"),
        "sent": _f("Sent", "date", "sent_at", dt=True), "accepted": _f("Accepted", "date", "accepted_at", dt=True),
        "declined": _f("Declined", "date", "declined_at", dt=True), "created": _f("Created", "date", "created_at", dt=True),
    }


def _prospect_fields():
    return {
        "name": _f("Name", "text", "name"), "phone": _f("Phone", "text", "phone"), "email": _f("Email", "text", "email"),
        "city": _f("City", "text", "city"), "source": _f("Source", "text", "source"),
        "interest": _f("Looking for", "choice", "interest", choices=lambda: list(Job.JobType.choices)),
        "status": _f("Status", "choice", "status", choices=lambda: list(Prospect.Status.choices)),
        "rep": _f("Assigned to", "choice", "assigned_to_id", show="assigned_to__name", choices=_rep_choices, assign=True),
        "reached": _f("Reached them", "bool", "contact_verified"), "property": _f("Property confirmed", "bool", "address_verified"),
        "decider": _f("Decision maker", "bool", "decision_maker"),
        "created": _f("Added", "date", "created_at", dt=True), "followup": _f("Follow up on", "date", "follow_up_on"),
        "converted": _f("Became a customer", "date", "converted_at", dt=True),
        "days": _f("Days to convert", "num", "days_to_convert", nofilter=True),
    }


def _task_fields():
    return {
        "title": _f("Task", "text", "title"), "notes": _f("Notes", "text", "notes"),
        "job": _f("Job number", "text", "job__job_number"), "customer": _f("Customer", "text", "job__primary_contact__name"), "address": _f("Address", "text", "job__site__address"),
        "stage": _f("Job stage", "choice", "job__stage__key", choices=_stage_choices),
        "rep": _f("Assigned to", "choice", "assigned_to_id", show="assigned_to__name", choices=_rep_choices, assign=True),
        "due": _f("Due", "date", "due_on"), "done": _f("Finished", "bool", "is_done"), "late": _f("Overdue", "bool", "is_late"),
        "finished": _f("Finished on", "date", "done_at", dt=True), "created": _f("Added", "date", "created_at", dt=True),
        "template": _f("From template", "text", "from_item__template__name"),
        "repeat": _f("Repeats", "choice", "repeat", choices=lambda: [c for c in Task.Repeat.choices if c[0]]),
    }


def _tasks_qs():
    return Task.objects.annotate(
        is_done=ExpressionWrapper(Q(done_at__isnull=False), output_field=BooleanField()),
        is_late=ExpressionWrapper(Q(done_at__isnull=True, due_on__lt=timezone.localdate()), output_field=BooleanField()))


def _supplier_choices():
    from .models import Supplier
    return [(str(x.pk), x.name) for x in Supplier.objects.order_by("name")]


def _order_fields():
    return {
        "po": _f("PO number", "text", "po_number"), "number": _f("Job number", "text", "job__job_number"), "customer": _f("Customer", "text", "job__primary_contact__name"),
        "address": _f("Address", "text", "job__site__address"),
        "supplier": _f("Supplier", "choice", "supplier_id", show="supplier__name", choices=_supplier_choices),
        "status": _f("Status", "choice", "status", choices=lambda: list(MaterialOrder.Status.choices)),
        "due": _f("Delivery date", "date", "delivery_date"), "promised": _f("First promised date", "date", "promised_date"), "window": _f("Delivery window", "text", "delivery_window"),
        "placed": _f("Placed", "date", "placed_at", dt=True), "confirmed": _f("Confirmed", "date", "confirmed_at", dt=True), "delivered": _f("Delivered", "date", "delivered_at", dt=True),
        "confirmation": _f("Supplier confirmation #", "text", "confirmation_no"),
        "open": _f("Not delivered yet", "bool", "is_open"), "late": _f("Late", "bool", "is_late"),
    }


def _orders_qs():
    today = timezone.localdate()
    return MaterialOrder.objects.annotate(
        is_open=ExpressionWrapper(~Q(status="delivered"), output_field=BooleanField()),
        is_late=ExpressionWrapper(Q(delivery_date__lt=today) & ~Q(status__in=["delivered", "draft"]), output_field=BooleanField()))


def _phase_fields():
    return {
        "number": _f("Job number", "text", "job__job_number"), "customer": _f("Customer", "text", "job__primary_contact__name"), "address": _f("Address", "text", "job__site__address"),
        "jtype": _f("Job type", "choice", "job__job_type", choices=lambda: list(Job.JobType.choices)),
        "stage": _f("Job stage", "choice", "job__stage__key", choices=_stage_choices),
        "phase": _f("Phase", "text", "name"), "start": _f("Planned start", "date", "start_on"), "end": _f("Planned end", "date", "end_on"),
        "percent": _f("Percent done", "num", "percent"), "astart": _f("Actually started", "date", "actual_start"), "aend": _f("Actually finished", "date", "actual_end"),
        "done": _f("Finished", "bool", "is_done"), "late": _f("Late", "bool", "is_late"), "milestone": _f("Milestone", "bool", "milestone"),
    }


def _phases_qs():
    today = timezone.localdate()
    return JobPhase.objects.annotate(
        is_done=ExpressionWrapper(Q(percent__gte=100), output_field=BooleanField()),
        is_late=ExpressionWrapper(Q(percent__lt=100) & (Q(end_on__lt=today) | (Q(start_on__lt=today) & Q(percent=0))), output_field=BooleanField()))


def _estimates_qs():
    line = EstimateLine.objects.filter(estimate=OuterRef("pk")).order_by().values("estimate")
    dec = DecimalField(max_digits=20, decimal_places=2)
    amount = Sum(ExpressionWrapper(F("quantity") * F("unit_price_cents"), output_field=dec))
    cost = Sum(ExpressionWrapper(F("quantity") * F("unit_cost_cents"), output_field=dec))
    return Estimate.objects.annotate(
        subtotal_c=Coalesce(Subquery(line.annotate(t=amount).values("t"), output_field=dec), Value(Decimal(0)), output_field=dec),
        cost_c=Coalesce(Subquery(line.annotate(t=cost).values("t"), output_field=dec), Value(Decimal(0)), output_field=dec))


def _invoice_fields():
    return {
        "number": _f("Invoice no.", "num", "pk", fmt=lambda v: f"INV-{int(v):04d}"),
        "job": _f("Job number", "text", "job__job_number"), "customer": _f("Customer", "text", "job__primary_contact__name"),
        "address": _f("Address", "text", "job__site__address"),
        "jtype": _f("Job type", "choice", "job__job_type", choices=lambda: list(Job.JobType.choices)),
        "rep": _f("Estimator", "choice", "job__sales_rep_id", show="job__sales_rep__name", choices=_rep_choices),
        "kind": _f("Kind", "choice", "kind", choices=lambda: list(Invoice.Kind.choices)),
        "status": _f("Status", "choice", "status", choices=lambda: list(Invoice.Status.choices)),
        "sent": _f("Sent", "date", "sent_at", dt=True), "due": _f("Due", "date", "due_date"), "created": _f("Created", "date", "created_at", dt=True),
        "subtotal": _f("Subtotal", "money", "subtotal_c"), "total": _f("Total with tax", "money", "total_c"),
        "paid": _f("Paid", "money", "paid_c"), "balance": _f("Balance due", "money", "balance_c"),
        "qbo": _f("QuickBooks id", "text", "qbo_id"),
    }


def _contact_fields():
    return {
        "name": _f("Name", "text", "name"), "phone": _f("Phone", "text", "phone"), "email": _f("Email", "text", "email"),
        "source": _f("Source", "text", "source"), "created": _f("Added", "date", "created_at", dt=True),
        "address": _f("First address", "text", "first_address"), "city": _f("City", "text", "first_city"), "zip": _f("ZIP", "text", "first_zip"),
        "properties": _f("Properties", "num", "properties_n"), "jobs": _f("Jobs", "num", "jobs_n"), "contract": _f("Contract total, all jobs", "money", "jobs_total"),
        "notext": _f("Do not text", "bool", "sms_opt_out"), "qbo": _f("QuickBooks id", "text", "qbo_id"),
    }


def _invoices_qs():
    dec = DecimalField(max_digits=20, decimal_places=2)
    lines = InvoiceLine.objects.filter(invoice=OuterRef("pk")).order_by().values("invoice").annotate(
        t=Sum(ExpressionWrapper(F("quantity") * F("unit_price_cents"), output_field=dec))).values("t")
    pays = Payment.objects.filter(invoice=OuterRef("pk")).order_by().values("invoice").annotate(t=Sum("amount_cents")).values("t")
    zero = Value(Decimal(0), output_field=dec)
    return (Invoice.objects.annotate(subtotal_c=Coalesce(Subquery(lines, output_field=dec), zero, output_field=dec),
                                     paid_c=Coalesce(Subquery(pays, output_field=dec), zero, output_field=dec))
            .annotate(total_c=Round(ExpressionWrapper(F("subtotal_c") * (1 + F("tax_rate")), output_field=dec), 0))
            .annotate(balance_c=ExpressionWrapper(F("total_c") - F("paid_c"), output_field=dec)))


def _contacts_qs():
    dec = DecimalField(max_digits=20, decimal_places=2)
    first = Property.objects.filter(contact=OuterRef("pk")).order_by("id")
    total = Job.objects.filter(primary_contact=OuterRef("pk")).order_by().values("primary_contact").annotate(t=Sum("contract_total_cents")).values("t")
    return Contact.objects.annotate(
        jobs_n=Count("jobs", distinct=True), properties_n=Count("properties", distinct=True),
        jobs_total=Coalesce(Subquery(total, output_field=dec), Value(Decimal(0), output_field=dec), output_field=dec),
        first_address=Subquery(first.values("address")[:1]), first_city=Subquery(first.values("city")[:1]), first_zip=Subquery(first.values("zip_code")[:1]))


def _prospects_qs():
    return Prospect.objects.annotate(days_to_convert=ExpressionWrapper(F("converted_at") - F("created_at"), output_field=DurationField()))


SUBJECTS = {
    "jobs": {"label": "Jobs (any stage)", "perm": "job", "fields": _job_fields, "qs": _jobs_qs, "sum": ["contract"],
             "default_cols": ["number", "customer", "address", "type", "stage", "rep", "contract", "sold"], "default_sort": "created", "numberfield": "number",
             "groups": ["stage", "type", "rep", "pm", "source", "city", "waiting_for"]},
    "estimates": {"label": "Estimates", "perm": "estimate", "fields": _estimate_fields, "qs": _estimates_qs, "sum": ["amount", "cost"],
                  "default_cols": ["number", "customer", "version", "tier", "status", "amount", "sent", "accepted", "rep"], "default_sort": "sent",
                  "groups": ["status", "jtype", "rep", "tier"]},
    "invoices": {"label": "Invoices", "perm": "invoice", "fields": _invoice_fields, "qs": _invoices_qs, "sum": ["total", "paid", "balance"],
                 "default_cols": ["number", "job", "customer", "kind", "status", "sent", "due", "total", "paid", "balance"], "default_sort": "created",
                 "groups": ["status", "kind", "jtype", "rep"]},
    "customers": {"label": "Customers", "perm": "contact", "fields": _contact_fields, "qs": _contacts_qs, "sum": ["contract"],
                  "default_cols": ["name", "phone", "email", "city", "source", "jobs", "contract", "created"], "default_sort": "created",
                  "groups": ["source", "city"]},
    "prospects": {"label": "Prospects", "perm": "prospect", "fields": _prospect_fields, "qs": _prospects_qs, "sum": [],
                  "default_cols": ["name", "phone", "source", "status", "rep", "created", "followup", "converted"], "default_sort": "created",
                  "groups": ["source", "status", "rep", "interest"]},
    "tasks": {"label": "Tasks", "perm": "task", "fields": _task_fields, "qs": _tasks_qs, "sum": [],
              "default_cols": ["title", "job", "customer", "rep", "due", "done"], "default_sort": "due",
              "groups": ["rep", "done", "stage", "template"]},
    "orders": {"label": "Material orders", "perm": "materialorder", "fields": _order_fields, "qs": _orders_qs, "sum": [],
               "default_cols": ["po", "number", "customer", "supplier", "status", "due", "delivered"], "default_sort": "due",
               "groups": ["supplier", "status", "late"]},
    "phases": {"label": "Project phases", "perm": "jobphase", "fields": _phase_fields, "qs": _phases_qs, "sum": [],
               "default_cols": ["number", "customer", "phase", "start", "end", "percent", "late"], "default_sort": "start",
               "groups": ["jtype", "late", "done", "stage"]},
}

# Ready-made reports (shown as links). Each is just a query string.
PRESETS = [
    ("Prospects to customers, by source", "prospects", {"group": "source"}),
    ("Prospects to customers, by estimator", "prospects", {"group": "rep"}),
    ("Overdue tasks", "tasks", {"ff": ["late"], "fo": ["yes"], "fv": [""], "sort": "due", "dir": "asc"}),
    ("Open tasks by person", "tasks", {"ff": ["done"], "fo": ["no"], "fv": [""], "group": "rep"}),
    ("Prospects still being worked", "prospects", {"ff": ["status"], "fo": ["isnot"], "fv": ["converted"], "sort": "followup", "dir": "asc"}),
    ("Jobs by stage", "jobs", {"group": "stage"}),
    ("Unpaid invoices (balance due)", "invoices", {"ff": ["status", "balance"], "fo": ["is", "gte"], "fv": ["sent", "0.01"], "sort": "due", "dir": "asc"}),
    ("Invoices by status", "invoices", {"group": "status"}),
    ("Customers by source", "customers", {"group": "source"}),
    ("Customers who asked not to be texted", "customers", {"ff": ["notext"], "fo": ["yes"], "fv": [""]}),
    ("Jobs waiting on something", "jobs", {"ff": ["waiting"], "fo": ["yes"], "fv": [""], "sort": "waiting_since", "dir": "asc"}),
    ("Deliveries not made yet", "orders", {"ff": ["open"], "fo": ["yes"], "fv": [""], "sort": "due", "dir": "asc"}),
    ("Late deliveries", "orders", {"ff": ["late"], "fo": ["yes"], "fv": [""], "sort": "due", "dir": "asc"}),
    ("Orders by supplier", "orders", {"group": "supplier"}),
    ("Project phases behind schedule", "phases", {"ff": ["late"], "fo": ["yes"], "fv": [""], "sort": "end", "dir": "asc"}),
    ("Lost jobs", "jobs", {"ff": ["stage"], "fo": ["is"], "fv": ["lost"]}),
    ("Open estimates (sent, no answer yet)", "estimates", {"ff": ["status"], "fo": ["is"], "fv": ["sent"], "sort": "sent", "dir": "asc"}),
    ("Estimates by status", "estimates", {"group": "status"}),
]


def preset_query(params, subject):
    out = [("subject", subject)]
    for k, v in params.items():
        out.extend((k, x) for x in (v if isinstance(v, list) else [v]))
    return urlencode(out)


def fields_for(subject):
    return SUBJECTS[subject]["fields"]()


def clean(get):
    """Turn what came in the address into safe choices. `get` is a QueryDict or a dict of lists."""
    def many(k):
        if hasattr(get, "getlist"):
            return get.getlist(k)
        v = get.get(k, [])
        return list(v) if isinstance(v, (list, tuple)) else ([v] if v not in (None, "") else [])

    def getone(k, d=""):
        v = many(k)
        return v[0] if v else d

    subject = getone("subject") if getone("subject") in SUBJECTS else "jobs"
    spec = SUBJECTS[subject]
    fields = fields_for(subject)
    filters = []
    ff, fo, fv = many("ff"), many("fo"), many("fv")
    for i, key in enumerate(ff):
        if key not in fields or fields[key].get("nofilter"):
            continue
        ops = dict(OPS[fields[key]["kind"]])
        op = fo[i] if i < len(fo) and fo[i] in ops else next(iter(ops))
        val = (fv[i] if i < len(fv) else "").strip()[:100]
        if op not in NO_VALUE and not val:
            continue
        filters.append({"field": key, "op": op, "value": "" if op in NO_VALUE else val})
    cols = [c for c in many("c") if c in fields and not fields[c].get("nocol")] or list(spec["default_cols"])
    sort = getone("sort") if getone("sort") in fields and not fields[getone("sort")].get("nocol") else spec["default_sort"]
    direction = "asc" if getone("dir") == "asc" else "desc"
    group = getone("group") if getone("group") in spec["groups"] else ""
    return {"subject": subject, "filters": filters, "cols": cols, "sort": sort, "dir": direction, "group": group}


def to_query(c):
    out = [("subject", c["subject"])]
    for f in c["filters"]:
        out += [("ff", f["field"]), ("fo", f["op"]), ("fv", f["value"])]
    out += [("c", x) for x in c["cols"]] + [("sort", c["sort"]), ("dir", c["dir"])]
    if c["group"]:
        out.append(("group", c["group"]))
    return urlencode(out)


def _condition(spec, op, raw, today):
    """-> Q for one filter, or raise ValueError for a value that does not fit the field."""
    path, kind = spec["orm"], spec["kind"]
    if op == "blank":
        return Q(**{f"{path}__isnull": True}) | (Q(**{path: ""}) if kind == "text" else Q())
    if op == "filled":
        q = Q(**{f"{path}__isnull": False})
        return q & ~Q(**{path: ""}) if kind == "text" else q
    if kind == "bool":
        return Q(**{path: op == "yes"})
    if kind == "text":
        return {"contains": Q(**{f"{path}__icontains": raw}), "eq": Q(**{f"{path}__iexact": raw}), "ne": ~Q(**{f"{path}__iexact": raw})}[op]
    if spec.get("q"):                                                   # a filter that is more than one field (r394)
        q = spec["q"](raw)
        return q if op == "is" else ~q
    if kind == "choice":
        q = Q(**{path: raw})
        return q if op == "is" else ~q
    if kind in ("num", "money"):
        try:
            n = Decimal(raw.replace("$", "").replace(",", ""))
        except InvalidOperation:
            raise ValueError("not a number")
        if kind == "money":
            n = n * 100
        return Q(**{{"eq": path, "gte": f"{path}__gte", "lte": f"{path}__lte"}[op]: n})
    # dates
    p = f"{path}__date" if spec.get("dt") else path
    if op == "last":
        try:
            days = int(raw)
        except ValueError:
            raise ValueError("not a number of days")
        return Q(**{f"{p}__gte": today - timedelta(days=days), f"{p}__lte": today})
    from datetime import date
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        raise ValueError("not a date (use year-month-day)")
    return Q(**{{"on": p, "after": f"{p}__gte", "before": f"{p}__lte"}[op]: d})


def build(c, today=None):
    today = today or timezone.localdate()
    spec = SUBJECTS[c["subject"]]
    fields = fields_for(c["subject"])
    qs = spec["qs"]()
    problems = []
    for f in c["filters"]:
        try:
            qs = qs.filter(_condition(fields[f["field"]], f["op"], f["value"], today))
        except ValueError as e:
            problems.append(f"{fields[f['field']]['label']}: \"{f['value']}\" is {e}, so that filter was skipped.")
    paths = {}
    for key in c["cols"]:
        s = fields[key]
        paths[key] = s.get("show") or s["orm"]
    order = fields[c["sort"]].get("show") or fields[c["sort"]]["orm"]
    qs = qs.order_by(("" if c["dir"] == "asc" else "-") + order, "-pk" if c["dir"] != "asc" else "pk")
    total = qs.count()
    labels = {k: dict(fields[k]["choices"]()) for k in c["cols"] if fields[k]["kind"] == "choice" and fields[k].get("choices") and not fields[k].get("show")}
    rows = []
    assign = [k for k in c["cols"] if fields[k].get("assign")]                  # r392: the Assigned to column can be changed right in the report
    extra = {fields[k]["orm"] for k in assign}
    for obj in qs.values("pk", *(set(paths.values()) | extra))[:MAX_CSV]:
        row = {"pk": obj["pk"], "cells": []}
        if assign:
            row["assign"] = obj[fields[assign[0]]["orm"]]
        for key in c["cols"]:
            row["cells"].append(_show(fields[key], obj[paths[key]], labels.get(key)))
            row.setdefault("raw", {})[key] = obj[paths[key]]
        rows.append(row)
    out = {"assign_key": assign[0] if assign else "", "conf": c, "rows": rows, "total": total, "problems": problems, "fields": fields, "spec": spec, "sums": {}, "today": today}
    for key in spec["sum"]:
        if key in c["cols"]:
            out["sums"][key] = sum(int(r["raw"][key] or 0) for r in rows)
    if c["group"]:
        out["groups"] = _groups(c, rows, qs, fields, spec)
    return out


def _show(spec, v, labels):
    if v is None or v == "":
        return ""
    k = spec["kind"]
    if spec.get("fmt"):
        return spec["fmt"](v)
    if k == "money":
        n = int(v)
        return f"-${abs(n) / 100:,.2f}" if n < 0 else f"${n / 100:,.2f}"
    if k == "bool":
        return "Yes" if v else "No"
    if k == "date":
        return v.date().isoformat() if hasattr(v, "date") else v.isoformat()
    if k == "num" and hasattr(v, "days"):
        return str(round(v.total_seconds() / 86400))
    if labels:
        return labels.get(v, str(v))
    return str(v)


def _groups(c, rows, qs, fields, spec):
    """One line per value of the grouping field: how many, sums, and for prospects how many became customers."""
    gspec = fields[c["group"]]
    path = gspec.get("show") or gspec["orm"]
    names = dict(gspec["choices"]()) if gspec.get("choices") and not gspec.get("show") else {}
    groups = {}
    for obj in qs.values("pk", path, *( [fields[k]["orm"] for k in spec["sum"]] ))[:MAX_CSV]:
        name = _show(gspec, obj[path], names) or "(none)"
        g = groups.setdefault(name, {"name": name, "count": 0, "ids": [], **{k: 0 for k in spec["sum"]}})
        g["count"] += 1
        g["ids"].append(obj["pk"])
        for k in spec["sum"]:
            g[k] += int(obj[fields[k]["orm"]] or 0)
    if c["subject"] == "prospects":
        extra = _conversion(groups)
        for g in groups.values():
            g.update(extra[g["name"]])
    return sorted(groups.values(), key=lambda g: -g["count"])


def _conversion(groups):
    """Prospect conversion numbers for each group: converted, not a fit, still open, the rate, days to convert, and what the new customers bought."""
    allids = [i for g in groups.values() for i in g["ids"]]
    info = {p["pk"]: p for p in Prospect.objects.filter(pk__in=allids).values("pk", "status", "created_at", "converted_at", "converted_contact_id")}
    contacts = {p["converted_contact_id"] for p in info.values() if p["converted_contact_id"]}
    sold = {}
    for j in Job.objects.filter(primary_contact_id__in=contacts, sold_at__isnull=False).exclude(stage__key="lost").values("primary_contact_id", "contract_total_cents"):
        s = sold.setdefault(j["primary_contact_id"], [0, 0])
        s[0] += 1
        s[1] += j["contract_total_cents"] or 0
    out = {}
    for name, g in groups.items():
        ps = [info[i] for i in g["ids"] if i in info]
        conv = [p for p in ps if p["status"] == "converted"]
        days = [round((p["converted_at"] - p["created_at"]).total_seconds() / 86400) for p in conv if p["converted_at"]]
        decided = len(conv) + sum(1 for p in ps if p["status"] == "not_a_fit")
        cust = {p["converted_contact_id"] for p in conv if p["converted_contact_id"]}
        out[name] = {
            "converted": len(conv), "not_a_fit": sum(1 for p in ps if p["status"] == "not_a_fit"),
            "open": sum(1 for p in ps if p["status"] not in ("converted", "not_a_fit")),
            "rate": round(len(conv) / len(ps) * 100, 1) if ps else None, "decided_rate": round(len(conv) / decided * 100, 1) if decided else None,
            "avg_days": round(sum(days) / len(days), 1) if days else None,
            "jobs_sold": sum(sold.get(x, [0, 0])[0] for x in cust), "revenue": sum(sold.get(x, [0, 0])[1] for x in cust),
        }
    return out


def to_csv(report):
    c, fields = report["conf"], report["fields"]
    out = StringIO()
    w = csv.writer(out)
    w.writerow([fields[k]["label"] for k in c["cols"]])
    def safe(t):          # stop a name like '=SUM(...)' from running as a formula in Excel
        return "'" + t if t[:1] in ("=", "+", "@", "\t", "\r") or (t[:1] == "-" and t[1:2] not in "$.0123456789") else t
    for r in report["rows"]:
        w.writerow([safe(x) if isinstance(x, str) else x for x in r["cells"]])
    return out.getvalue()
