"""
Lead lists: the extra filters on the Prospects page, the bulk actions, and "work this list in the call queue".

A lead list is just the Prospects page with filters set, saved with the existing Saved views bar (core/saved_filters.py).
`ids()` replays a saved list's address through the admin so the call queue works exactly the people the list shows.
"""
import csv
import io
from urllib.parse import parse_qsl

from django.contrib import admin
from django.test import RequestFactory
from django.utils import timezone

from . import lead_score
from .models import Prospect


def _open(qs):
    return qs.exclude(status__in=(Prospect.Status.NOT_A_FIT, Prospect.Status.CONVERTED))


class LeadScoreFilter(admin.SimpleListFilter):
    title = "Lead score"
    parameter_name = "score"

    def lookups(self, request, model_admin):
        return (("hot", "Hot (70+)"), ("warm", "Warm (40 to 69)"), ("cold", "Cold (under 40)"))

    def queryset(self, request, queryset):
        if self.value() not in ("hot", "warm", "cold"):
            return queryset
        now = timezone.now()
        phones = lead_score.customer_phones()
        pks = [p.pk for p in _open(queryset) if lead_score.score(p, now, phones)["grade"] == self.value()]
        return queryset.filter(pk__in=pks)


class CalledFilter(admin.SimpleListFilter):
    title = "Calls"
    parameter_name = "called"

    def lookups(self, request, model_admin):
        return (("no", "Never called"), ("yes", "Called at least once"))

    def queryset(self, request, queryset):
        if self.value() == "no":
            return queryset.filter(first_contact_at__isnull=True)
        if self.value() == "yes":
            return queryset.filter(first_contact_at__isnull=False)
        return queryset


class FollowUpFilter(admin.SimpleListFilter):
    title = "Follow-up"
    parameter_name = "follow"

    def lookups(self, request, model_admin):
        return (("due", "Due today or overdue"), ("later", "Set for a later day"), ("none", "No follow-up set"))

    def queryset(self, request, queryset):
        today = timezone.localdate()
        if self.value() == "due":
            return _open(queryset).filter(follow_up_on__lte=today)
        if self.value() == "later":
            return queryset.filter(follow_up_on__gt=today)
        if self.value() == "none":
            return queryset.filter(follow_up_on__isnull=True)
        return queryset


class StalledFilter(admin.SimpleListFilter):
    title = "Gone quiet"
    parameter_name = "quiet"

    def lookups(self, request, model_admin):
        return (("stalled", "No contact for a week and no follow-up planned"),)

    def queryset(self, request, queryset):
        if self.value() == "stalled":
            from . import lead_stall
            return queryset.filter(pk__in=[p.pk for p in lead_stall.stalled()])
        return queryset


class EmailFilter(admin.SimpleListFilter):
    title = "Email"
    parameter_name = "mail"

    def lookups(self, request, model_admin):
        return (("has", "Has an email address"), ("none", "No email address"), ("auto", "Getting the automatic emails"), ("stopped", "Emails stopped or unsubscribed"))

    def queryset(self, request, queryset):
        v = self.value()
        if v == "has":
            return queryset.exclude(email="")
        if v == "none":
            return queryset.filter(email="")
        if v == "auto":
            return _open(queryset).exclude(email="").filter(email_opt_out=False, sequence_stopped=False).exclude(status=Prospect.Status.QUALIFIED)
        if v == "stopped":
            from django.db.models import Q
            return queryset.filter(Q(email_opt_out=True) | Q(sequence_stopped=True))
        return queryset


def ids(user, query):
    """The prospect ids the Prospects page shows for this saved address (the part after the "?"). Empty list means "nobody"."""
    pairs = [(k, v) for k, v in parse_qsl((query or "").lstrip("?")[:1000]) if k not in ("p", "page")]
    req = RequestFactory().get("/", dict(pairs))
    req.user = user
    ma = admin.site._registry[Prospect]
    cl = ma.get_changelist_instance(req)
    return set(cl.queryset.values_list("pk", flat=True))


def export_csv(queryset):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Name", "Phone", "Email", "Address", "City", "State", "Zip", "Source", "Looking for", "Status", "Assigned to", "Follow up on", "Lead score", "Added"])
    now = timezone.now()
    phones = lead_score.customer_phones()
    for p in queryset.select_related("assigned_to"):
        sc = lead_score.score(p, now, phones)
        w.writerow([p.name, p.phone, p.email, p.address, p.city, p.state, p.zip_code, p.source, p.get_interest_display(), p.get_status_display(),
                    p.assigned_to.name if p.assigned_to else "", p.follow_up_on or "", f"{sc['label']} {sc['points']}", timezone.localtime(p.created_at).date()])
    return out.getvalue()
