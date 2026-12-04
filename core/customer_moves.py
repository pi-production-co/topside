"""
Two clean-up jobs on customer records (r184).

1. Business names. A customer's Name is what shows everywhere. For an apartment complex or other business it should be the business, with the
   person you deal with in Contact person (used for "Hi Sam" greetings). `review_candidates` lists the customers that probably need a look.
2. Back to prospect. A customer who did not go ahead with the job can be moved back to the prospect list for follow-up. The customer record and
   its lost job stay for history (jobs need their customer), but the customer is hidden from the main Customers list until they say yes.
Pure data layer (no HTML); views are in core/customer_move_views.py.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Contact, Job, Payment, Prospect

FOLLOW_UP_DAYS = 14


class MoveError(Exception):
    """A reason nothing was changed. The message is shown as-is."""


# ---- business names --------------------------------------------------------------------------------
def review_candidates(limit=200):
    """Customers whose name probably needs a business name: a single word, a commercial job, or a property with buildings.
    Skips ones already given a contact person or marked fine."""
    qs = (Contact.objects.filter(contact_person="", name_reviewed=False)
          .filter(Q(jobs__job_type=Job.JobType.COMMERCIAL) | Q(jobs__customer_type=Job.CustomerType.COMMERCIAL) | ~Q(name__contains=" ") | Q(properties__buildings__isnull=False))
          .distinct().order_by("name", "id"))
    return list(qs[:limit])


def review_count():
    return Contact.objects.filter(contact_person="", name_reviewed=False).filter(
        Q(jobs__job_type=Job.JobType.COMMERCIAL) | Q(jobs__customer_type=Job.CustomerType.COMMERCIAL) | ~Q(name__contains=" ") | Q(properties__buildings__isnull=False)).distinct().count()


def save_names(contact, name, person):
    name = " ".join((name or "").split())[:200]
    person = " ".join((person or "").split())[:200]
    if not name:
        raise MoveError("The name can't be empty.")
    contact.name, contact.contact_person, contact.name_reviewed = name, person, True
    contact.save(update_fields=["name", "contact_person", "name_reviewed", "updated_at"])


def mark_fine(contact):
    contact.name_reviewed = True
    contact.save(update_fields=["name_reviewed", "updated_at"])


# ---- back to prospect ------------------------------------------------------------------------------
def blocker(contact):
    """Why this customer can't be moved back, or '' when they can."""
    if contact.back_to_prospect_at:
        return "This customer was already moved back to the prospect list."
    jobs = list(contact.jobs.select_related("stage"))
    live = [j for j in jobs if j.stage.key != "lost"]
    if live:
        return f"{live[0].job_number or 'A job'} is not marked Lost, so this customer still has work with us. Mark the job Lost first if they are not going ahead."
    if Payment.objects.filter(invoice__job__primary_contact=contact).exists():
        return "This customer has payments on record, so they are a real customer. Their record stays as it is."
    return ""


def back_to_prospect(contact, user=None, days=FOLLOW_UP_DAYS, now=None):
    """Make (or reopen) a prospect for this customer. Returns the prospect. Raises MoveError."""
    why = blocker(contact)
    if why:
        raise MoveError(why)
    now = now or timezone.now()
    today = timezone.localdate(now)
    jobs = list(contact.jobs.select_related("site").order_by("-id"))
    prop = (jobs[0].site if jobs else None) or contact.properties.order_by("-id").first()
    note = f"Moved back from customers on {today:%b} {today.day}, {today.year}" + (f" by {user.get_username()}" if user else "") + "."
    if jobs:
        note += " Lost job" + ("s" if len(jobs) > 1 else "") + ": " + ", ".join(j.job_number or f"#{j.pk}" for j in jobs[:5]) + "."
    with transaction.atomic():
        p = Prospect.objects.filter(converted_contact=contact).order_by("-id").first()
        if p is None:
            interest = jobs[0].job_type if jobs and jobs[0].job_type in dict(Prospect._meta.get_field("interest").choices) else ""
            p = Prospect(name=contact.name, phone=contact.phone, email=contact.email, source=contact.source, interest=interest,
                         address=prop.address if prop else "", city=prop.city if prop else "", state=prop.state if prop else "",
                         zip_code=prop.zip_code if prop else "")
        p.status = Prospect.Status.CONTACTED
        p.follow_up_on = today + timedelta(days=days)
        p.contact_verified = True
        p.address_verified = p.address_verified or bool(prop)
        p.converted_contact, p.converted_at = contact, None
        p.notes = (p.notes + "\n\n" if p.notes else "") + note
        p.save()
        contact.back_to_prospect_at = now
        contact.save(update_fields=["back_to_prospect_at", "updated_at"])
    return p


def make_customer_again(contact):
    """Clear the 'moved back' mark (they said yes after all) and close their prospect as converted."""
    if not contact.back_to_prospect_at:
        return 0
    contact.back_to_prospect_at = None
    contact.save(update_fields=["back_to_prospect_at", "updated_at"])
    now = timezone.now()
    return Prospect.objects.filter(converted_contact=contact).exclude(status=Prospect.Status.CONVERTED).update(
        status=Prospect.Status.CONVERTED, converted_at=now)


def prospect_for(contact):
    return Prospect.objects.filter(converted_contact=contact).order_by("-id").first() if contact.back_to_prospect_at else None
