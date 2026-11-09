"""
Customers named after a job label (r288).

The Housecall Pro import names a customer by their Company when one is filled in. For many homeowners that Company held a
work category ("Home Solutions", "Repair", "Gutters"), so the customer shows under that label and the real person is only the
contact person. This finds them and, when you tick them, puts the person's name back as the customer's name.

A customer is listed when ALL of these are true:
  - the name is a known label, or the same name sits on several customers (LABEL_MIN or more),
  - each one has a contact person (that is who they really are),
  - it is not already marked as checked.
Nothing is changed until you tick it. The old label goes into the change history; nothing else is deleted.
"""
from collections import defaultdict

from django.db import transaction
from django.db.models import Count
from django.db.models.functions import Lower

from .models import Contact, Job

LABEL_MIN = 3
# Work categories we know are labels, not customers. Job types are added automatically.
KNOWN_LABELS = {"home solutions", "repair", "repairs", "gutters", "gutter", "roof repair", "re-roof", "reroof", "retail", "insurance", "commercial", "pmp"}


def known_labels():
    return KNOWN_LABELS | {str(label).lower() for _, label in Job.JobType.choices}


def is_label(company):
    """Used by the Housecall Pro import: a Company that is only a work category is not a business name."""
    return " ".join((company or "").lower().split()) in known_labels()


def find():
    """-> list of groups [{label, rows:[Contact], known}], biggest first. Only customers with a contact person."""
    base = Contact.objects.exclude(contact_person="").filter(name_reviewed=False, back_to_prospect_at__isnull=True)
    shared = {r["n"] for r in Contact.objects.annotate(n=Lower("name")).values("n").annotate(c=Count("id")).filter(c__gte=LABEL_MIN)}
    known = known_labels()
    groups = defaultdict(list)
    for c in base.annotate(n=Lower("name")).filter(n__in=shared | known).order_by("name", "contact_person", "id"):
        groups[c.n].append(c)
    out = [{"label": rows[0].name, "rows": rows, "known": key in known} for key, rows in groups.items()]
    out.sort(key=lambda g: (-len(g["rows"]), g["label"].lower()))
    return out


def count():
    return sum(len(g["rows"]) for g in find())


def rename(contact_ids, user=None, log=None):
    """Set each ticked customer's name to their contact person and clear the contact person. Returns how many changed.
    `log(contact, text)` is called per customer to record the old name in the change history."""
    done = 0
    with transaction.atomic():
        for c in Contact.objects.select_for_update(of=("self",)).filter(pk__in=[int(i) for i in contact_ids if str(i).isdigit()]).exclude(contact_person=""):
            old, person = c.name, " ".join(c.contact_person.split())[:200]
            if not person:
                continue
            c.name, c.contact_person, c.name_reviewed = person, "", True
            c.save(update_fields=["name", "contact_person", "name_reviewed", "updated_at"])
            if log:
                log(c, f"Name changed from the job label \"{old}\" to {person} on the Fix label names page.")
            done += 1
    return done


def mark_fine(contact_ids):
    return Contact.objects.filter(pk__in=[int(i) for i in contact_ids if str(i).isdigit()]).update(name_reviewed=True)
