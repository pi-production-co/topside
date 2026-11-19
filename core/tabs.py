"""Tab strips: a row of tabs shown at the top of every page in a family, so related pages sit behind one door in the menu.
(See MENU_PROPOSAL.md.) Each tab is an existing page: nothing about a page's address or what it does changes.

A tab is shown only to people who may open it, using the same permission checks the sidebar uses. The whole feature is off until
CRM_MENU=slim is set on the host (settings.MENU_SLIM), so the team sees no difference until you choose.

To add a family: add it to FAMILIES, then put {% load tabstrip %}{% tab_strip_auto %} at the top of each page's content (it works out which
strip(s) to show from the page's own address). A page can sit in two families (the Money strip, then the Sales reports strip under it).
A strip is drawn at most once per page, so a shared header that is included twice cannot double it.
"""
from django.conf import settings
from django.urls import NoReverseMatch, reverse
from django.utils.module_loading import import_string

# family -> [(tab label, url name, permission function path or None, optional: other url names that also mark this tab as the current one)]
FAMILIES = {
    "my_day": [
        ("Today", "myday", "core.myday.has_employee"),
        ("Tasks", "tasks", "core.tasks.sees_my_tasks"),
        ("My work", "my_work", "core.my_work.sees_my_work"),
        ("Mentions", "mentions", "core.mentions.sees_mentions"),
        ("Calendar feed", "calendar_feed", "core.calendar_feed.can_use"),
        ("Two-step sign-in", "two_step", None),          # everyone's own setting, so it lives here and not under Admin
        ("Getting started", "getting_started", None),    # the first-steps checklist and the welcome tour: for everyone
        ("Send feedback", "feedback", None),             # tell the office what is confusing or broken: for everyone
    ],
    "jobs": [
        ("Pipeline", "pipeline_board", "core.roles.sees_job"),
        ("All jobs", "admin:core_job_changelist", "core.roles.sees_job"),
        ("Stuck and waiting", "stuck_jobs", "core.roles.sees_job"),
        ("Timelines", "gantt", "core.roles.sees_job"),
        ("Paperwork", "change_orders", "core.roles.sees_changeorder", ("inspections", "claims_tracker", "core_measurementreport_changelist")),
        ("Overview", "jobs_hub", "core.hubs.can_see_jobs"),
    ],
    "paperwork": [
        ("Change orders", "change_orders", "core.roles.sees_changeorder"),
        ("Inspections", "inspections", "core.roles.sees_inspection"),
        ("Insurance claims", "claims_tracker", "core.roles.sees_claims_page"),
        ("Measurement reports", "admin:core_measurementreport_changelist", "core.roles.sees_measurement"),
        ("Report inbox", "measurement_inbox", "core.roles.sees_measurement"),
    ],
    "schedule": [
        ("Board", "schedule_board", "core.roles.sees_schedule"),
        ("Visit list", "visit_list", "core.roles.sees_schedule"),
        ("Day sheet", "day_sheet", "core.roles.sees_schedule"),
        ("On call", "on_call", "core.roles.sees_schedule"),
        ("Weather", "weather_watch", "core.roles.sees_reminders"),
        ("Reminder texts", "reminders", "core.roles.sees_reminders"),
        ("Crew days", "crew_days", "core.myday.can_peek"),
        ("Overview", "schedule_hub", "core.hubs.can_see_schedule"),
    ],
    "sales": [
        ("Prospects", "admin:core_prospect_changelist", "core.roles.sees_prospect"),
        ("Call queue", "call_queue", "core.roles.sees_prospect"),
        ("Texts", "texts", "core.roles.sees_prospect"),
        ("Storm texts", "storms", "core.roles.sees_storms"),
        ("Import leads", "import_leads", "core.roles.sees_prospect"),
        ("Overview", "sales_hub", "core.sales_hub_views.can_see"),
    ],
    "estimates": [
        ("All estimates", "admin:core_estimate_changelist", "core.roles.sees_estimate"),
        ("Follow-ups", "follow_ups", "core.roles.sees_estimate"),
    ],
    "invoices": [
        ("All invoices", "admin:core_invoice_changelist", "core.roles.sees_invoice"),
        ("Unpaid", "unpaid_invoices", "core.roles.sees_invoice"),
    ],
    "materials": [
        ("Orders", "admin:core_materialorder_changelist", "core.roles.sees_order"),
        ("Deliveries", "deliveries", "core.roles.sees_order"),
        ("Suppliers", "admin:core_supplier_changelist", "core.roles.sees_supplier"),
        ("Price book", "admin:core_pricebookitem_changelist", "core.roles.sees_pricebook"),
        ("Add from QuickBooks", "pricebook_from_qb", "core.roles.sees_pricebook_import"),
        ("Price book clean-up", "pricebook_cleanup", "core.roles.sees_pricebook_import"),
    ],
    "people": [
        ("Employees", "admin:core_employee_changelist", "core.roles.sees_employee"),
        ("Crews", "admin:core_crew_changelist", "core.roles.sees_crew"),
        ("Subcontractors", "admin:core_subcontractor_changelist", "core.roles.sees_sub"),
        ("Sub work orders", "admin:core_subworkorder_changelist", "core.roles.sees_workorder"),
        ("Time entries", "admin:core_timeentry_changelist", "core.roles.sees_timeentry"),
        ("Payroll hours", "payroll_hours", "core.roles.sees_timeentry"),
        ("Time corrections", "time_corrections", "core.roles.sees_corrections"),
        ("Overview", "people_hub", "core.hubs.can_see_people"),
    ],
    "money": [
        ("Summary", "money_summary", "core.roles.sees_profit"),
        ("Job profit", "profit_report", "core.roles.sees_profit"),
        ("Quoted vs actual", "margin_report", "core.roles.sees_margin_report"),
        ("Sales reports", "sales_report", "core.roles.sees_sales_report",
         ("calls", "response_times", "rep_activity", "close_forecast", "lead_sources")),
        ("Report emails", "report_emails", "core.report_mail_views.can_see"),
        ("Report builder", "report_builder", "core.roles.sees_report_builder"),
        ("Overview", "money_hub", "core.hubs.can_see_money"),
    ],
    "sales_reports": [                      # a second row under the Money strip, on the sales report pages only
        ("Sales report", "sales_report", "core.roles.sees_sales_report"),
        ("Calls", "calls", "core.roles.sees_calls"),
        ("Response times", "response_times", "core.roles.sees_sales_report"),
        ("Rep activity", "rep_activity", "core.roles.sees_sales_report"),
        ("Predicted vs actual", "close_forecast", "core.roles.sees_sales_report"),
        ("Lead sources", "lead_sources", "core.roles.sees_sales_report"),
    ],
    "marketing": [
        ("Posts", "marketing_home", "core.marketing_views.can_see"),
        ("Review requests", "review_requests", "core.roles.sees_reviews"),
        ("Settings", "marketing_settings", "core.marketing_views.can_settings"),
        ("Overview", "marketing_hub", "core.hubs.can_see_marketing"),
    ],
    "quickbooks": [                         # QuickBooks Desktop
        ("Connection", "qbd_link", "core.roles.sees_qbd"),
        ("Match", "qbd_match", "core.roles.sees_qbd"),
        ("Invoices", "qbd_invoices", "core.roles.sees_qbd"),
        ("Payments", "qbd_payments", "core.roles.sees_qbd"),
        ("Deposits", "qbd_payouts", "core.roles.sees_qbd"),
        ("Purchase orders", "qbd_orders", "core.roles.sees_qbd"),
        ("Material items", "qbd_items", "core.roles.sees_qbd"),
        ("Settings", "qbd_settings", "core.roles.sees_qbd"),
    ],
}


def enabled():
    return bool(getattr(settings, "MENU_SLIM", False))


def _base(name):
    """'admin:core_job_changelist' -> 'core_job_changelist' (what the request's resolver reports)."""
    return name.split(":")[-1]


def _current(request):
    return getattr(getattr(request, "resolver_match", None), "url_name", None)


def permitted(family, request):
    """[{'label', 'name', 'url', 'extra'}] for every page of the family this person may open (whether or not the slim menu is on)."""
    out = []
    for entry in FAMILIES.get(family, ()):
        label, name, perm = entry[:3]
        try:
            if perm and not import_string(perm)(request):
                continue
            url = reverse(name)
        except NoReverseMatch:
            continue
        out.append({"label": label, "name": name, "url": url, "extra": entry[3] if len(entry) > 3 else ()})
    return out


def tabs_for(family, request):
    """[{'label', 'url', 'active'}] for the tabs this person may open. Empty when the feature is off, or only one tab would show."""
    if not enabled() or family not in FAMILIES:
        return []
    current = _current(request)
    out = [{"label": t["label"], "url": t["url"], "active": current is not None and (_base(t["name"]) == current or current in t["extra"])}
           for t in permitted(family, request)]
    return out if len(out) > 1 else []        # one tab on its own is just a heading


def families_for_current(request):
    """The families whose strip belongs on the page being shown, in FAMILIES order (so a Money strip comes above its Sales reports row)."""
    current = _current(request)
    if not current:
        return []
    found = []
    for family, entries in FAMILIES.items():
        for entry in entries:
            if _base(entry[1]) == current or current in (entry[3] if len(entry) > 3 else ()):
                found.append(family)
                break
    return found
