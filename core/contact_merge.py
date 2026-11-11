"""
Merging duplicate customers (r300). Approval only: nothing here runs unless an owner picks the customer to keep, ticks the ones to fold into it, and confirms.

Housecall Pro made one customer record per job for some commercial customers (19 "University of Central Arkansas"s). Merging moves everything onto the one that is kept:
  * jobs, addresses (an address already on the kept customer is reused, and the buildings and jobs on the duplicate move to it), texts, calls and other history;
  * blank details (phone, email, contact person, source, QuickBooks id) are filled in from the duplicates, never overwritten; "do not text" and "no review / no deposit link" are kept if ANY of them said so;
  * the duplicates' Housecall Pro ids are remembered (ContactAlias) so a later import files new jobs under the kept customer instead of making the duplicate again;
  * QuickBooks matches on the duplicates are dropped (the kept customer and its jobs keep theirs; run Find matches again afterwards).
Each merge is written to the kept customer's change history. It cannot be undone, so the page asks first. Pure data layer (views: core/contact_merge_views.py).
"""
import re
from collections import defaultdict

from django.db import transaction
from django.db.models import Count, Q

from .models import (Building, CallRecord, ChangeLog, Communication, Contact, ContactAlias, Job, Property, Prospect, QbdMatch, ReminderSent, TextMessage, TextSignup)

CORP = {"inc", "llc", "co", "corp", "company", "ltd", "the", "incorporated", "corporation"}
MAX_GROUPS = 60


class MergeError(Exception):
    """A reason nothing was changed; shown as-is."""


def name_key(name):
    words = [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in CORP]
    return " ".join(words)


def _street(value):
    return re.sub(r"[^a-z0-9]", "", (value or "").split(",")[0].lower())


def _rows(contacts):
    stats = {c["pk"]: c for c in Contact.objects.filter(pk__in=[c.pk for c in contacts]).annotate(jobs_n=Count("jobs", distinct=True), props_n=Count("properties", distinct=True)).values("pk", "jobs_n", "props_n")}
    return [{"contact": c, "jobs": stats[c.pk]["jobs_n"], "props": stats[c.pk]["props_n"]} for c in contacts]


def _group(key, label, contacts):
    rows = _rows(contacts)
    rows.sort(key=lambda r: (-r["jobs"], r["contact"].created_at, r["contact"].pk))          # the one with the most jobs, then the oldest, is suggested as the keeper
    return {"key": key, "label": label, "rows": rows, "keeper": rows[0]["contact"].pk}


def find(term=""):
    """Groups of customers whose names match once capitals, punctuation, 'The' and 'Inc/LLC' are ignored; or, with a search word, the customers whose name contains it, as one group
    (for the ones that are the same customer under different names). Customers marked 'not a duplicate' are left out of the automatic groups."""
    term = " ".join((term or "").split())
    if term:
        found = list(Contact.objects.filter(name__icontains=term).order_by("name")[:200])
        return [_group(f"search:{term}", f'Customers with "{term}" in the name', found)] if len(found) > 1 else []
    by_key = defaultdict(list)
    for pk, name in Contact.objects.filter(merge_reviewed=False).values_list("pk", "name"):
        key = name_key(name)
        if key:
            by_key[key].append(pk)
    big = sorted(((k, ids) for k, ids in by_key.items() if len(ids) > 1), key=lambda kv: -len(kv[1]))[:MAX_GROUPS]
    out = []
    for key, ids in big:
        contacts = list(Contact.objects.filter(pk__in=ids).order_by("pk"))
        out.append(_group(key, contacts[0].name, contacts))
    return out


def mark_separate(contact_ids):
    return Contact.objects.filter(pk__in=[int(i) for i in contact_ids if str(i).isdigit()]).update(merge_reviewed=True)


def _move_property(loser_prop, keeper, keeper_props):
    key = _street(loser_prop.address) + re.sub(r"\D", "", loser_prop.zip_code or "")[:5]
    same = keeper_props.get(key)
    if same is None:
        loser_prop.contact = keeper
        loser_prop.save(update_fields=["contact", "updated_at"])
        keeper_props[key] = loser_prop
        return
    taken = set(same.buildings.values_list("name", flat=True))
    for b in loser_prop.buildings.all():
        name = b.name
        if name in taken:                         # the same building name at the same address: keep both, tell them apart
            name = f"{b.name} (merged)"[:120]
            n = 1
            while name in taken:
                n += 1
                name = f"{b.name} (merged {n})"[:120]
        b.property, b.name = same, name
        b.save(update_fields=["property", "name", "updated_at"])
        taken.add(name)
    Job.objects.filter(site=loser_prop).update(site=same)
    if same.notes != loser_prop.notes and loser_prop.notes:
        same.notes = (same.notes + "\n" if same.notes else "") + loser_prop.notes
        same.save(update_fields=["notes", "updated_at"])
    loser_prop.delete()


def merge(keeper_id, loser_ids, user=None):
    """Fold the losers into the keeper. Returns {"customers", "jobs", "addresses"}. Raises MergeError when the request makes no sense."""
    losers_ids = {int(i) for i in loser_ids if str(i).isdigit()} - {int(keeper_id)}
    if not losers_ids:
        raise MergeError("Tick at least one customer besides the one being kept.")
    with transaction.atomic():
        keeper = Contact.objects.select_for_update().filter(pk=keeper_id).first()
        losers = list(Contact.objects.select_for_update().filter(pk__in=losers_ids).order_by("pk"))
        if keeper is None or len(losers) != len(losers_ids):
            raise MergeError("One of those customers no longer exists. Reload the page.")
        keeper_props = {}
        for p in Property.objects.filter(contact=keeper).order_by("pk"):
            keeper_props.setdefault(_street(p.address) + re.sub(r"\D", "", p.zip_code or "")[:5], p)
        totals = {"customers": 0, "jobs": 0, "addresses": 0}
        notes = []
        for lo in losers:
            for field in ("phone", "email", "contact_person", "source", "qbo_id", "sms_consent_how"):
                if not getattr(keeper, field) and getattr(lo, field):
                    setattr(keeper, field, getattr(lo, field))
            if not keeper.sms_consent_at and lo.sms_consent_at:
                keeper.sms_consent_at = lo.sms_consent_at
            for flag in ("sms_opt_out", "no_review", "no_deposit_link"):
                if getattr(lo, flag):
                    setattr(keeper, flag, True)
            if lo.hcp_id:
                ContactAlias.objects.update_or_create(hcp_id=lo.hcp_id, defaults={"contact": keeper, "old_name": lo.name[:200]})
                if not keeper.hcp_id:
                    keeper.hcp_id = lo.hcp_id
                    ContactAlias.objects.filter(hcp_id=lo.hcp_id).delete()
            totals["jobs"] += Job.objects.filter(primary_contact=lo).update(primary_contact=keeper)
            for p in list(Property.objects.filter(contact=lo).order_by("pk")):
                _move_property(p, keeper, keeper_props)
                totals["addresses"] += 1
            for model, field in ((TextSignup, "contact"), (Prospect, "converted_contact"), (Communication, "contact"), (ReminderSent, "contact"), (TextMessage, "contact"), (CallRecord, "contact")):
                model.objects.filter(**{field: lo}).update(**{field: keeper})
            QbdMatch.objects.filter(contact=lo).delete()
            ContactAlias.objects.filter(contact=lo).update(contact=keeper)
            notes.append(f"{lo.name} (#{lo.pk})")
            lo.delete()
            totals["customers"] += 1
        keeper.save()
        ChangeLog.objects.create(user=user, who=((user.get_full_name() or user.get_username())[:150] if user else ""), action=ChangeLog.Action.CHANGED, model="contact", label=keeper.name[:200],
                                 object_id=keeper.pk, object_repr=keeper.name[:200],
                                 changes=[{"field": "Merged customers", "old": "", "new": f"Merged in {totals['customers']} duplicate customer{'s' if totals['customers'] != 1 else ''}: " + "; ".join(notes)[:1500]}])
    return totals
