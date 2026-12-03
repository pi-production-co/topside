"""
Hub pages (like Sales > Sales hub) for the other main areas: Jobs, Schedule & materials, Marketing, Money & reports, People & time, Setup.
Each card points at a page that already has a sidebar entry; its link and who may see it come from that entry, so a hub can never show
something the sidebar would hide. Live counts are best effort: a count that fails is simply left off.
"""
import os

from django.conf import settings
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone
from django.utils.module_loading import import_string
from django.views.decorators.cache import never_cache

# slug -> (page title, lead line, [(section, sidebar title, what it does, count key)])
HUBS = {
    "jobs": ("Jobs hub", "Every job from first visit to final invoice. A red number means something is waiting on you.", [
        ("Work in progress", "Pipeline", "Jobs by stage, on a board you can drag.", "open_jobs"),
        ("Work in progress", "Jobs", "Every job, searchable, with filters.", None),
        ("Work in progress", "Stuck and waiting", "Jobs on hold, running late, gone quiet, or waiting on a deposit.", "stuck"),
        ("Work in progress", "Project timelines", "Phases across jobs on one timeline.", None),
        ("Paperwork", "Estimates", "Estimates and their status.", None),
        ("Paperwork", "Invoices", "Every invoice, with payments.", None),
        ("Paperwork", "Unpaid invoices", "Who owes us, with a ready-made reminder.", "overdue"),
        ("Paperwork", "Change orders", "Changes to the agreed work and price.", None),
        ("Paperwork", "Inspections", "Inspections and their results.", None),
        ("Paperwork", "Insurance claims", "Claims in progress and what each is waiting on.", None),
        ("Paperwork", "Measurement reports", "Roof measurements ordered and received.", None),
        ("People", "Customers", "Every customer, with their jobs and history.", None),
    ]),
    "schedule": ("Schedule and materials hub", "When work happens and what has to be on site for it. A red number means something is waiting on you.", [
        ("Schedule", "Schedule", "The crew calendar.", None),
        ("Schedule", "Book a visit", "Put a visit on the schedule for any job.", None),
        ("Schedule", "Visit list", "Every visit as a list, with unassigned ones flagged.", "unassigned"),
        ("Schedule", "Crew day sheet", "One page per crew for the day.", None),
        ("Schedule", "Weather watch", "Rain and wind that could move a job.", None),
        ("Schedule", "On call", "Who is on call this week.", None),
        ("Schedule", "Reminder texts", "Texts that remind customers of visits.", None),
        ("Materials", "Deliveries", "What is arriving, late, or not yet ordered.", "deliveries"),
        ("Materials", "Material orders", "Every order to a supplier.", None),
        ("Materials", "Suppliers", "Who we buy from.", None),
        ("Materials", "Price book", "Prices for materials and labor.", None),
        ("Materials", "Import price book", "Bring in a supplier's price list.", None),
    ]),
    "marketing": ("Marketing hub", "Reviews, posts and getting the word out.", [
        ("Reputation", "Review requests", "Ask finished customers for a review.", None),
        ("Reputation", "Marketing posts", "Posts for your social pages.", None),
        ("Reputation", "Marketing settings", "Links, voice and defaults for marketing.", None),
        ("Reaching customers", "Storm texts", "Texts to past customers after a storm, approved by a person.", None),
        ("Reaching customers", "Customer messages", "The emails and texts customers get at each stage.", None),
        ("Results", "Lead sources", "Where leads come from and how far each source gets.", None),
        ("Results", "Sales hub", "Leads, calls and texts.", None),
    ]),
    "money": ("Money and reports hub", "What came in, what went out, who owes us, and the reports behind it.", [
        ("Money in and out", "Money summary", "Received, costs and net by month, with no ledger needed.", None),
        ("Money in and out", "Unpaid invoices", "Who owes us, most overdue first.", "overdue"),
        ("Money in and out", "Invoices", "Every invoice, with payments.", None),
        ("Job numbers", "Job profit", "What each job brought in, cost and left.", None),
        ("Job numbers", "Quoted vs actual margin", "How each job's real margin compared with the quote.", None),
        ("Sales numbers", "Sales report", "Sales by person and period.", None),
        ("Sales numbers", "Job credit", "Who worked which jobs, and as what: estimators, inspectors, service techs.", None),
        ("Sales numbers", "Lead sources", "Where leads come from.", None),
        ("Sales numbers", "Response times", "How fast the team answers new leads.", None),
        ("Sales numbers", "Rep activity", "Calls, texts and emails per person.", None),
        ("Sales numbers", "Predicted vs actual", "The chance each deal closes, and how the guesses held up.", None),
        ("Sales numbers", "Calls", "Recordings and summaries of every call.", None),
        ("Make your own", "Report builder", "Build and save your own report.", None),
        ("Make your own", "Report emails", "Reports emailed on a schedule.", None),
        ("Make your own", "Ninety scorecard", "Weekly numbers sent to Ninety.", None),
        ("QuickBooks", "QuickBooks link", "QuickBooks Desktop link.", None),            # shown when the QuickBooks link is on, with or without the ledger suite
        ("Full accounting (only when the accounting suite is on)", "Bills owed", "Vendor bills.", None),
        ("Full accounting (only when the accounting suite is on)", "Bank accounts", "Bank accounts and imports.", None),
        ("Full accounting (only when the accounting suite is on)", "Bank review", "Match bank lines to the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Reconcile", "Reconcile an account to its statement.", None),
        ("Full accounting (only when the accounting suite is on)", "Chart of accounts", "The accounts the books use.", None),
        ("Full accounting (only when the accounting suite is on)", "Journal entries", "Entries in the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Trial balance", "Debits and credits by account.", None),
        ("Full accounting (only when the accounting suite is on)", "General ledger", "Every line in the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Profit and loss", "Income statement from the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Balance sheet", "What we own and owe.", None),
        ("Full accounting (only when the accounting suite is on)", "Cash flow", "Cash in and out from the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Job profit (ledger)", "Job profit from the books.", None),
        ("Full accounting (only when the accounting suite is on)", "Month close", "Lock a finished month.", None),
        ("Full accounting (only when the accounting suite is on)", "Opening balances", "Starting balances.", None),
        ("Full accounting (only when the accounting suite is on)", "Accountant package", "Everything your accountant needs.", None),
        ("Full accounting (only when the accounting suite is on)", "Accounting setup", "Settings for the books.", None),
    ]),
    "people": ("People and time hub", "Crews, subs, hours and payroll. A red number means something is waiting on you.", [
        ("Who works for us", "Crews", "Crews and who is on them.", None),
        ("Who works for us", "Employees", "Staff and roles.", None),
        ("Who works for us", "Subcontractors", "Subs, insurance and W-9s.", None),
        ("Who works for us", "Sub work orders", "Work handed to subs and what they are owed.", None),
        ("Hours and payroll", "Time entries", "Clock in and out records.", "approve"),
        ("Hours and payroll", "Payroll hours", "Hours by person for each pay period.", None),
        ("Hours and payroll", "Time corrections", "Requests to fix hours.", "corrections"),
        ("Cleanup", "Match visits to crews", "Visits that have no crew yet.", None),
        ("Cleanup", "Sort employees and subs", "Put each person in the right group.", None),
    ]),
    "setup": ("Setup hub", "Everything that is set once and left alone.", [
        ("Users and security", "Users", "Who can sign in.", None),
        ("Users and security", "Roles", "What each role can do.", None),
        ("Users and security", "Two-step sign-in", "Extra sign-in security.", None),
        ("Users and security", "Failed sign-ins", "Sign-in attempts that did not work.", None),
        ("Users and security", "Activity", "Who changed what.", None),
        ("Users and security", "Page usage", "Which pages your team opens, and which nobody does.", None),
        ("Users and security", "Error alerts", "Problems the system noticed.", None),
        ("Users and security", "Feedback", "What your team found confusing or broken.", "feedback"),
        ("Users and security", "API access", "Keys for other tools.", None),
        ("Users and security", "Backups", "Copies of your data.", "backup_test"),
        ("Company", "Branding", "Name, logo and colors.", None),
        ("Company", "Online payments", "Taking cards and bank payments.", None),
        ("Company", "Calling", "Recording notice, transcripts, ringing.", None),
        ("Company", "Ninety scorecard", "Weekly numbers sent to Ninety.", None),
        ("Messages and automation", "Customer messages", "The emails and texts customers get at each stage.", None),
        ("Messages and automation", "Customer message log", "Everything sent to customers.", None),
        ("Messages and automation", "Automations", "\"When this happens, do that\" rules.", None),
        ("Messages and automation", "New lead emails", "The new-lead follow-up sequence.", None),
        ("Messages and automation", "New lead alerts", "Who is told when a lead arrives.", None),
        ("Messages and automation", "After-hours alerts", "Alerts to the on-call person after hours.", None),
        ("Messages and automation", "Email inbox", "Email that came in from leads and customers.", None),
        ("Messages and automation", "Snippets", "Saved emails and texts.", None),
        ("Templates", "Job stages", "The stages a job moves through.", None),
        ("Templates", "Checklist templates", "Checklists for jobs.", None),
        ("Templates", "Task templates", "Tasks added automatically.", None),
        ("Templates", "Intake questions", "Questions on the request form.", None),
        ("Templates", "Job kits", "Bundles of materials and labor.", None),
        ("Templates", "Phase templates", "Phases for project timelines.", None),
        ("Templates", "Material list templates", "Standard material lists.", None),
        ("Imports and cleanup", "Import from Housecall Pro", "Bring in customers and jobs.", None),
        ("Imports and cleanup", "Import HCP estimates & invoices", "Bring in estimates and invoices.", None),
        ("Imports and cleanup", "Import from QuickBooks", "Bring in QuickBooks data.", None),
        ("Imports and cleanup", "Merge duplicate customers", "Fold the same customer, entered many times, into one.", None),
        ("Imports and cleanup", "Merge job segments", "Join split-up jobs.", None),
        ("Imports and cleanup", "Close out old imported jobs", "Clear out jobs nobody will touch again.", None),
        ("Imports and cleanup", "Fix label names", "Give customers named Repair or Home Solutions their real name.", None),
        ("Imports and cleanup", "Name jobs that have none", "Fill in blank job names, like Repair 2026.11.02.", None),
        ("Imports and cleanup", "Job numbers", "Fix or fill in job numbers.", None),
        ("Imports and cleanup", "Find insurance jobs", "Spot insurance jobs in imported data.", None),
        ("Imports and cleanup", "Review job types", "Check job types on imported jobs.", None),
        ("Imports and cleanup", "Find PMP jobs", "Spot preventive maintenance jobs.", None),
        ("Imports and cleanup", "Put estimators back", "Fill in estimators lost in the import.", None),
        ("Imports and cleanup", "Map locations", "Pin addresses on the map.", None),
        ("Everything else", "All records", "Every kind of record in one list, for power users.", None),
    ]),
}
ACCOUNTING_SECTION = "Full accounting (only when the accounting suite is on)"


def accounting_on():
    return os.environ.get("CRM_ACCOUNTING", "").strip().lower() in ("on", "1", "true", "yes")


def _sidebar():
    """sidebar title -> (link, permission path or None), from the live sidebar settings."""
    out = {}
    for g in settings.NAVIGATION_FULL:
        for i in g["items"]:
            out.setdefault(i["title"], (i["link"], i.get("permission")))
    return out


def _counts(request, wanted):
    out = {}
    today = timezone.localdate()

    def run(key, fn):
        if key in wanted:
            try:
                out[key] = fn()
            except Exception:
                pass

    def open_jobs():
        from . import pipeline
        return pipeline.build_pipeline(today=today).job_count

    def stuck():
        from . import job_status
        rep = job_status.stuck_report()
        return len(rep["waiting"]) + len(rep["late"]) + len(rep["stalled"]) + len(job_status.deposit_report())

    def overdue():
        from . import receivables
        return receivables.build(today=today, show="overdue")["overdue_count"]

    def unassigned():
        from . import dashboard
        return dashboard._schedule(today)["unassigned_count"]

    def deliveries():
        from . import deliveries as d
        late, need, _names = d.attention_counts(today)
        return late + need

    def approve():
        from .models import TimeEntry
        return TimeEntry.objects.filter(clock_out__isnull=False, approved_at__isnull=True).count()

    def corrections():
        from .models import TimeCorrection
        return TimeCorrection.objects.filter(status=TimeCorrection.Status.PENDING).count()

    def feedback():
        from .models import Feedback
        return Feedback.objects.filter(status=Feedback.Status.NEW).count()

    def backup_test():
        from . import restore_drill
        return 1 if restore_drill.overdue() else 0

    for k, f in (("open_jobs", open_jobs), ("stuck", stuck), ("overdue", overdue), ("unassigned", unassigned), ("deliveries", deliveries),
                 ("approve", approve), ("corrections", corrections), ("feedback", feedback), ("backup_test", backup_test)):
        run(k, f)
    return out


def sections(request, slug):
    """The cards this person may see for a hub, grouped by section."""
    side = _sidebar()
    rows = []
    for sec, title, text, key in HUBS[slug][2]:
        if sec == ACCOUNTING_SECTION and not accounting_on():
            continue
        if title not in side:
            continue
        link, perm = side[title]
        if perm and not import_string(perm)(request):
            continue
        rows.append((sec, title, text, key, str(link), bool(perm)))
    if not any(r[5] for r in rows):          # a card anyone may open (like Two-step sign-in) is no reason to show the whole hub
        return []
    return [r[:5] for r in rows]


def can_see(request, slug):
    return bool(sections(request, slug))


def make_hub(slug):
    @never_cache
    def view(request):
        rows = sections(request, slug)
        if not rows:
            raise PermissionDenied
        counts = _counts(request, {r[3] for r in rows if r[3]})
        out = []
        for sec, title, text, key, url in rows:
            if not out or out[-1]["name"] != sec:
                out.append({"name": sec.split(" (")[0], "cards": []})
            out[-1]["cards"].append({"title": title, "text": text, "url": url, "count": counts.get(key) if key else None})
        page, lead, _ = HUBS[slug]
        return render(request, "core/hub.html", {**admin.site.each_context(request), "title": page, "lead": lead, "sections": out, "slug": slug})
    view.__name__ = f"{slug}_hub"
    return view


def hub_perm(slug):
    return lambda request: can_see(request, slug)


views = {slug: make_hub(slug) for slug in HUBS}


def can_see_jobs(request): return can_see(request, "jobs")                    # noqa: E704
def can_see_schedule(request): return can_see(request, "schedule")            # noqa: E704
def can_see_marketing(request): return can_see(request, "marketing")          # noqa: E704
def can_see_money(request): return can_see(request, "money")                  # noqa: E704
def can_see_people(request): return can_see(request, "people")                # noqa: E704
def can_see_setup(request): return can_see(request, "setup")                  # noqa: E704
