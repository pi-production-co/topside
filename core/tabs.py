"""Tab strips: a row of tabs shown at the top of every page in a family, so related pages sit behind one door in the menu.
(See MENU_PROPOSAL.md.) Each tab is an existing page: nothing about a page's address or what it does changes.

A tab is shown only to people who may open it, using the same permission checks the sidebar uses. The whole feature is off until
CRM_MENU=slim is set on the host (settings.MENU_SLIM), so the team sees no difference until you choose.

To add a family: add it to FAMILIES, then put {% load tabstrip %}{% tab_strip "family" %} at the top of each page's content.
"""
from django.conf import settings
from django.urls import NoReverseMatch, reverse
from django.utils.module_loading import import_string

# family -> [(tab label, url name, permission function path or None)]
FAMILIES = {
    "my_day": [
        ("Today", "myday", "core.myday.has_employee"),
        ("Tasks", "tasks", "core.tasks.sees_my_tasks"),
        ("My work", "my_work", "core.my_work.sees_my_work"),
        ("Mentions", "mentions", "core.mentions.sees_mentions"),
        ("Calendar feed", "calendar_feed", "core.calendar_feed.can_use"),
    ],
    "jobs": [
        ("Pipeline", "pipeline_board", "core.roles.sees_job"),
        ("All jobs", "admin:core_job_changelist", "core.roles.sees_job"),
        ("Stuck and waiting", "stuck_jobs", "core.roles.sees_job"),
        ("Timelines", "gantt", "core.roles.sees_job"),
        ("Overview", "jobs_hub", "core.hubs.can_see_jobs"),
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
}


def enabled():
    return bool(getattr(settings, "MENU_SLIM", False))


def tabs_for(family, request):
    """[{'label', 'url', 'active'}] for the tabs this person may open. Empty when the feature is off, or only one tab would show."""
    if not enabled() or family not in FAMILIES:
        return []
    current = getattr(getattr(request, "resolver_match", None), "url_name", None)
    out = []
    for label, name, perm in FAMILIES[family]:
        try:
            if perm and not import_string(perm)(request):
                continue
            url = reverse(name)
        except NoReverseMatch:
            continue
        out.append({"label": label, "url": url, "active": name.split(":")[-1] == current})
    return out if len(out) > 1 else []        # one tab on its own is just a heading
