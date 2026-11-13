"""The slim sidebar (MENU_PROPOSAL.md): about 15 "doors" instead of 128 links. Unfold asks for the menu on every page through navigation(request).

  * CRM_MENU unset: the full menu (settings.NAVIGATION_FULL), exactly as before.
  * CRM_MENU=slim: one door per family of pages (core/tabs.py). A door shows only if the person may open at least one of its pages, links to
    the first of those pages (or the family's overview page when they may open it), and stays highlighted on every page of its family.
    The pages themselves are reached through the tab strips and the hub pages, which still read the full menu.

Nothing here grants access: a page enforces its own permissions, and a door is only a link.
"""
from django.conf import settings
from django.urls import reverse
from django.utils.module_loading import import_string

from . import tabs

# door key -> (title, icon, families it covers, url names to land on first when the person may open them)
FAMILY_DOORS = {
    "my_day": ("My day", "today", ("my_day",), ()),
    "sales": ("Sales", "sell", ("sales",), ("sales_hub",)),
    "estimates": ("Estimates", "request_quote", ("estimates",), ()),
    "jobs": ("Jobs", "home_repair_service", ("jobs", "paperwork"), ()),
    "schedule": ("Schedule", "calendar_month", ("schedule",), ()),
    "invoices": ("Invoices", "receipt_long", ("invoices",), ()),
    "materials": ("Materials", "inventory_2", ("materials",), ()),
    "people": ("People & time", "groups", ("people",), ("people_hub",)),
    "money": ("Money", "insights", ("money", "sales_reports"), ("money_hub",)),
    "marketing": ("Marketing", "storefront", ("marketing",), ("marketing_hub",)),
    "quickbooks": ("QuickBooks", "account_balance", ("quickbooks",), ()),
}

# the sidebar groups, in order: (group title, [door keys])
LAYOUT = [
    ("Home", ["dashboard", "my_day", "field"]),
    ("Work", ["sales", "customers", "estimates", "jobs", "schedule", "invoices", "materials"]),
    ("Business", ["people", "money", "marketing", "quickbooks", "admin"]),
]

ADMIN_GROUPS = ("Setup", "Imports & cleanup")          # the full-menu groups the Admin door covers (all of it lives on the Setup hub)


def full_navigation():
    return settings.NAVIGATION_FULL


def navigation(request):
    """What Unfold shows in the sidebar for this request."""
    if not getattr(settings, "MENU_SLIM", False):
        return settings.NAVIGATION_FULL
    groups = []
    for title, keys in LAYOUT:
        items = [door for door in (_door(key, request) for key in keys) if door]
        if items:
            groups.append({"title": title, "separator": bool(groups), "always_open": True, "items": items})      # short groups: no folding
    return groups


# --- helpers ---------------------------------------------------------------------------------------------------------------------------
def _item(title):
    for group in settings.NAVIGATION_FULL:
        for item in group.get("items", []):
            if item.get("title") == title:
                return item
    return None


def _allowed(item, request):
    perm = item.get("permission")
    return True if not perm else bool(import_string(perm)(request))


def _door(key, request):
    if key == "dashboard":
        link = str(reverse("dashboard"))
        return {"title": "Dashboard", "icon": "dashboard", "link": link, "active": request.path == link}
    if key == "field":
        return _single("Field mode", "touch_app", request)
    if key == "customers":
        return _single("Customers", "people", request)
    if key == "admin":
        return _admin(request)
    title, icon, families, landing = FAMILY_DOORS[key]
    if key == "quickbooks" and not getattr(settings, "ACCOUNTING_SUITE", False):
        return None                                     # the QuickBooks pages are switched off together with the accounting suite (for now)
    openable = [t for family in families for t in tabs.permitted(family, request)]
    if not openable:
        return None
    by_name = {t["name"]: t["url"] for t in openable}
    link = next((by_name[n] for n in landing if n in by_name), openable[0]["url"])
    mine = set(families)
    return {"title": title, "icon": icon, "link": link, "active": bool(mine & set(tabs.families_for_current(request)))}


def _single(title, icon, request):
    """A door that is one existing menu entry (Customers, Field mode): it keeps that entry's own visibility rule."""
    item = _item(title)
    if item is None or not _allowed(item, request):
        return None
    link = str(item["link"])
    return {"title": title, "icon": icon, "link": link, "active": request.path.startswith(link)}


def _admin(request):
    """Admin: the Setup hub, which lists every setup page and every import and cleanup tool. Hidden from anyone who may open none of them."""
    members = [i for g in settings.NAVIGATION_FULL if g.get("title") in ADMIN_GROUPS for i in g.get("items", [])
               if i.get("permission")]                  # an entry with no rule at all (Two-step sign-in) is everyone's own, so it is a My day tab instead
    allowed = [i for i in members if _allowed(i, request)]
    if not allowed:
        return None
    hub = next((i for i in allowed if i.get("title") == "Setup hub"), None)
    link = str((hub or allowed[0])["link"])
    stems = [str(i["link"]) for i in members if str(i["link"]) not in ("", "/app/")]
    return {"title": "Admin", "icon": "settings", "link": link, "active": any(request.path.startswith(s) for s in stems)}
