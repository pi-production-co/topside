"""
The weekly executive summary (r346): one email that tells the people in charge how the last week went and what needs them, without opening Topside.

  * The week is the seven days ending yesterday, set beside the seven days before it. Sent by the report email schedule (core/report_mail.py, kind "executive"): same weekly /
    hourly rules, test send, "send now", and "nobody gets more than their own login could open".
  * Sales: new leads, estimates sent, jobs sold and what they were worth, estimates still waiting for an answer.
  * Work: jobs finished, jobs in progress, jobs that are stuck or late.
  * Money: invoiced, collected, owed now, and what is overdue.
  * Needs you: only the things with something waiting (stuck jobs, overdue invoices, unassigned visits, late deliveries, hours to approve, time corrections, new feedback), each with a link.
Nothing here changes any record.
"""
from datetime import timedelta
from html import escape

from django.conf import settings
from django.db.models import Sum
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from . import hubs, receivables, roles
from .models import Estimate, Invoice, Job, Payment, Prospect

# (key in hubs._counts, what it says, singular/plural words, url name)
ATTENTION = [
    ("stuck", "Jobs that are stuck, waiting or late", "stuck_jobs"),
    ("overdue", "Invoices that are overdue", "unpaid_invoices"),
    ("unassigned", "Visits this week with no crew", "schedule_board"),
    ("deliveries", "Material deliveries that are late or need a date", "deliveries"),
    ("approve", "Time entries waiting for approval", "admin:core_timeentry_changelist"),
    ("corrections", "Time corrections waiting for an answer", "time_corrections"),
    ("feedback", "New feedback from your team", "admin:core_feedback_changelist"),
    ("backup_test", "Backups not proven by a restore drill lately (a drill takes one click on the Backups page)", "backups"),
]


def may_view(user):
    """Who may receive it: someone who can open jobs, invoices and the money pages (owners and executives)."""
    return bool(user and user.is_active and user.has_perm("core.view_job") and user.has_perm("core.view_invoice") and roles.may_profit(user))


def window(today):
    """(this week start, this week end, last week start, last week end): the seven days ending yesterday, and the seven before."""
    end = today - timedelta(days=1)
    start = end - timedelta(days=6)
    return start, end, start - timedelta(days=7), start - timedelta(days=1)


def _money(cents):
    return f"${(cents or 0) / 100:,.0f}"


def _whole(text):
    """'$12,345.00' -> '$12,345' (the other figures are whole dollars); a figure with real cents is left alone."""
    text = str(text or "$0")
    return text[:-3] if text.endswith(".00") else text


def _count(n):
    return f"{n:,}"


def _span(qs, field, lo, hi):
    """Rows of a queryset whose date or time field falls from the start of `lo` to the end of `hi` (both dates, in the company's time zone)."""
    from datetime import datetime
    tz = timezone.get_current_timezone()
    a = timezone.make_aware(datetime.combine(lo, datetime.min.time()), tz)
    b = timezone.make_aware(datetime.combine(hi + timedelta(days=1), datetime.min.time()), tz)
    return qs.filter(**{f"{field}__gte": a, f"{field}__lt": b})


def _invoiced(lo, hi):
    qs = _span(Invoice.objects.filter(status=Invoice.Status.SENT).prefetch_related("lines"), "sent_at", lo, hi)
    items = list(qs)
    return len(items), sum(i.total_cents for i in items)


def _collected(lo, hi):
    return _span(Payment.objects.all(), "received_at", lo, hi).aggregate(t=Sum("amount_cents"))["t"] or 0


def _sold(lo, hi):
    qs = Job.objects.filter(sold_at__gte=lo, sold_at__lte=hi)
    return qs.count(), qs.aggregate(t=Sum("contract_total_cents"))["t"] or 0


def _pair(this, last, fmt=_count):
    return {"value": fmt(this), "prior": fmt(last)}


def build(today=None):
    """The whole summary as plain data: {'heading', 'range', 'sections': [{'title', 'rows': [{'label', 'value', 'prior'}]}], 'attention': [{'label', 'count', 'url_name'}]}."""
    today = today or timezone.localdate()
    a, b, pa, pb = window(today)
    sold_n, sold_c = _sold(a, b)
    psold_n, psold_c = _sold(pa, pb)
    inv_n, inv_c = _invoiced(a, b)
    pinv_n, pinv_c = _invoiced(pa, pb)
    sections = [
        {"title": "Sales", "rows": [
            {"label": "New leads", **_pair(_span(Prospect.objects.all(), "created_at", a, b).count(), _span(Prospect.objects.all(), "created_at", pa, pb).count())},
            {"label": "Estimates sent", **_pair(_span(Estimate.objects.all(), "sent_at", a, b).count(), _span(Estimate.objects.all(), "sent_at", pa, pb).count())},
            {"label": "Jobs sold", **_pair(sold_n, psold_n)},
            {"label": "Value of jobs sold", **_pair(sold_c, psold_c, _money)},
            {"label": "Estimates waiting for an answer now", "value": _count(Estimate.objects.filter(status=Estimate.Status.SENT).count()), "prior": ""},
        ]},
        {"title": "Work", "rows": [
            {"label": "Jobs finished", **_pair(Job.objects.filter(completed_at__gte=a, completed_at__lte=b).count(), Job.objects.filter(completed_at__gte=pa, completed_at__lte=pb).count())},
        ]},
        {"title": "Money", "rows": [
            {"label": "Invoices sent", **_pair(inv_n, pinv_n)},
            {"label": "Amount invoiced", **_pair(inv_c, pinv_c, _money)},
            {"label": "Payments received", **_pair(_collected(a, b), _collected(pa, pb), _money)},
        ]},
    ]
    counts = hubs._counts(None, {"open_jobs", *[k for k, _l, _u in ATTENTION]})
    sections[1]["rows"].append({"label": "Jobs in progress now", "value": _count(counts.get("open_jobs", 0)), "prior": ""})
    try:
        rec = receivables.build(today=today, show="overdue")
        sections[2]["rows"] += [{"label": "Owed to you now", "value": _whole(rec["owed_total"]), "prior": ""}, {"label": "Of that, overdue", "value": _whole(rec["overdue_total"]), "prior": ""}]
    except Exception:                                                  # noqa: BLE001 - one section failing must not stop the email
        pass
    attention = [{"label": label, "count": counts[key], "url_name": url} for key, label, url in ATTENTION if counts.get(key)]
    return {"heading": "Your week at a glance", "range": f"{a:%b} {a.day} to {b:%b} {b.day}", "sections": sections, "attention": attention}


def _url(base, name):
    try:
        path = str(reverse(name))
    except NoReverseMatch:
        return ""
    return f"{base}{path}" if base else ""


def render(summary, base_url=""):
    """-> (plain text, html) for the email. Links are included only when the site's public address is known."""
    base = (base_url or getattr(settings, "PUBLIC_URL", "") or "").rstrip("/")
    lines = [summary["heading"], summary["range"], ""]
    html = [f"<p style='font:18px/1.3 sans-serif;margin:0 0 2px'><b>{escape(summary['heading'])}</b></p><p style='font:14px/1.4 sans-serif;color:#555;margin:0 0 12px'>{escape(summary['range'])}, compared with the week before.</p>"]
    for sec in summary["sections"]:
        lines.append(sec["title"].upper())
        rows = []
        for r in sec["rows"]:
            vs = f" (last week {r['prior']})" if r["prior"] else ""
            lines.append(f"  {r['label']}: {r['value']}{vs}")
            rows.append(f"<tr><td style='padding:4px 12px 4px 0;font:14px sans-serif'>{escape(r['label'])}</td><td style='padding:4px 12px 4px 0;font:bold 14px sans-serif'>{escape(r['value'])}</td>"
                        f"<td style='padding:4px 0;font:13px sans-serif;color:#777'>{('last week ' + escape(r['prior'])) if r['prior'] else ''}</td></tr>")
        lines.append("")
        html.append(f"<p style='font:bold 13px sans-serif;letter-spacing:.04em;text-transform:uppercase;color:#6d28d9;margin:14px 0 2px'>{escape(sec['title'])}</p><table style='border-collapse:collapse'>{''.join(rows)}</table>")
    if summary["attention"]:
        lines.append("NEEDS YOU")
        items = []
        for a in summary["attention"]:
            link = _url(base, a["url_name"])
            lines.append(f"  {a['label']}: {a['count']}" + (f"  {link}" if link else ""))
            text = f"{escape(a['label'])}: <b>{a['count']}</b>"
            items.append("<li style='margin:3px 0;font:14px sans-serif'>" + (f"<a href='{escape(link)}'>{text}</a>" if link else text) + "</li>")
        lines.append("")
        html.append(f"<p style='font:bold 13px sans-serif;letter-spacing:.04em;text-transform:uppercase;color:#b45309;margin:14px 0 2px'>Needs you</p><ul style='margin:4px 0 0;padding-left:20px'>{''.join(items)}</ul>")
    else:
        lines.append("Nothing is waiting on you right now.")
        html.append("<p style='font:14px sans-serif;color:#15803d;margin-top:14px'>Nothing is waiting on you right now.</p>")
    home = _url(base, "dashboard")
    if home:
        lines.append(f"\nOpen Topside: {home}")
        html.append(f"<p style='font:13px sans-serif;margin-top:16px'><a href='{escape(home)}'>Open Topside</a></p>")
    return "\n".join(lines), "".join(html)
