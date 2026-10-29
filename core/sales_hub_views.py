"""Customers > Sales hub: one page that gathers the Close-style sales tools, with a live count where one helps."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.urls import reverse
from django.utils.module_loading import import_string
from django.views.decorators.cache import never_cache

# (section, title, what it does, url name, who sees it (same checks as the sidebar), count key)
CARDS = [
    ("Leads and calling", "Call queue", "Who to call next, best lead first, with a power dialer.", "call_queue", "core.roles.sees_prospect", "queue"),
    ("Leads and calling", "Prospects", "Every lead, with filters, saved views and bulk actions.", "admin:core_prospect_changelist", "core.roles.sees_prospect", None),
    ("Leads and calling", "Gone-quiet leads", "Open leads with no contact for a week and no follow-up planned.", "stalled", "core.roles.sees_prospect", "stalled"),
    ("Leads and calling", "Import leads", "Bring in a list of leads and catch duplicates.", "import_leads", "core.roles.sees_prospect", None),
    ("Leads and calling", "Calls", "Recordings, transcripts and summaries of every call.", "calls", "core.roles.sees_calls", None),
    ("Texting and email", "Texts", "Two-way text conversations with leads.", "texts", "core.roles.sees_prospect", "texts"),
    ("Texting and email", "Snippets", "Saved emails and texts to send in one click.", "snippets", "core.snippet_views.can_manage", None),
    ("Texting and email", "Email inbox", "Email that came in from leads and customers.", "email_inbox", "core.inbox_views.can_manage", None),
    ("Texting and email", "New lead emails", "The follow-up sequence: emails, texts and call reminders.", "lead_sequence", "core.sequence_views.can_manage", None),
    ("Texting and email", "New lead alerts", "Who gets told when a new lead arrives.", "lead_alerts", "core.lead_alert_views.can_manage", None),
    ("Automation", "Automations", "\"When this happens, do that\" rules.", "automations", "core.automation_views.can_manage", None),
    ("Automation", "Estimate follow-ups", "Sent estimates nobody has answered, with a Remind button.", "follow_ups", "core.roles.sees_estimate", None),
    ("Automation", "Calling setup", "Recording notice, transcripts, texting and ringing the lead's owner.", "call_settings", "core.call_views.can_manage", None),
    ("Reports", "Lead sources", "Where leads come from and how far each source gets.", "lead_sources", "core.roles.sees_sales_report", None),
    ("Reports", "Response times", "How fast the team answers new leads.", "response_times", "core.roles.sees_sales_report", None),
    ("Reports", "Rep activity", "Calls, texts and emails per person.", "rep_activity", "core.roles.sees_sales_report", None),
    ("Reports", "Predicted vs actual", "The chance each deal closes, and how the guesses held up.", "close_forecast", "core.roles.sees_sales_report", None),
    ("Reports", "Sales report", "Sales by person and period.", "sales_report", "core.roles.sees_sales_report", None),
]


def _url(name):
    if name == "stalled":
        return reverse("admin:core_prospect_changelist") + "?quiet=stalled"
    return reverse(name)


def _counts(request):
    out = {}
    try:
        from . import texting
        out["texts"] = texting.unseen_count()
    except Exception:
        pass
    try:
        from . import lead_stall
        out["stalled"] = len(lead_stall.stalled())
    except Exception:
        pass
    try:
        from . import call_queue
        out["queue"] = call_queue.build(request.user)["total"]
    except Exception:
        pass
    return out


def visible_cards(request):
    return [c for c in CARDS if import_string(c[4])(request)]


def can_see(request):
    return bool(visible_cards(request))


@never_cache
def sales_hub(request):
    cards = visible_cards(request)
    if not cards:
        raise PermissionDenied
    counts = _counts(request)
    sections = []
    for sec, title, text, name, _perm, key in cards:
        if not sections or sections[-1]["name"] != sec:
            sections.append({"name": sec, "cards": []})
        n = counts.get(key) if key else None
        sections[-1]["cards"].append({"title": title, "text": text, "url": _url(name), "count": n})
    ctx = {**admin.site.each_context(request), "title": "Sales hub", "sections": sections}
    return render(request, "core/sales_hub.html", ctx)
