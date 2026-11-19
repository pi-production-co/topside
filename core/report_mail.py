"""Reports emailed on a schedule (r263), so people such as the owner get sales and margin numbers without opening Topside.

A schedule picks one report (the Sales report, Quoted vs actual margin, or a saved Report builder report), how often, and who gets it.
Each person gets their own email with the key numbers in the message and the full table attached as a spreadsheet (CSV).
Safety: a person only receives a report their own login could open, so emailing never shows anyone more than the app would; people who
could not open it are named in the result and skipped. Checked hourly by send_reminders; at most one email per schedule per day.
"""
import calendar
import logging
from html import escape

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates, executive_summary, margin_report, profit, report_builder as rb, sales_report
from .models import ReportEmail

log = logging.getLogger(__name__)
MAX_ROWS = 25


class Later(Exception):
    """Email is not set up yet; try again next hour."""


# ---- who may see what ---------------------------------------------------------------------------------------------------------------
def may_see(user, sched):
    """Can this login open the report that this schedule sends?"""
    from . import report_views, roles, sales_report_views
    if not user or not user.is_active:
        return False
    if sched.kind == "executive":
        return executive_summary.may_view(user)
    if sched.kind == "sales":
        return sales_report_views.may_view(user)
    if sched.kind == "margin":
        return roles.may_profit(user)
    if sched.kind == "saved" and sched.saved_report_id:
        return sched.saved_report.subject in report_views.allowed_subjects(user)
    return False


def kinds_for(user):
    """Which report kinds this person may set up."""
    from . import report_views, roles, sales_report_views
    out = []
    if sales_report_views.may_view(user):
        out.append("sales")
    if roles.may_profit(user):
        out.append("margin")
    if report_views.allowed_subjects(user):
        out.append("saved")
    if executive_summary.may_view(user):
        out.append("executive")                  # last, so a new schedule still starts as the first of the older kinds
    return out


# ---- the content --------------------------------------------------------------------------------------------------------------------
def _table(head, rows):
    th = "".join(f"<th style='text-align:left;padding:4px 8px;border-bottom:1px solid #d1d5db'>{escape(str(h))}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td style='padding:4px 8px;border-bottom:1px solid #eee'>{escape(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table style='border-collapse:collapse;font-size:14px'><tr>{th}</tr>{body}</table>"


def _plain(head, rows):
    return "\n".join([" | ".join(str(h) for h in head)] + [" | ".join(str(c) for c in r) for r in rows])


def _money(c):
    return f"${(c or 0) / 100:,.0f}"


def _pct(v):
    return "-" if v is None else f"{v:g}%"


def content(sched, today):
    """(heading, head, rows, csv_name, csv_text, link) for the report."""
    if sched.kind == "sales":
        rep = sales_report.build(group="rep", ytd=True, today=today, years=[today.year, today.year - 1])
        y, py = rep["years"]
        head = ["Estimator", f"Leads {y}", f"Est. sent {y}", f"Jobs sold {y}", f"Sold $ {y}", f"Sold $ {py} (same period)"]
        rows = [[r["label"], r["by_year"][y]["leads"], r["by_year"][y]["est_sent"], r["by_year"][y]["sold"], _money(r["by_year"][y]["revenue"]), _money(r["by_year"][py]["revenue"])] for r in rep["rows"]]
        t = rep["totals"]
        rows.append(["All", t[y]["leads"], t[y]["est_sent"], t[y]["sold"], _money(t[y]["revenue"]), _money(t[py]["revenue"])])
        return "Sales report, this year so far", head, rows, f"sales-report-{today:%Y%m%d}.csv", sales_report.to_csv(rep), reverse("sales_report")
    if sched.kind == "margin":
        rep = margin_report.build({"period": sched.period, "scope": "finished"}, today)
        t = rep["total"]
        label = dict(profit.PERIODS).get(sched.period, sched.period)
        head = ["", "Quoted when sold", "Actual"]
        rows = [["Jobs compared", t["compared"], t["compared"]], ["Contract $", _money(t["sold_price"]), _money(t["final_price"])], ["Margin $", _money(t["sold_margin"]), _money(t["final_margin"])],
                ["Margin %", _pct(t["sold_pct"]), _pct(t["final_pct"])], ["Gap", "", (f"{t['gap_pts']:+g} points" if t["gap_pts"] is not None else "-")],
                ["Slipped / beat the quote", t["slipped"], t["beat"]]]
        for g in rep["by_rep"]:
            rows.append([f"{g['name']}: jobs {g['compared']}", _pct(g["sold_pct"]), _pct(g["final_pct"])])
        return f"Quoted vs actual margin, {label.lower()}", head, rows, f"margin-{today:%Y%m%d}.csv", margin_report.as_csv(rep), reverse("margin_report")
    rep = sched.saved_report
    conf = rb.clean(_qs(rep.query))
    r = rb.build(conf, today)
    fields = r["fields"]
    head = [fields[k]["label"] for k in conf["cols"]]
    rows = [x["cells"] for x in r["rows"][:MAX_ROWS]]
    extra = [["Total"] + [(_money(r["sums"][k]) if k in r["sums"] else "") for k in conf["cols"]][1:]] if r["sums"] else []
    return rep.name, head, rows + extra, f"{rep.name[:40].strip().replace(' ', '-').lower()}-{today:%Y%m%d}.csv", rb.to_csv(r), f"{reverse('report_builder')}?{rep.query}"


def _qs(query):
    from django.http import QueryDict
    return QueryDict(query)


def build_message(sched, today):
    if sched.kind == "executive":                                   # a digest in the message itself: no table, no attachment
        summary = executive_summary.build(today)
        text, html = executive_summary.render(summary)
        start = executive_summary.window(today)[0]
        return f"{sched.name} - week of {start:%b} {start.day}", text, html, (None, None)
    heading, head, rows, csv_name, csv_text, link = content(sched, today)
    base = (getattr(settings, "PUBLIC_URL", "") or "").rstrip("/")
    full = f"{base}{link}" if base else ""
    note = "" if len(rows) <= MAX_ROWS + 1 else f"Showing the first {MAX_ROWS} rows."
    subject = f"{sched.name} - {today:%b} {today.day}"
    text = f"{heading}\n\n{_plain(head, rows)}\n\n{note}\nThe full table is attached." + (f"\nOpen it in Topside: {full}" if full else "")
    html = (f"<p style='font:16px/1.4 sans-serif'><b>{escape(heading)}</b></p>{_table(head, rows)}<p style='font:13px/1.4 sans-serif;color:#555'>{escape(note)} The full table is attached."
            + (f" <a href='{escape(full)}'>Open it in Topside</a>." if full else "") + "</p>")
    return subject, text, html, (csv_name, csv_text)


# ---- when ---------------------------------------------------------------------------------------------------------------------------
def is_due(sched, now):
    local = timezone.localtime(now)
    today = local.date()
    if not sched.enabled or sched.last_sent_on == today or local.hour < sched.send_hour:
        return False
    if sched.frequency == "weekly":
        return today.weekday() == sched.weekday
    if sched.frequency == "monthly":
        return today.day == min(sched.month_day, calendar.monthrange(today.year, today.month)[1])
    return True


def send(sched, now=None, only_to=None):
    """Email the report now. only_to: a list of Employees (a test). Returns {'sent': n, 'skipped': [names who could not receive it]}.
    Raises Later when email is not set up."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    if not estimates.email_ready():
        raise Later()
    people = list(only_to) if only_to is not None else list(sched.recipients.filter(active=True).select_related("user"))
    skipped, to = [], []
    for e in people:
        if not (e.email or "").strip():
            skipped.append(f"{e.name} (no email address)")
        elif not may_see(e.user, sched):
            skipped.append(f"{e.name} (cannot open this report)")
        else:
            to.append(e)
    sent = 0
    if to:
        subject, text, html, (csv_name, csv_text) = build_message(sched, today)
        from email.utils import formataddr, parseaddr
        name, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
        company = "" if branding.is_stock_name(branding.current().company_name) else branding.current().company_name.strip()
        sender = formataddr((company, addr or settings.DEFAULT_FROM_EMAIL)) if company else (addr or settings.DEFAULT_FROM_EMAIL)
        for e in to:
            msg = EmailMultiAlternatives(subject, text, sender, [e.email.strip()])
            msg.attach_alternative(html, "text/html")
            if csv_name:
                msg.attach(csv_name, csv_text, "text/csv")
            msg.send()
            sent += 1
    return {"sent": sent, "skipped": skipped}


def run_due(now=None):
    """The hourly job. Returns {'sent': emails sent, 'failed': schedules that errored}."""
    now = now or timezone.now()
    out = {"sent": 0, "failed": 0}
    for sched in ReportEmail.objects.filter(enabled=True).select_related("saved_report"):
        if not is_due(sched, now):
            continue
        try:
            r = send(sched, now)
        except Later:
            continue
        except Exception as exc:                                           # noqa: BLE001
            log.exception("Report email %s failed", sched.pk)
            ReportEmail.objects.filter(pk=sched.pk).update(last_result=f"Failed: {exc.__class__.__name__}"[:300])
            out["failed"] += 1
            continue
        msg = f"Sent to {r['sent']}" + (f". Not sent to: {', '.join(r['skipped'])}" if r["skipped"] else "")
        ReportEmail.objects.filter(pk=sched.pk).update(last_sent_on=timezone.localdate(now), last_result=msg[:300])
        out["sent"] += r["sent"]
    return out
