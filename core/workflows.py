"""Rules of the form "when this happens, do that" (r249). Checked by the hourly job.

A rule is: one trigger (a new lead, a lead gone quiet, a reply, an estimate left unanswered, an overdue invoice, a job entering a stage)
plus one action (add a task, tell someone, text the customer, email the lead, put the lead in the call queue, assign the lead).

What keeps it safe:
  - a rule starts off and only reacts to things that happen AFTER it was switched on, never to the existing backlog;
  - it acts once per lead / job / estimate / invoice (WorkflowRun remembers);
  - texts and emails to customers go only 8 AM to 6 PM, never on Sunday, and texts follow the same agreement and STOP rules as everywhere else;
  - at most MAX_PER_RUN things per hourly run; a failure is written down and never stops the other rules.
Pure Python plus the ORM (no HTML) so it can be unit-tested.
"""
import logging
from datetime import datetime, time, timedelta
from types import SimpleNamespace

from django.utils import timezone

from . import branding, estimates, reviews, lead_alerts, lead_stall, sms, snippets, texting
from .models import Estimate, Invoice, Job, JobStageHistory, LeadEmail, Prospect, TextMessage, Workflow, WorkflowRun

log = logging.getLogger(__name__)
MAX_PER_RUN = 30
OPEN_HOUR, CLOSE_HOUR = 8, 18
LEAD_TRIGGERS = ("lead_new", "lead_quiet", "lead_reply")
JOB_TRIGGERS = ("estimate_waiting", "invoice_overdue", "job_stage", "job_done", "estimate_draft", "estimate_accepted")
LEAD_ONLY_ACTIONS = ("email", "follow_up", "assign")
NEEDS_DAYS = ("lead_quiet", "estimate_waiting", "invoice_overdue", "job_done", "estimate_draft")
OUTWARD = ("text", "email", "review", "deposit")                      # actions that reach a customer


class Skip(Exception):
    """This thing can't take this action (no phone, no agreement, ...). Written down as skipped; the rule moves on."""


class Later(Exception):
    """Not now (outside sending hours, or email/texting not set up). Nothing is written; tried again next hour."""


def validate(data):
    """Raise ValueError with a readable message when a rule makes no sense. data: dict of the Workflow fields."""
    t, a = data["trigger"], data["action"]
    if t not in dict(Workflow.TRIGGERS):
        raise ValueError("Pick when this should happen.")
    if a not in dict(Workflow.ACTIONS):
        raise ValueError("Pick what to do.")
    if not (data.get("name") or "").strip():
        raise ValueError("Give the rule a name.")
    if t in JOB_TRIGGERS and a in LEAD_ONLY_ACTIONS:
        raise ValueError("That action only works for leads. For estimates, invoices and jobs, use a task, a notice or a text.")
    if t == "job_stage" and not data.get("stage"):
        raise ValueError("Pick the stage.")
    if t in NEEDS_DAYS and int(data.get("days") or 0) < 1:
        raise ValueError("Days must be at least 1.")
    if a == "deposit":
        if t != "estimate_accepted":
            raise ValueError("Sending the deposit link only works with \"An estimate was accepted\".")
        if not 1 <= int(data.get("deposit_percent") or 0) <= 100:
            raise ValueError("The deposit must be a whole number from 1 to 100 percent.")
    if t == "estimate_accepted" and a not in ("deposit", "task", "notify", "text"):
        raise ValueError("For an accepted estimate, pick the deposit link, a task, a notice or a text.")
    if t == "estimate_draft" and a not in ("task", "notify"):
        raise ValueError("For an estimate left in draft, pick a task or a notice for the estimator (the customer has not seen it).")
    if a == "review" and t != "job_done":
        raise ValueError("Asking for a review only works with \"A job was finished some days ago\".")
    if t == "job_done" and a not in ("review", "task", "notify", "text"):
        raise ValueError("For a finished job, pick a review request, a task, a notice or a text.")
    if a in ("task", "notify", "text") and not (data.get("text") or "").strip():
        raise ValueError("Write the task, the notice or the message.")
    if a == "email" and not data.get("snippet"):
        raise ValueError("Pick which saved email to send.")
    if a == "assign" and not data.get("employee"):
        raise ValueError("Pick who to assign the lead to.")
    if a == "text" and len((data.get("text") or "")) > 320:
        raise ValueError("A text can be up to 320 letters.")


def describe(wf):
    """The rule in plain words."""
    when = {
        "lead_new": "a new lead arrives",
        "lead_quiet": f"a lead has gone quiet for {wf.days} days",
        "lead_reply": "a lead texts or emails back",
        "estimate_waiting": f"an estimate has had no answer for {wf.days} days",
        "invoice_overdue": f"an invoice is {wf.days} days past due",
        "estimate_draft": f"an estimate has sat in draft for {wf.days} day{'s' if wf.days != 1 else ''}",
        "estimate_accepted": "an estimate is accepted",
        "job_done": f"a job was finished {wf.days} day{'s' if wf.days != 1 else ''} ago",
        "job_stage": f"a job moves into {wf.stage.label if wf.stage_id else 'a stage'}",
    }.get(wf.trigger, wf.trigger)
    who = wf.employee.name if wf.employee_id else "the person already assigned"
    do = {
        "task": f"add a task for {who}",
        "notify": f"tell {who} by text and email",
        "text": "text the customer",
        "deposit": f"send the customer the deposit invoice link ({wf.deposit_percent}% if there is no deposit invoice yet; text if they agreed to texts, otherwise email)",
        "review": "ask the customer for a review (text if they agreed to texts, otherwise email)",
        "email": f"email the lead \"{wf.snippet.name if wf.snippet_id else '?'}\"",
        "follow_up": "put the lead in today's call queue" if not wf.follow_in_days else f"put the lead in the call queue in {wf.follow_in_days} days",
        "assign": f"assign the lead to {who}",
    }.get(wf.action, wf.action)
    src = f" (only leads from \"{wf.only_source}\")" if wf.only_source and wf.trigger in LEAD_TRIGGERS else ""
    return f"When {when}{src}, {do}."


# --------------------------------------------------------------------------
# Who the rule applies to
# --------------------------------------------------------------------------
def _lead(p, at):
    return SimpleNamespace(kind="lead", key=f"lead:{p.pk}", name=p.name, phone=p.phone, email=p.email, prospect=p, job=None, owner=p.assigned_to, at=at, address=p.address)


def _job(job, key, at):
    c = job.primary_contact
    return SimpleNamespace(kind="job", key=key, name=(c.name if c else job.name or ""), phone=(c.phone if c else ""), email=(c.email if c else ""), prospect=None, job=job,
                           owner=job.sales_rep or job.project_manager, at=at, address=getattr(getattr(job, "site", None), "address", "") or "")


def _source_ok(wf, p):
    return not wf.only_source or wf.only_source.strip().casefold() in (p.source or "").casefold()


def find(wf, now):
    """[subject] that meet the trigger and happened after the rule was switched on (the caller drops ones already handled)."""
    start = wf.enabled_on
    out = []
    t = wf.trigger
    if t == "lead_new":
        for p in Prospect.objects.filter(created_at__gte=start).select_related("assigned_to").order_by("created_at"):
            if _source_ok(wf, p):
                out.append(_lead(p, p.created_at))
    elif t == "lead_quiet":
        for p in lead_stall.stalled(now, days=wf.days):
            if p.last_touch + timedelta(days=wf.days) >= start and _source_ok(wf, p):
                out.append(_lead(p, p.last_touch + timedelta(days=wf.days)))
    elif t == "lead_reply":
        seen = {}
        for m in TextMessage.objects.filter(direction="in", prospect__isnull=False, created_at__gte=start).exclude(body__iregex=r"^\W*(stop|stopall|unsubscribe|cancel|end|quit|revoke|optout)\W*$").select_related("prospect__assigned_to"):
            seen.setdefault(m.prospect_id, (m.prospect, m.created_at))
        for e in LeadEmail.objects.filter(direction="in", prospect__isnull=False, received_at__gte=start).select_related("prospect__assigned_to"):
            seen.setdefault(e.prospect_id, (e.prospect, e.received_at))
        for p, at in seen.values():
            if _source_ok(wf, p):
                out.append(_lead(p, at))
    elif t == "estimate_waiting":
        cutoff = now - timedelta(days=wf.days)
        for e in Estimate.objects.filter(status=Estimate.Status.SENT, sent_at__lte=cutoff, sent_at__gte=start - timedelta(days=wf.days)).select_related("job__primary_contact", "job__sales_rep", "job__project_manager"):
            out.append(_job(e.job, f"estimate:{e.pk}", e.sent_at + timedelta(days=wf.days)))
    elif t == "invoice_overdue":
        today = timezone.localdate(now)
        for inv in Invoice.objects.filter(status=Invoice.Status.SENT, due_date__isnull=False, due_date__lte=today - timedelta(days=wf.days)).select_related("job__primary_contact", "job__sales_rep", "job__project_manager"):
            at = timezone.make_aware(datetime.combine(inv.due_date + timedelta(days=wf.days), time.min))
            if at >= start and inv.balance_cents > 0:
                out.append(_job(inv.job, f"invoice:{inv.pk}", at))
    elif t == "estimate_draft":
        cutoff = now - timedelta(days=wf.days)
        for e in Estimate.objects.filter(status=Estimate.Status.DRAFT, created_at__lte=cutoff, created_at__gte=start - timedelta(days=wf.days)).exclude(job__stage__key="lost").select_related("job__primary_contact", "job__sales_rep", "job__project_manager"):
            if Estimate.objects.filter(job_id=e.job_id).exclude(status=Estimate.Status.DRAFT).exists():
                continue                                      # another version already went out; this draft is moot
            out.append(_job(e.job, f"draft:{e.pk}", e.created_at + timedelta(days=wf.days)))
    elif t == "estimate_accepted":
        for e in Estimate.objects.filter(status=Estimate.Status.ACCEPTED, accepted_at__gte=start).select_related("job__primary_contact", "job__sales_rep", "job__project_manager"):
            out.append(_job(e.job, f"accepted:{e.pk}", e.accepted_at))
    elif t == "job_done":
        today = timezone.localdate(now)
        first = timezone.localdate(start) - timedelta(days=wf.days)
        for j in Job.objects.filter(completed_at__isnull=False, completed_at__gte=max(first, today - timedelta(days=reviews.WINDOW_DAYS)), completed_at__lte=today - timedelta(days=wf.days)).exclude(stage__key="lost").select_related("primary_contact", "sales_rep", "project_manager", "site"):
            at = timezone.make_aware(datetime.combine(j.completed_at + timedelta(days=wf.days), time.min))
            if at >= start - timedelta(days=1) and j.primary_contact_id:
                out.append(_job(j, f"done:{j.pk}", at))
    elif t == "job_stage" and wf.stage_id:
        for h in JobStageHistory.objects.filter(to_stage_id=wf.stage_id, changed_at__gte=start).select_related("job__primary_contact", "job__sales_rep", "job__project_manager"):
            out.append(_job(h.job, f"stage:{h.pk}", h.changed_at))
    return out


# --------------------------------------------------------------------------
# What the rule does
# --------------------------------------------------------------------------
def merge(text, subj, brand):
    first = (subj.name or "").split(" ")[0] or "there"
    job = subj.job.name if subj.job else ""
    return (text.replace("{first_name}", first).replace("{name}", subj.name or "someone").replace("{company}", brand.company_name or "our company")
            .replace("{phone}", brand.company_phone or "our office").replace("{job}", job or "the job"))


def _open_now(now):
    local = timezone.localtime(now)
    return local.weekday() != 6 and OPEN_HOUR <= local.hour < CLOSE_HOUR


def perform(wf, subj, now):
    """Do the action. Returns a short detail line. Raises Skip or Later."""
    brand = branding.current()
    a = wf.action
    body = merge(wf.text, subj, brand)
    target = wf.employee if wf.employee_id else subj.owner
    if a in OUTWARD and not _open_now(now):
        raise Later()
    if a == "task":
        if not target:
            raise Skip("no one to give the task to")
        from .models import Task
        Task.objects.create(title=body[:200], job=subj.job, assigned_to=target, due_on=timezone.localdate(now), notes=f"Added by the rule \"{wf.name}\".")
        return f"task for {target.name}"
    if a == "notify":
        if not target:
            raise Skip("no one to tell")
        n = lead_alerts.deliver(target, body[:80], body[:300], body + (f"\n\n(Rule: {wf.name})"), SimpleNamespace(by_text=True, by_email=True))
        if not n:
            raise Skip(f"{target.name} has no working phone or email")
        return f"told {target.name}"
    if a == "text":
        if not sms.normalize(subj.phone):
            raise Skip("no phone number")
        if not texting.auto_ready():
            raise Later()
        held = texting.auto_block(subj.phone, now)
        if held:
            raise Skip(held)
        try:
            texting.send_auto(subj.phone, body, now)
        except texting.TextError as exc:
            raise Skip(str(exc)) from exc
        return "texted"
    if a == "review":
        return _ask_review(subj, now)
    if a == "deposit":
        return _send_deposit(wf, subj, now)
    if a == "email":
        p = subj.prospect
        if not p or not p.email:
            raise Skip("no email address")
        if p.email_opt_out:
            raise Skip("asked not to get emails")
        if not wf.snippet_id or wf.snippet.kind != "email":
            raise Skip("the saved email is missing")
        if not estimates.email_ready():
            raise Later()
        stub = SimpleNamespace(pk=None, get_full_name=lambda: f"Rule: {wf.name}", first_name="", get_username=lambda: "rule")
        try:
            subject = snippets.send_email(wf.snippet, p, stub, now)
        except snippets.SnippetError as exc:
            raise Skip(str(exc)) from exc
        return f"emailed: {subject}"
    if a == "follow_up":
        p = subj.prospect
        day = timezone.localdate(now) + timedelta(days=wf.follow_in_days)
        if not p.follow_up_on or p.follow_up_on > day:
            p.follow_up_on = day
            p.save(update_fields=["follow_up_on", "updated_at"])
        return f"call queue on {day:%b} {day.day}"
    if a == "assign":
        p = subj.prospect
        if not wf.employee_id or not wf.employee.active:
            raise Skip("that person is not active")
        if p.assigned_to_id == wf.employee_id:
            raise Skip("already assigned to them")
        p.assigned_to = wf.employee
        p.save(update_fields=["assigned_to", "updated_at"])
        return f"assigned to {wf.employee.name}"
    raise Skip("unknown action")


def _send_deposit(wf, subj, now):
    """When an estimate is accepted: make sure the job has a deposit invoice, then send its link (text if they agreed, otherwise email)."""
    from django.conf import settings
    from . import invoice_new, send_link
    from .models import Invoice, InvoiceLine
    if not getattr(settings, "PUBLIC_URL", ""):
        raise Later()                                         # a link without the website address would be useless
    job = subj.job
    contact = job.primary_contact
    if contact.no_deposit_link:
        raise Skip("marked Do not send deposit links automatically")
    est = Estimate.objects.filter(pk=int(subj.key.split(":")[1]), status=Estimate.Status.ACCEPTED).first()
    if est is None:
        raise Skip("the estimate is no longer accepted")
    live = job.invoices.exclude(status=Invoice.Status.VOID)
    inv = live.filter(kind=Invoice.Kind.DEPOSIT).first()
    if inv is None:
        if live.exists():
            raise Skip("the job already has an invoice")
        total = est.accepted_total_cents or est.total_cents
        if total <= invoice_new.DEPOSIT_OVER_CENTS:
            raise Skip(f"under the ${invoice_new.DEPOSIT_OVER_CENTS // 100:,} minimum for a deposit")
        inv = Invoice.objects.create(job=job, kind=Invoice.Kind.DEPOSIT, status=Invoice.Status.DRAFT)
        InvoiceLine.objects.create(invoice=inv, description=f"Deposit ({wf.deposit_percent}%)", quantity=1, unit_price_cents=total * wf.deposit_percent // 100)
    elif inv.status == Invoice.Status.SENT:
        raise Skip("the deposit invoice was already sent")
    t = send_link.target("invoice", inv.pk)
    why = ""
    if sms.normalize(contact.phone) and not contact.sms_opt_out and not texting.auto_block(contact.phone, now):
        if not texting.auto_ready():
            raise Later()
        try:
            send_link.send_text(t, contact.phone, "")
            return "sent the deposit link by text"
        except send_link.SendLinkError as exc:
            why = str(exc)
    if (contact.email or "").strip():
        if not estimates.email_ready():
            raise Later()
        try:
            send_link.send_email(t, contact.email.strip(), "", "")
            return "sent the deposit link by email"
        except send_link.SendLinkError as exc:
            why = str(exc)
    raise Skip(why or "no phone or email to send it to")


def _ask_review(subj, now):
    """Text the review link when the customer agreed to texts, otherwise email it. Photos ride along on the page the link opens."""
    from django.conf import settings
    from .models import ReviewRequest
    if not getattr(settings, "PUBLIC_URL", ""):
        raise Later()                                         # a link without the website address would be useless
    if subj.job.primary_contact.no_review:
        raise Skip("marked Do not ask for reviews")
    req = ReviewRequest.objects.filter(job=subj.job).first()
    if req and req.asked_at:
        raise Skip("already asked for a review")
    contact = subj.job.primary_contact
    why = []
    if sms.normalize(contact.phone) and not contact.sms_opt_out and not texting.auto_block(contact.phone, now):
        if not texting.auto_ready():
            raise Later()
        try:
            reviews.text(subj.job.pk, None, send=True)
            return "asked for a review by text"
        except reviews.ReviewError as exc:
            why.append(str(exc))
    if (contact.email or "").strip():
        if not estimates.email_ready():
            raise Later()
        try:
            reviews.email(subj.job.pk, None, send=True)
            return "asked for a review by email"
        except reviews.ReviewError as exc:
            why.append(str(exc))
    raise Skip(why[0] if why else "no phone or email to ask on")


def run_all(now=None):
    """The hourly job. Returns {'done','skipped','failed'}."""
    now = now or timezone.now()
    out = {"done": 0, "skipped": 0, "failed": 0}
    budget = MAX_PER_RUN
    for wf in Workflow.objects.filter(enabled=True, enabled_on__isnull=False).select_related("employee", "snippet", "stage"):
        try:
            subjects = find(wf, now)
        except Exception:                                            # noqa: BLE001
            log.exception("Rule %s could not be checked", wf.pk)
            out["failed"] += 1
            continue
        have = set(WorkflowRun.objects.filter(workflow=wf, key__in=[s.key for s in subjects]).values_list("key", flat=True))
        for s in subjects:
            if s.key in have:
                continue
            if budget <= 0:
                return out
            try:
                detail, result = perform(wf, s, now), "done"
            except Later:
                continue
            except Skip as exc:
                detail, result = str(exc), "skipped"
            except Exception as exc:                                 # noqa: BLE001
                log.exception("Rule %s failed on %s", wf.pk, s.key)
                detail, result = f"{exc.__class__.__name__}", "failed"
            budget -= 1
            WorkflowRun.objects.get_or_create(workflow=wf, key=s.key, defaults={"who": (s.name or "")[:200], "result": result, "detail": detail[:300], "ran_at": now})
            out[result if result in out else "failed"] += 1
    return out
