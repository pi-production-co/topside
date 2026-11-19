"""
Getting started (r341): a welcome tour shown once to a new login, and a Getting started page with a first-steps checklist that fits the person's role.

  * What a person is shown is built from what THEY can open: each step names a page, and a step whose page the person may not open is left out. The check is the same one the sidebar and
    the help button use (core/assistant.pages_for), so nothing here can point at a page that would answer "not allowed".
  * The wording lives in this file (STEPS and TOUR_*). Change it here.
  * Progress is one row per login (OnboardingProgress): whether the tour was seen, and the checklist steps ticked. No row yet = a new login = the tour is shown once.
    Everyone who had a login when this was added was marked as having seen it, so only people added later get the tour on their own; anyone can replay it.
  * Nothing here changes any customer, job or money record.
"""
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from . import assistant, branding, myday
from .models import OnboardingProgress

# What each kind of person does first. (key, title, what it is for, url name). A step is only shown when that person may open the page.
EVERYONE = [
    ("today", "Open Today", "Your visits for the day, the clock, and anything assigned to you, all in one place.", "myday"),
    ("tasks", "Check your tasks", "Things you have been asked to do, with due dates. Tick them off as you finish.", "tasks"),
    ("two_step", "Turn on two-step sign-in", "Adds a code from your phone when you sign in, so a stolen password is not enough. It takes about two minutes.", "two_step"),
]
STEPS = {
    "boss": [
        ("dashboard", "See how the business is doing", "The Dashboard shows where jobs and money stand right now.", "dashboard"),
        ("pipeline", "Walk through the job pipeline", "Every job sits in a stage, from lead to paid. Open a job to see everything about it.", "pipeline_board"),
        ("money", "Look at the money summary", "What has been billed, what is owed, and how jobs are earning.", "money_summary"),
        ("people", "Add your team", "Each person gets a name and a role, and the role decides what they can see and do.", "admin:core_employee_changelist"),
        ("setup", "Look through Setup", "Company details, branding, automations, backups and the connections to other systems.", "setup_hub"),
    ],
    "office": [
        ("pipeline", "Find a job in the pipeline", "Every job sits in a stage, from lead to paid. Open a job to see everything about it.", "pipeline_board"),
        ("jobs", "Search all jobs", "The full list of jobs, with a search box and filters.", "admin:core_job_changelist"),
        ("schedule", "See the schedule", "Who is going where, and when.", "schedule_board"),
        ("daysheet", "Print a crew day sheet", "A one-page sheet for each crew: where to go, who to call, and notes.", "day_sheet"),
        ("unpaid", "Check unpaid invoices", "What customers still owe, oldest first.", "unpaid_invoices"),
    ],
    "dispatcher": [
        ("schedule", "Open the schedule board", "Who is going where, and when. This is where visits are planned.", "schedule_board"),
        ("visits", "See the visit list", "Every visit as a list.", "visit_list"),
        ("daysheet", "Print a crew day sheet", "A one-page sheet for each crew: where to go, who to call, and notes.", "day_sheet"),
        ("pipeline", "Find a job in the pipeline", "Every job sits in a stage, from lead to paid.", "pipeline_board"),
    ],
    "sales": [
        ("prospects", "Look at your prospects", "Everyone who has asked about a roof and has not become a job yet.", "admin:core_prospect_changelist"),
        ("callqueue", "Work the call queue", "Who to call next, one person at a time, with what to say.", "call_queue"),
        ("estimates", "Open your estimates", "Quotes you have written, with their status and total.", "admin:core_estimate_changelist"),
        ("followups", "Check estimate follow-ups", "Estimates that were sent and are waiting for an answer.", "follow_ups"),
    ],
    "pm": [
        ("pipeline", "Walk through the job pipeline", "Every job sits in a stage, from lead to paid. Open a job to see everything about it.", "pipeline_board"),
        ("stuck", "See which jobs are stuck", "Jobs that have been waiting too long in a stage.", "stuck_jobs"),
        ("schedule", "See the schedule", "Who is going where, and when.", "schedule_board"),
        ("deliveries", "Check deliveries", "Material orders on their way to jobs.", "deliveries"),
    ],
    "warehouse": [
        ("orders", "Open material orders", "Orders to suppliers, with what was ordered and what has arrived.", "admin:core_materialorder_changelist"),
        ("deliveries", "Check deliveries", "Material orders on their way to jobs.", "deliveries"),
        ("suppliers", "Look at your suppliers", "Who you buy from, with their contact details.", "admin:core_supplier_changelist"),
        ("pricebook", "Browse the price book", "The materials and prices Topside knows about.", "admin:core_pricebookitem_changelist"),
    ],
    "marketing": [
        ("posts", "Open Posts", "Social posts, written and scheduled in one place.", "marketing_home"),
        ("reviews", "Look at review requests", "Asking finished customers for a review.", "review_requests"),
    ],
    "books": [
        ("unpaid", "Check unpaid invoices", "What customers still owe, oldest first.", "unpaid_invoices"),
        ("money", "Look at the money summary", "What has been billed, what is owed, and how jobs are earning.", "money_summary"),
        ("quickbooks", "See the QuickBooks connection", "How Topside and QuickBooks talk to each other.", "qbd_link"),
        ("orders", "Open material orders", "Orders to suppliers, with what was ordered and what has arrived.", "admin:core_materialorder_changelist"),
    ],
    "crew": [
        ("clock", "Clock in on Today", "Your visits are listed on Today. Use Clock in when you start, and Clock out when you finish. If you forget, use Fix a time at the bottom of the page.", "myday"),
        ("field", "Try Field mode on your phone", "A big-button version of Topside made for use on a roof or in a truck.", "field_mode"),
        ("mywork", "See everything assigned to you", "Jobs and visits that are yours.", "my_work"),
    ],
}
TRACK_OF_ROLE = {
    "owner": "boss", "executive": "boss", "office": "office", "dispatcher": "dispatcher", "sales": "sales", "pm": "pm", "warehouse": "warehouse",
    "marketing": "marketing", "bookkeeper": "books", "accountant": "books", "crew_lead": "crew", "laborer": "crew",
}

TOUR_WELCOME = "{name} is where the whole company runs jobs, from the first phone call to the final payment. This one-minute tour shows you where things are. You can skip it, and you can play it again any time from Getting started."
TOUR_SEARCH = ("The search box at the top finds customers, jobs, phone numbers and addresses. Start typing and pick a result.",
               "If you cannot find a page, the purple Ask Topside button in the bottom-right corner will point you to it. Type what you are trying to do, in your own words.")


def _employee(user):
    return myday.employee_for(user)


def tracks_for(user):
    """The kinds of work this login does, main role first: ['office', 'books'] for an Office employee who is also a Bookkeeper. A login with no employee record that is a superuser counts as an owner."""
    emp = _employee(user)
    if emp is not None:
        out = []
        for role in emp.all_roles:
            t = TRACK_OF_ROLE.get(role)
            if t and t not in out:
                out.append(t)
        return out
    return ["boss"] if getattr(user, "is_superuser", False) else []


def role_label(user):
    emp = _employee(user)
    return emp.roles_label if emp is not None else ("Owner" if getattr(user, "is_superuser", False) else "")


def _openable(request):
    return {p["url"]: p for p in assistant.pages_for(request)}


def _resolve(name):
    try:
        return str(reverse(name))
    except NoReverseMatch:
        return ""


def steps_for(request):
    """[{key, title, text, url}] for this person: their role's steps first, then the ones for everyone, each only when they may open its page. Without repeats."""
    open_urls = _openable(request)
    out, seen = [], set()
    entries = []
    for t in tracks_for(request.user):
        entries += STEPS.get(t, [])
    entries += EVERYONE
    for key, title, text, url_name in entries:
        url = _resolve(url_name)
        if not url or key in seen or url not in open_urls:
            continue
        seen.add(key)
        if key == "two_step":
            from . import two_step
            if two_step.required_for(request.user) and two_step.start_date() is not None:
                text = "Your role requires it. " + text
        out.append({"key": key, "title": title, "text": text, "url": url})
    return out


def progress(user):
    return OnboardingProgress.objects.filter(user=user).first()


def checklist(request):
    """steps_for() plus `done` on each, and the counts."""
    prog = progress(request.user)
    done = set((prog.done_keys if prog else []) or [])
    steps = steps_for(request)
    for s in steps:
        s["done"] = s["key"] in done
    return steps


def set_done(user, key, done):
    """Tick or untick one step. Only a step this login can have (ignored otherwise: a made-up key is never stored)."""
    prog, _ = OnboardingProgress.objects.get_or_create(user=user)
    keys = list(prog.done_keys or [])
    if done and key not in keys:
        keys.append(key)
    if not done and key in keys:
        keys.remove(key)
    prog.done_keys = keys
    prog.save(update_fields=["done_keys", "updated_at"])
    return prog


def tour_seen(user):
    prog = progress(user)
    return bool(prog and prog.tour_done_at)


def finish_tour(user, skipped=False):
    prog, _ = OnboardingProgress.objects.get_or_create(user=user)
    prog.tour_done_at, prog.tour_skipped = timezone.now(), bool(skipped)
    prog.save(update_fields=["tour_done_at", "tour_skipped", "updated_at"])
    return prog


def menu_summary(request):
    """[(group title, [page titles])] for the sidebar groups this person can see, in order (at most six pages named per group)."""
    from . import menu
    groups = []
    for g in menu.navigation(request):
        titles = []
        for item in g.get("items", []):
            try:
                perm = item.get("permission")
                if perm and not (import_string(perm)(request) if isinstance(perm, str) else perm(request)):
                    continue
            except Exception:                                              # one odd entry must not break the tour
                continue
            if item.get("title"):
                titles.append(str(item["title"]))
        if titles and g.get("title"):
            groups.append((str(g["title"]), titles[:6]))
    return groups


def tour_steps(request):
    """The welcome tour as plain data for the browser: [{title, text, items: [{label, text, url}]}]. Built for THIS person."""
    user = request.user
    first = (user.first_name or user.get_username()).strip()
    company = branding.site_title(request)
    steps = [{"title": f"Welcome, {first}!", "text": TOUR_WELCOME.format(name=company) + (f" You are signed in as {role_label(user)}." if role_label(user) else ""), "items": []}]
    groups = menu_summary(request)
    if groups:
        steps.append({"title": "The menu on the left", "text": "Everything you can open is in the menu on the left. Your role decides what shows up, so you only see what is yours.",
                      "items": [{"label": g, "text": ", ".join(t), "url": ""} for g, t in groups[:8]]})
    steps.append({"title": "Finding things", "text": TOUR_SEARCH[0] + ("\n\n" + TOUR_SEARCH[1] if assistant.enabled() else ""), "items": []})
    mine = checklist(request)[:4]
    if mine:
        steps.append({"title": "Good first steps for you", "text": "These fit your role. Each one opens the page. There is a longer checklist on Getting started.",
                      "items": [{"label": s["title"], "text": s["text"], "url": s["url"]} for s in mine]})
    steps.append({"title": "You can come back any time", "text": "Getting started is in the menu under My day. It keeps your checklist and can play this tour again. If anything confuses you, use Send feedback there and tell us. Have a good first day!", "items": []})
    return steps
