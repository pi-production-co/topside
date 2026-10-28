"""
Finding the same person twice on the Prospects list, and merging them into one.

  find()                       -> groups of prospects who share a phone number, an email, or the same name and street address
  merge(keeper_id, other_ids)  -> folds the others into the keeper (blanks filled in, calls and emails moved over, notes joined), then removes them

People who already became customers are never touched. Merging only ever adds information to the keeper; nothing the keeper already has is overwritten.
"""
import re

from django.db import transaction
from django.utils import timezone

from . import sms
from .models import CallRecord, LeadLog, Prospect, SequenceSend

RANK = {Prospect.Status.NOT_A_FIT: 0, Prospect.Status.NEW: 1, Prospect.Status.CONTACTED: 2, Prospect.Status.VETTING: 3, Prospect.Status.QUALIFIED: 4}
FILL = ["phone", "email", "address", "city", "state", "zip_code", "source", "interest", "assigned_to_id"]


def _addr(p):
    a = re.sub(r"[^a-z0-9]+", " ", (p.address or "").lower()).strip()
    n = re.sub(r"[^a-z0-9]+", " ", (p.name or "").lower()).strip()
    return f"{n}|{a}" if a and n else ""


def keys(p):
    out = set()
    ph = sms.normalize(p.phone) if p.phone else ""
    if ph:
        out.add("p:" + ph)
    if p.email:
        out.add("e:" + p.email.lower())
    if _addr(p):
        out.add("a:" + _addr(p))
    return out


def _score(p, calls):
    return (RANK.get(p.status, 1), bool(p.first_contact_at), calls.get(p.pk, 0), -p.pk)


def find():
    """[{'people': [prospect...], 'keeper': pk, 'why': [...]}] biggest groups first. Each prospect gets .call_count."""
    people = list(Prospect.objects.exclude(status=Prospect.Status.CONVERTED).select_related("assigned_to").order_by("created_at", "pk"))
    calls = {}
    for pk in CallRecord.objects.filter(prospect__isnull=False).values_list("prospect_id", flat=True):
        calls[pk] = calls.get(pk, 0) + 1
    parent = {p.pk: p.pk for p in people}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner, why = {}, {}
    for p in people:
        for k in keys(p):
            if k in owner:
                parent[root(p.pk)] = root(owner[k])
                why.setdefault(k, set()).update({owner[k], p.pk})
            else:
                owner[k] = p.pk
    groups = {}
    for p in people:
        p.call_count = calls.get(p.pk, 0)
        groups.setdefault(root(p.pk), []).append(p)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        pks = {m.pk for m in members}
        reasons = []
        for k, ids in why.items():
            if ids & pks:
                reasons.append({"p": "Same phone", "e": "Same email", "a": "Same name and address"}[k[0]])
        out.append({"people": members, "keeper": max(members, key=lambda p: _score(p, calls)).pk, "why": sorted(set(reasons))})
    out.sort(key=lambda g: (-len(g["people"]), g["people"][0].pk))
    return out


@transaction.atomic
def merge(keeper_id, other_ids, now=None):
    """Fold the others into the keeper. Returns {'merged': n, 'keeper': Prospect}. Raises ValueError for bad input."""
    now = now or timezone.now()
    others = [o for o in other_ids if o != keeper_id]
    k = Prospect.objects.select_for_update().filter(pk=keeper_id).first()
    rows = list(Prospect.objects.select_for_update().filter(pk__in=others))
    if not k or not rows or len(rows) != len(set(others)):
        raise ValueError("Those people were not found. Refresh the page and try again.")
    if k.status == Prospect.Status.CONVERTED or any(o.status == Prospect.Status.CONVERTED for o in rows):
        raise ValueError("Someone in that group is already a customer, so it can't be merged here.")
    rows.sort(key=lambda o: o.pk)
    notes = [k.notes] if k.notes else []
    for o in rows:
        for f in FILL:
            if not getattr(k, f):
                setattr(k, f, getattr(o, f))
        for f in ("contact_verified", "address_verified", "decision_maker", "email_opt_out", "sequence_stopped"):
            if getattr(o, f):
                setattr(k, f, True)
        if o.first_contact_at and (not k.first_contact_at or o.first_contact_at < k.first_contact_at):
            k.first_contact_at = o.first_contact_at
        if o.follow_up_on and (not k.follow_up_on or o.follow_up_on < k.follow_up_on):
            k.follow_up_on = o.follow_up_on
        if RANK.get(o.status, 1) > RANK.get(k.status, 1):
            k.status = o.status
        if o.created_at and o.created_at < k.created_at:
            k.created_at = o.created_at
        if o.notes:
            notes.append(f"--- Merged in {o.name} on {timezone.localtime(now):%b} {timezone.localtime(now).day} ---\n{o.notes}")
        else:
            notes.append(f"--- Merged in {o.name} on {timezone.localtime(now):%b} {timezone.localtime(now).day} ---")
    k.notes = "\n".join(notes)
    k.save()
    ids = [o.pk for o in rows]
    CallRecord.objects.filter(prospect_id__in=ids).update(prospect=k)
    SequenceSend.objects.filter(prospect_id__in=ids).update(prospect=k)
    LeadLog.objects.filter(prospect_id__in=ids).update(prospect=k)
    Prospect.objects.filter(pk__in=ids).delete()
    return {"merged": len(ids), "keeper": k}
