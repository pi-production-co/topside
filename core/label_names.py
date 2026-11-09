"""
Customers named after a job label (r288).

The Housecall Pro import names a customer by their Company when one is filled in. For many homeowners that Company held a
work category ("Home Solutions", "Repair", "Gutters"), so the customer shows under that label and the real person is only the
contact person. This finds them and, when you tick them, puts the person's name back as the customer's name.

A customer is listed when the name is a known label, or the same name sits on several customers (LABEL_MIN or more), or when
you search for a word in the name. The person's name comes from the contact person, or, when there is none, from the front of the
address ("John Rickert 5607 Lakeview Road" -> John Rickert). You can type over any suggestion. Customers already marked as
checked are left out. Nothing is changed until you tick it. The old label goes into the change history; nothing else is deleted.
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


def person_from_address(address):
    """The words before the first number in an address line: 'John Rickert 5607 Lakeview Road' -> 'John Rickert'. '' if the line starts with a number or has no words."""
    words = (address or "").split()
    out = []
    for w in words:
        if w[:1].isdigit():
            break
        out.append(w)
    name = " ".join(out).strip(" ,")
    if not out or len(out) > 6 or len(out) == len(words) or not any(ch.isalpha() for ch in name):
        return ""
    return name[:200]


def _suggest(c):
    """(suggested name, where it came from, property whose address starts with it or None)."""
    if (c.contact_person or "").strip():
        return " ".join(c.contact_person.split())[:200], "contact person", None
    for pr in c.properties.all():
        name = person_from_address(pr.address)
        if name and name.lower() not in known_labels():
            return name, "address", pr
    return "", "", None


def find(term=""):
    """-> list of groups [{label, rows:[{contact, suggest, source}], known}], biggest first."""
    term = " ".join((term or "").split())
    base = Contact.objects.filter(name_reviewed=False, back_to_prospect_at__isnull=True).prefetch_related("properties")
    known = known_labels()
    if term:
        qs = base.filter(name__icontains=term)
    else:
        shared = {r["n"] for r in Contact.objects.annotate(n=Lower("name")).values("n").annotate(c=Count("id")).filter(c__gte=LABEL_MIN)} - {"unnamed customer"}
        qs = base.annotate(n=Lower("name")).filter(n__in=shared | known)
    groups = defaultdict(list)
    for c in qs.order_by("name", "id")[:2000]:
        sug, source, _ = _suggest(c)
        groups[c.name.lower()].append({"contact": c, "suggest": sug, "source": source})
    out = [{"label": rows[0]["contact"].name, "rows": rows, "known": key in known} for key, rows in groups.items()]
    out.sort(key=lambda g: (-len(g["rows"]), g["label"].lower()))
    return out


def count(term=""):
    return sum(len(g["rows"]) for g in find(term))


def rename(items, clean_address=False, log=None):
    """items: [(contact id, new name)]. Sets each customer's name; clears the contact person when it was the source. With clean_address, a
    property address that starts with the new name loses it. Returns how many changed. `log(contact, text)` records the old name."""
    wanted = {}
    for pk, name in items:
        name = " ".join((name or "").split())[:200]
        if str(pk).isdigit() and name:
            wanted[int(pk)] = name
    done = 0
    with transaction.atomic():
        for c in Contact.objects.select_for_update(of=("self",)).filter(pk__in=wanted).prefetch_related("properties"):
            old, new = c.name, wanted[c.pk]
            if new == old:
                continue
            c.name, c.name_reviewed = new, True
            if " ".join((c.contact_person or "").split()).lower() == new.lower():
                c.contact_person = ""
            c.save(update_fields=["name", "contact_person", "name_reviewed", "updated_at"])
            cleaned = 0
            if clean_address:
                for pr in c.properties.all():
                    if pr.address.lower().startswith(new.lower() + " ") and pr.address[len(new):].strip(" ,")[:1].isdigit():
                        pr.address = pr.address[len(new):].strip(" ,")
                        pr.save(update_fields=["address", "updated_at"])
                        cleaned += 1
            if log:
                log(c, f"Name changed from \"{old}\" to {new} on the Fix label names page." + (f" Removed the name from {cleaned} address{'es' if cleaned != 1 else ''}." if cleaned else ""))
            done += 1
    return done


def mark_fine(contact_ids):
    return Contact.objects.filter(pk__in=[int(i) for i in contact_ids if str(i).isdigit()]).update(name_reviewed=True)
