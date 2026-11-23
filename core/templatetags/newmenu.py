"""The 'Create new' menu at the top of the sidebar: only what this person may create."""
from django import template
from django.urls import reverse

register = template.Library()

# (label, icon, permission, url name). Estimates and invoices start from a job, so they open a find-a-job page first.
ITEMS = [
    ("Customer", "person_add", "core.add_contact", "admin:core_contact_add"),
    ("Prospect", "person_search", "core.add_prospect", "admin:core_prospect_add"),
    ("Job", "work", "core.add_job", "admin:core_job_add"),
    ("Create estimate", "request_quote", "core.add_estimate", "estimate_pick_job"),
    ("Invoice", "receipt_long", "core.add_invoice", "invoice_pick_job"),
    ("Change order", "difference", "core.add_changeorder", "change_orders"),
]


def items_for(user):
    return [{"label": label, "icon": icon, "url": reverse(name)} for label, icon, perm, name in ITEMS if user.has_perm(perm)]


@register.simple_tag(takes_context=True)
def create_new_items(context):
    request = context.get("request")
    user = getattr(request, "user", None)
    return items_for(user) if user and user.is_authenticated else []
