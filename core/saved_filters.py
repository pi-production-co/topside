"""
Saved filters: name the filters you have set on a list page and come back to them with one click.

A saved filter is just a page address plus the part after the "?" (stage, search words, sort...). Opening one
goes to that address, so the page itself still decides what you may see. Yours are private unless you tick
"share with the team". Only list pages the CRM knows about can be saved, so a saved filter can never point
anywhere else. Pure data layer (no HTML) so it can be unit-tested.
"""
from urllib.parse import parse_qsl, urlencode

from django.urls import NoReverseMatch, reverse

from .models import SavedFilter

NAME_MAX = 60
QUERY_MAX = 1000
PER_USER_MAX = 60
DROP = {"page", "p", "csrfmiddlewaretoken", "_changelist_filters", "_popup", "_to_field"}

PAGES = (
    "schedule_board", "visit_list", "customer_directory", "pipeline_board", "unpaid_invoices", "profit_report",
    "admin:core_job_changelist", "admin:core_contact_changelist", "admin:core_prospect_changelist", "admin:core_property_changelist",
    "admin:core_invoice_changelist", "admin:core_estimate_changelist", "admin:core_timeentry_changelist",
    "admin:core_insuranceclaim_changelist", "admin:core_scheduleentry_changelist",
)


class SavedFilterError(Exception):
    """Something the person can fix; the message is shown to them."""


def allowed_paths():
    out = set()
    for name in PAGES:
        try:
            out.add(reverse(name))
        except NoReverseMatch:
            continue
    return out


def clean_query(raw):
    """Keep real filters only (no page number, no tokens), as a tidy address fragment."""
    if not isinstance(raw, str):
        raise SavedFilterError("The filters were not understood. Refresh the page and try again.")
    pairs = [(k, v) for k, v in parse_qsl(raw.lstrip("?"), keep_blank_values=False) if k not in DROP and v.strip()]
    if any(k == "lane" for k, _ in pairs):
        pairs = [(k, v) for k, v in pairs if k != "start"]     # a saved schedule view should open on the current week
    if not pairs:
        raise SavedFilterError("Set at least one filter, a search or a sort first, then save it.")
    q = urlencode(pairs)
    if len(q) > QUERY_MAX:
        raise SavedFilterError("That is too many filters to save.")
    return q


def _path(path):
    if path not in allowed_paths():
        raise SavedFilterError("Filters can't be saved on this page.")
    return path


def listing(user, path):
    """Yours first, then the team's shared ones, as plain dicts the page script can show."""
    path = _path(path)
    qs = SavedFilter.objects.filter(path=path).select_related("user")
    mine = [f for f in qs if f.user_id == user.pk]
    theirs = [f for f in qs if f.user_id != user.pk and f.shared]
    out = []
    for f in sorted(mine, key=lambda f: f.name.lower()) + sorted(theirs, key=lambda f: f.name.lower()):
        owner = f.user.get_full_name() or f.user.get_username()
        out.append({"id": f.pk, "name": f.name, "query": f.query, "shared": f.shared, "mine": f.user_id == user.pk, "owner": owner,
                    "can_delete": f.user_id == user.pk or user.is_superuser})
    return out


def save(user, path, name, query, shared=False):
    path = _path(path)
    name = " ".join(str(name or "").split())
    if not name:
        raise SavedFilterError("Give this view a name.")
    if len(name) > NAME_MAX:
        raise SavedFilterError(f"Keep the name under {NAME_MAX} characters.")
    query = clean_query(query)
    existing = SavedFilter.objects.filter(user=user, path=path, name__iexact=name).first()
    if not existing and SavedFilter.objects.filter(user=user).count() >= PER_USER_MAX:
        raise SavedFilterError("You have a lot of saved views. Delete some you no longer use first.")
    if existing:
        existing.name, existing.query, existing.shared = name, query, bool(shared)
        existing.save()
        return existing, False
    return SavedFilter.objects.create(user=user, path=path, name=name, query=query, shared=bool(shared)), True


def delete(user, filter_id):
    if isinstance(filter_id, bool) or not isinstance(filter_id, int):
        raise SavedFilterError("The request was not understood. Refresh the page and try again.")
    f = SavedFilter.objects.filter(pk=filter_id).first()
    if not f or not (f.user_id == user.pk or user.is_superuser):
        raise SavedFilterError("That saved view no longer exists, or isn't yours to delete.")
    f.delete()
    return f
