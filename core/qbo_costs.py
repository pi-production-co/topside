"""
Pull each job's costs back from QuickBooks (so QuickBooks stays the one place costs are typed).

What it reads: supplier bills, checks / expenses / card charges, and vendor credits (negative). Only lines filed to one of
Topside's jobs (the job's sub-customer, Job.qbo_id) count. Each line is sorted by its item or account name:
  words in "material" list -> materials; words in "subcontractor" list -> subs; anything else -> other.
In-house labor is not in these (it comes through payroll), so Topside's own approved time-entry cost is added; the card
fee piece is not touched. The job's QuickBooks cost (Job.qbo_cost_cents, shown as "QuickBooks cost" in Job profit and
margin reports) is then the total of those pieces.

Rules:
- Off until an owner turns it on (QboConnection.pull_costs); then once a day from the hourly job (send_reminders), or by the Pull now button.
- Read only: nothing is ever written to QuickBooks here.
- A job whose cost was typed in or imported from a Job Profitability file is left alone (only figures this pull made are refreshed).
- A failed pull changes nothing and saves what went wrong for the owner to read.
All network calls go through core/qbo_api.py (tests replace its single `_http`).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from . import qbo_api
from .models import Job, QboConnection, TimeEntry

ENTITIES = (("Bill", 1), ("Purchase", 1), ("VendorCredit", -1))
RUN_AFTER_HOUR = 5
MIN_GAP = timedelta(hours=20)


def _words(text):
    return [w.strip().lower() for w in (text or "").split(",") if w.strip()]


def classify(label, conn):
    low = (label or "").lower()
    if any(w in low for w in _words(conn.cost_subs_words)):
        return "subs"
    if any(w in low for w in _words(conn.cost_materials_words)):
        return "materials"
    return "other"


def _cents(value):
    return int((Decimal(str(value or 0)) * 100).quantize(Decimal(1)))


def _line_target(line):
    """(customer id, label) for a cost line, or None when it is not filed to anyone."""
    for key in ("AccountBasedExpenseLineDetail", "ItemBasedExpenseLineDetail"):
        d = line.get(key)
        if d:
            cust = (d.get("CustomerRef") or {}).get("value")
            if not cust:
                return None
            label = (d.get("ItemRef") or {}).get("name") or (d.get("AccountRef") or {}).get("name") or line.get("Description") or ""
            return str(cust), label
    return None


def gather(conn, since, job_ids):
    """{qbo customer id: {"materials": cents, "subs": cents, "other": cents}} for the wanted jobs."""
    totals = defaultdict(lambda: {"materials": 0, "subs": 0, "other": 0})
    where = f"TxnDate >= '{since.isoformat()}'"
    for entity, sign in ENTITIES:
        for doc in qbo_api.query_all(entity, where=where, order="TxnDate"):
            for line in doc.get("Line") or []:
                hit = _line_target(line)
                if not hit or hit[0] not in job_ids:
                    continue
                totals[hit[0]][classify(hit[1], conn)] += sign * _cents(line.get("Amount"))
    return totals


def _labor(job_ids):
    out = defaultdict(int)
    for e in TimeEntry.objects.filter(job_id__in=job_ids, clock_out__isnull=False):
        out[e.job_id] += e.cost_cents
    return out


def ready():
    if getattr(settings, "DEMO_MODE", False):
        return False
    conn = QboConnection.current()
    return bool(conn.status == QboConnection.Status.CONNECTED and conn.realm_id)


def pull(today=None, now=None):
    """Pull now. Returns {"ok", "jobs", "updated", "left_alone", "error"}; never raises."""
    today = today or timezone.localdate()
    conn = QboConnection.current()
    if not ready():
        return {"ok": False, "jobs": 0, "updated": 0, "left_alone": 0, "error": "QuickBooks is not connected."}
    jobs = list(Job.objects.exclude(qbo_id="").only("id", "qbo_id", "qbo_cost_cents", "qbo_detail"))
    by_qbo = {j.qbo_id: j for j in jobs}
    since = date(today.year - 1, 1, 1)
    try:
        totals = gather(conn, since, set(by_qbo))
    except qbo_api.QboError as exc:
        msg = f"QuickBooks said: {exc}"[:300]
        QboConnection.objects.filter(pk=conn.pk).update(costs_error=msg)
        return {"ok": False, "jobs": len(jobs), "updated": 0, "left_alone": 0, "error": msg}
    except Exception as exc:                                         # a pull problem must never take anything else down
        msg = f"Could not read QuickBooks ({exc.__class__.__name__})."
        QboConnection.objects.filter(pk=conn.pk).update(costs_error=msg)
        return {"ok": False, "jobs": len(jobs), "updated": 0, "left_alone": 0, "error": msg}
    labor = _labor([by_qbo[q].pk for q in totals])
    updated = left = 0
    for qid, parts in totals.items():
        job = by_qbo[qid]
        if job.qbo_cost_cents is not None and (job.qbo_detail or {}).get("source") != "api":
            left += 1                                                # typed in or imported from a report: not ours to change
            continue
        lab = labor.get(job.pk, 0)
        total = parts["materials"] + parts["subs"] + parts["other"] + lab
        detail = {"materials": parts["materials"], "subs": parts["subs"], "labor": lab, "fees": 0, "other": parts["other"], "source": "api"}
        if total != job.qbo_cost_cents or detail != job.qbo_detail:
            Job.objects.filter(pk=job.pk).update(qbo_cost_cents=total, qbo_cost_as_of=today, qbo_detail=detail)
            updated += 1
    summary = f"{len(totals)} jobs had costs in QuickBooks; {updated} updated; {left} left alone (cost entered by hand or imported)."
    QboConnection.objects.filter(pk=conn.pk).update(costs_pulled_at=now or timezone.now(), costs_error="", costs_summary=summary[:300])
    return {"ok": True, "jobs": len(totals), "updated": updated, "left_alone": left, "error": ""}


def run_auto(now=None):
    """Called by the hourly job: pull once a day, after 5 AM, only when an owner turned it on."""
    now = now or timezone.now()
    conn = QboConnection.current()
    if not conn.pull_costs or not ready():
        return {"ran": False, "note": ""}
    if timezone.localtime(now).hour < RUN_AFTER_HOUR:
        return {"ran": False, "note": ""}
    if conn.costs_pulled_at and now - conn.costs_pulled_at < MIN_GAP:
        return {"ran": False, "note": ""}
    r = pull(timezone.localtime(now).date(), now)
    return {"ran": True, "note": f"{r['updated']} jobs updated." if r["ok"] else r["error"]}
