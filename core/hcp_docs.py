"""
Bring Housecall Pro's ESTIMATE and INVOICE reports over (r186). History only.

Both reports are thin: no line items, and the invoice report has no totals at all (only "Amount due", which is $0 on every paid
invoice). So:
  Estimates  one estimate per HCP estimate with ONE line holding its total, status from HCP's outcome (won -> Accepted,
             lost -> Declined, open or expired -> No answer). Never "sent": nothing here reaches the follow-up list or the
             customer portal. Estimates never priced (no dollar value) are left out. Needs a job to hang on: the customer's job
             created nearest the estimate's date (within MAX_DAYS); with none, the estimate is listed, not guessed.
  Invoices   only the OPEN ones (with the balance still owed) and the VOIDED ones are created. Paid and canceled invoices carry no
             money in this report, so they are only counted; the QuickBooks import supplies real invoices later.
Safe to run twice: every row is stamped "HCP-<number>" in source_ref and a stamped number is skipped.
Pure data layer: parse_*() read a file, make_*_plan() look jobs up, apply_*() write.
"""
import csv
import re
from collections import Counter
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone

from .models import Contact, Estimate, EstimateLine, Invoice, InvoiceLine, Job

PREFIX = "HCP-"
DAYS_AFTER = 365          # an estimate belongs to the customer's job created on/after it, up to this many days later
DAYS_BEFORE = 90          # ...or, failing that, a job created up to this many days before it
MAX_ROWS = 300_000
SHOW = 40


class DocsFileError(Exception):
    """A file that isn't the report we expected; the message is shown to the person."""


def _money(value):
    text = (value or "").replace("$", "").replace(",", "").strip()
    if not text:
        return 0
    try:
        return int(round(float(text) * 100))
    except ValueError:
        return 0


def _number(value):
    """HCP writes estimate numbers as ="94" so Excel keeps them as text."""
    text = (value or "").strip()
    m = re.fullmatch(r'=?"?(.*?)"?', text)
    return (m.group(1) if m else text).strip()


def _day(value):
    """'2021-01-06T12:00:35-06:00' or '2025-08-13 09:30:23 -0500' -> a date (as written, no timezone shift), or None."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", (value or "").strip())
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def _norm_name(value):
    """'Allison, Sam' = 'Sam Allison': word order and punctuation do not matter."""
    return " ".join(sorted(w for w in re.findall(r"[a-z0-9]+", (value or "").lower()) if w != "and"))


def _rows(stream, needs, what):
    reader = csv.reader(stream)
    header = next(reader, None)
    if not header:
        raise DocsFileError(f"That {what} file is empty.")
    names = {h.strip().lower().lstrip("﻿"): i for i, h in enumerate(header)}
    missing = [n for n in needs if n.lower() not in names]
    if missing:
        raise DocsFileError(f"That doesn't look like the Housecall Pro {what} report. It is missing the column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}.")
    out = []
    for n, row in enumerate(reader):
        if n >= MAX_ROWS:
            raise DocsFileError("That file has more than 300,000 lines.")
        out.append({k: (row[i].strip() if i < len(row) else "") for k, i in names.items()})
    return out


# ---------------------------------------------------------------- estimates
def parse_estimates(stream):
    """-> (rows, counts). Rows are the estimates worth importing; counts say what was left out and why."""
    rows, skipped = [], Counter()
    for r in _rows(stream, ["Estimate #", "Customer name", "Outcome", "Created date"], "estimates"):
        total = _money(r.get("won value")) or _money(r.get("open value")) or _money(r.get("lost value"))
        outcome, status = r["outcome"].lower(), r.get("estimate status", "")
        if total <= 0:
            skipped["never priced (no dollar amount)"] += 1
            continue
        if outcome == "won":
            result = "accepted"
        elif outcome == "lost" and status.lower() != "expired":
            result = "declined"
        else:
            result = "no_answer"
        day = _day(r["created date"])
        rows.append({"num": _number(r["estimate #"])[:50], "name": r["customer name"], "date": day.isoformat() if day else "", "total": total, "result": result,
                     "options": int(r.get("options count") or 0) if (r.get("options count") or "0").isdigit() else 0,
                     "who": r.get("employees", ""), "tags": r.get("estimate tags", "")})
    return rows, dict(skipped)


def _contact_index():
    index = {}
    for pk, name in Contact.objects.values_list("id", "name"):
        index.setdefault(_norm_name(name), []).append(pk)
    jobs = {}
    for j in Job.objects.only("id", "primary_contact_id", "created_at", "job_number", "hcp_id", "name", "contract_total_cents"):
        jobs.setdefault(j.primary_contact_id, []).append(j)
    return index, jobs


def pick_job(theirs, when, total):
    """(job, '') or (None, reason). An estimate comes BEFORE its job, so the earliest job created on or after it (within DAYS_AFTER) is the match;
    only when there is none, the nearest job created shortly before it. Jobs tied on the same day: the one priced at the estimate's total, else the one made first."""
    if not theirs:
        return None, "The customer has no jobs to attach it to."
    if not when:
        return None, "The estimate has no date."
    dated = [(timezone.localtime(j.created_at).date(), j) for j in theirs]
    after = sorted(((d - when).days, j.pk, j) for d, j in dated if 0 <= (d - when).days <= DAYS_AFTER)
    before = sorted(((when - d).days, j.pk, j) for d, j in dated if 0 < (when - d).days <= DAYS_BEFORE)
    pool = after or before
    if not pool:
        return None, f"None of the customer's jobs was created within {DAYS_AFTER} days after the estimate (or {DAYS_BEFORE} days before)."
    best = [t for t in pool if t[0] == pool[0][0]]
    if len(best) > 1:
        priced = [t for t in best if t[2].contract_total_cents == total]
        if len(priced) == 1:
            return priced[0][2], ""
        return sorted(best, key=lambda t: (timezone.localtime(t[2].created_at), t[1]))[0][2], ""      # still tied: the job made first that day
    return pool[0][2], ""


def make_estimate_plan(rows):
    index, jobs = _contact_index()
    have = set(Estimate.objects.filter(source_ref__startswith=PREFIX).values_list("source_ref", flat=True))
    plan = []
    for r in rows:
        row = {**r, "job": None, "job_number": "", "status": "unmatched", "why": ""}
        if PREFIX + r["num"] in have:
            row.update(status="duplicate", why="Already imported.")
        else:
            contacts = index.get(_norm_name(r["name"]), [])
            if not contacts:
                row["why"] = "No customer with that name."
            elif len(contacts) > 1:
                row["why"] = "Several customers share that name."
            else:
                theirs = jobs.get(contacts[0], [])
                when = date.fromisoformat(r["date"]) if r["date"] else None
                job, why = pick_job(theirs, when, r["total"])
                if job:
                    row.update(job=job.pk, job_number=job.job_number or f"#{job.pk}", status="ready")
                else:
                    row["why"] = why
        plan.append(row)
    return plan


def summarize_estimates(plan):
    c = Counter()
    for r in plan:
        c[r["status"]] += 1
        if r["status"] == "ready":
            c[f"ready_{r['result']}"] += 1
            c["cents"] += r["total"]
    c["rows"] = len(plan)
    return dict(c)


def compact(plan, keep_unmatched=SHOW):
    """What is kept between preview and import: the ready rows in full, the others only as a short sample."""
    ready = [r for r in plan if r["status"] == "ready"]
    other = [r for r in plan if r["status"] != "ready"]
    return {"ready": ready, "sample": other[:keep_unmatched], "counts": dict(Counter(r["status"] for r in plan))}


@transaction.atomic
def apply_estimates(ready):
    made = Counter()
    taken = set(Estimate.objects.filter(source_ref__startswith=PREFIX).values_list("source_ref", flat=True))
    nxt = {}
    for r in sorted(ready, key=lambda r: (r["job"], r["date"], r["num"])):
        ref = PREFIX + r["num"]
        if ref in taken:
            made["duplicates"] += 1
            continue
        taken.add(ref)
        if r["job"] not in nxt:
            nxt[r["job"]] = Estimate.objects.filter(job_id=r["job"]).order_by("-version").values_list("version", flat=True).first() or 0
        nxt[r["job"]] += 1
        when = timezone.make_aware(datetime.combine(date.fromisoformat(r["date"]), datetime.min.time())) if r["date"] else timezone.now()
        bits = [f"Brought in from Housecall Pro estimate {r['num']}. Only the total came across, not the line items."]
        if r.get("options", 0) > 1:
            bits.append(f"It had {r['options']} options in Housecall Pro; the total is the one Housecall Pro reported.")
        if r.get("who"):
            bits.append(f"Estimator: {r['who']}.")
        est = Estimate.objects.create(job_id=r["job"], version=nxt[r["job"]], tier=Estimate.Tier.SINGLE, status=r["result"], sent_at=None, source_ref=ref, notes=" ".join(bits))
        if r["result"] == "accepted":
            Estimate.objects.filter(pk=est.pk).update(accepted_at=when, accepted_total_cents=r["total"])
        elif r["result"] == "declined":
            Estimate.objects.filter(pk=est.pk).update(declined_at=when)
        EstimateLine.objects.create(estimate=est, description=f"Housecall Pro estimate {r['num']} (total only)", quantity=1, unit_price_cents=r["total"])
        made["estimates"] += 1
        made[r["result"]] += 1
    return dict(made)


# ---------------------------------------------------------------- invoices
def parse_invoices(stream):
    """-> (rows, counts). Only open and voided invoices become rows; paid and canceled are counted."""
    rows, counts = [], Counter()
    for r in _rows(stream, ["Invoice #", "Customer name", "Invoice status", "Amount due"], "invoices"):
        status = r["invoice status"].lower()
        counts[status] += 1
        if status not in ("open", "voided"):
            continue
        owed = _money(r["amount due"])
        if status == "open" and owed <= 0:
            counts["open with nothing owed"] += 1
            continue
        due, sent = _day(r.get("due date")), _day(r.get("latest send date"))
        rows.append({"num": r["invoice #"][:30], "name": r["customer name"], "result": "void" if status == "voided" else "open", "owed": owed if status == "open" else 0,
                     "due": due.isoformat() if due else "", "sent": sent.isoformat() if sent else ""})
    return rows, dict(counts)


def _base(number):
    """'29000871-5' -> '29000871' (a segment number's base); anything else is its own base."""
    m = re.match(r"^(.*\S)-(\d{1,3})$", (number or "").strip())
    return m.group(1) if m else (number or "").strip()


def make_invoice_plan(rows):
    """
    Housecall Pro invoices belong to a job SEGMENT: 29000871-5 is an extra day of job 29000871, and Topside merged those segments into
    one job (kept under the first segment's number, e.g. 29000871-1, or 29000871). So match: the exact number first (a segment that
    stayed its own job); else every job sharing the invoice's base number; if several jobs share the base, the one whose customer name
    matches; if still several, it is listed, not guessed.
    """
    by_number, by_base = {}, {}
    names = {pk: _norm_name(name) for pk, name in Contact.objects.values_list("id", "name")}
    for j in Job.objects.only("id", "job_number", "hcp_id", "primary_contact_id"):
        keys = {k for k in (j.job_number, (j.hcp_id or "").split("~")[0]) if k}
        for key in keys:
            by_number.setdefault(key, set()).add(j.pk)
            by_base.setdefault(_base(key), set()).add(j.pk)
    jobs_by_pk = {j.pk: j for j in Job.objects.only("id", "job_number", "primary_contact_id")}
    index, jobs = _contact_index()
    have = set(Invoice.objects.filter(source_ref__startswith=PREFIX).values_list("source_ref", flat=True))
    plan = []
    for r in rows:
        row = {**r, "job": None, "job_number": "", "how": "", "status": "unmatched", "why": ""}
        if PREFIX + r["num"] in have:
            row.update(status="duplicate", why="Already imported.")
            plan.append(row)
            continue
        hits = set(by_number.get(r["num"], ())) or set(by_base.get(_base(r["num"]), ()))
        if len(hits) > 1:
            mine = _norm_name(r["name"])
            hits = {pk for pk in hits if names.get(jobs_by_pk[pk].primary_contact_id) == mine} or hits
        if len(hits) == 1:
            job = jobs_by_pk[next(iter(hits))]
            row.update(job=job.pk, job_number=job.job_number or f"#{job.pk}", how="number", status="ready")
        elif len(hits) > 1:
            row["why"] = "More than one job shares that number and none is clearly this customer's."
        else:
            contacts = index.get(_norm_name(r["name"]), [])
            theirs = jobs.get(contacts[0], []) if len(contacts) == 1 else []
            if len(theirs) == 1:
                row.update(job=theirs[0].pk, job_number=theirs[0].job_number or f"#{theirs[0].pk}", how="customer", status="ready")
            else:
                row["why"] = "No job with that number, and the customer name does not point to one job."
        plan.append(row)
    return plan


def summarize_invoices(plan):
    c = Counter()
    for r in plan:
        c[r["status"]] += 1
        if r["status"] == "ready":
            c[f"ready_{r['how']}"] += 1
            c[f"ready_{r['result']}"] += 1
            c["owed_cents"] += r["owed"]
    c["rows"] = len(plan)
    return dict(c)


@transaction.atomic
def apply_invoices(ready, include_customer_matches=False):
    made = Counter()
    taken = set(Invoice.objects.filter(source_ref__startswith=PREFIX).values_list("source_ref", flat=True))
    for r in ready:
        ref = PREFIX + r["num"]
        if ref in taken:
            made["duplicates"] += 1
            continue
        if r["how"] == "customer" and not include_customer_matches:
            made["skipped_customer"] += 1
            continue
        taken.add(ref)
        sent = timezone.make_aware(datetime.combine(date.fromisoformat(r["sent"]), datetime.min.time())) if r["sent"] else None
        voided = r["result"] == "void"
        inv = Invoice.objects.create(job_id=r["job"], kind=Invoice.Kind.FINAL, status=Invoice.Status.VOID if voided else Invoice.Status.SENT,
                                     due_date=date.fromisoformat(r["due"]) if r["due"] else None, sent_at=sent, source_ref=ref)
        InvoiceLine.objects.create(invoice=inv, quantity=1, unit_price_cents=r["owed"],
                                   description=f"Housecall Pro invoice {r['num']} (voided)" if voided else f"Housecall Pro invoice {r['num']} (balance still owed)")
        made["void" if voided else "open"] += 1
        made["invoices"] += 1
        made["owed_cents"] += r["owed"]
    return dict(made)
