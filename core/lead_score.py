"""
Lead scoring: a plain 0 to 100 number for how worth calling a prospect is, with the reasons shown.

Nothing is hidden or learned in secret. It starts at BASE and adds or takes away points for:
  where they came from   (only once that source has SOURCE_MIN_JOBS jobs of history; compared with the company-wide close rate)
  what they want         (a new roof, storm damage or a commercial building rate above a small repair)
  how well we know them  (spoke to them, property confirmed, decision maker, email, address, already a customer)
  how fresh they are     (a request from today beats one from last month)
  what has happened      (a visit was set; or we have rung several times with no answer)
Hot is HOT_AT or more, Cold is under WARM_AT. Change the numbers at the top of this file to change the scoring.
"""
import time
from datetime import timedelta

from django.db.models.signals import post_delete, post_save
from django.utils import timezone

from . import leads, sms
from .models import Contact

BASE = 40
HOT_AT, WARM_AT = 70, 40
SOURCE_MIN_JOBS = 5
SOURCE_DAYS = 365
NEED_POINTS = {"retail": 10, "insurance": 12, "commercial": 10, "construction": 6, "pmp": 4, "repair": -5}
_CACHE = {"at": 0, "rates": None}


def reset():
    _CACHE.update(at=0, rates=None)
    _PHONES.update(at=0.0, set=None)


def source_rates(now=None):
    """({normalised source: close rate %}, overall close rate %), recomputed at most every five minutes."""
    if _CACHE["rates"] is not None and time.time() - _CACHE["at"] < 300:
        return _CACHE["rates"]
    today = timezone.localdate(now)
    rows, tot = leads.source_report(today - timedelta(days=SOURCE_DAYS), today)
    rates = {leads._norm(r["source"]): float(r["close_rate"]) for r in rows if r["jobs"] >= SOURCE_MIN_JOBS and r["close_rate"] is not None and r["source"] != "(no source)"}
    overall = float(tot["close_rate"]) if tot["jobs"] >= SOURCE_MIN_JOBS and tot["close_rate"] is not None else None
    _CACHE.update(at=time.time(), rates=(rates, overall))
    return _CACHE["rates"]


_PHONES = {"at": 0.0, "set": None}
PHONES_SECONDS = 120


def _forget_phones(**kwargs):
    _PHONES.update(at=0.0, set=None)


post_save.connect(_forget_phones, sender=Contact, dispatch_uid="lead_score_phones_save")
post_delete.connect(_forget_phones, sender=Contact, dispatch_uid="lead_score_phones_delete")


def _customer_phones():
    """Every customer phone number, normalised. Kept for a couple of minutes and dropped the moment a customer is saved or deleted, so scoring a
    long call queue or prospect list does not search the customer table once per prospect."""
    if _PHONES["set"] is None or time.time() - _PHONES["at"] > PHONES_SECONDS:
        found = frozenset(x for x in (sms.normalize(p) for p in Contact.objects.exclude(phone="").values_list("phone", flat=True)) if x)
        _PHONES.update(at=time.time(), set=found)
    return _PHONES["set"]


def customer_phones():
    return _customer_phones()


def _customer(prospect, phones=None):
    n = sms.normalize(prospect.phone)
    return bool(n) and n in (phones if phones is not None else _customer_phones())


def score(prospect, now=None, phones=None):
    """{'points', 'grade', 'label', 'reasons': [(text, points)]}"""
    now = now or timezone.now()
    reasons = []

    def add(text, pts):
        reasons.append((text, pts))

    rates, overall = source_rates(now)
    rate = rates.get(leads._norm(prospect.source))
    if rate is not None and overall:
        ratio = rate / overall
        if ratio >= 1.5:
            add(f"{prospect.source} leads close well ({rate:.0f}% vs {overall:.0f}% overall)", 15)
        elif ratio >= 1.1:
            add(f"{prospect.source} leads close a bit better than average", 8)
        elif ratio <= 0.5:
            add(f"{prospect.source} leads rarely close ({rate:.0f}% vs {overall:.0f}% overall)", -10)
        elif ratio <= 0.9:
            add(f"{prospect.source} leads close a bit worse than average", -4)
    pts = NEED_POINTS.get(prospect.interest)
    if pts:
        add({"retail": "Wants a new roof", "insurance": "Storm or insurance work", "commercial": "Commercial building", "pmp": "Commercial flat roof work", "repair": "Only a repair", "construction": "General construction"}[prospect.interest], pts)
    if prospect.decision_maker:
        add("Is the decision maker", 10)
    if prospect.contact_verified:
        add("We have spoken with them", 6)
    if prospect.address_verified:
        add("Property confirmed", 6)
    if prospect.email:
        add("Gave an email", 4)
    if prospect.address:
        add("Gave an address", 4)
    if _customer(prospect, phones):
        add("Already a customer", 8)
    age = now - prospect.created_at
    if age < timedelta(days=1):
        add("Asked within the last day", 10)
    elif age < timedelta(days=4):
        add("Asked in the last few days", 5)
    elif age > timedelta(days=30):
        add("Over a month old", -15)
    elif age > timedelta(days=14):
        add("Over two weeks old", -8)
    notes = prospect.notes or ""
    if "visit or estimate set" in notes:
        add("A visit or estimate is set", 12)
    misses = notes.count(": No answer")
    if misses >= 3:
        add(f"Rung {misses} times with no answer", -8)
    points = max(0, min(100, BASE + sum(p for _, p in reasons)))
    grade = "hot" if points >= HOT_AT else "warm" if points >= WARM_AT else "cold"
    return {"points": points, "grade": grade, "label": grade.title(), "reasons": reasons}
