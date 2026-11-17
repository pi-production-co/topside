"""
Fix business names on customers that were imported before the importer put a business under its company name (r329).

New imports already do this (hcp_import.name_and_person): a business shows under its company name, with the person kept as the contact. Customers imported earlier
may show the contact's name instead (Dee Smith instead of Willow Creek Apartments). This applies the SAME rule to those customers, using the customer export from
Housecall Pro (the file used for the import, or a fresh export), matched by the Housecall Pro customer ID Topside already holds.

Safe by design:
  * Nothing changes until the person has looked at the list and pressed the button.
  * Only a customer whose name is still exactly what the import would have made is changed; one renamed by hand is left alone.
  * A new name that another customer already has is not used (that is a duplicate for the merge tool, not for this).
  * The person's old name moves to "Contact person" (unless one is already there), so no name is lost. Every change goes in the change history.
"""
from collections import Counter

from django.db import transaction
from django.utils import timezone

from . import hcp_import as hcp
from .models import ChangeLog, Contact, HcpImport

SHOW = 300


def _same(a, b):
    return " ".join((a or "").lower().split()) == " ".join((b or "").lower().split())


def plan(customers):
    """-> (rows to change, counts). rows: [{pk, old, new, person}]."""
    by_id = {c["id"]: c for c in customers if c.get("id")}
    counts = Counter(in_file=len(by_id), matched=0, already=0, edited=0, name_taken=0, person=0)      # every count present, so the page can say 0
    taken = {" ".join(n.lower().split()) for n in Contact.objects.values_list("name", flat=True)}
    rows, taken_examples = [], []
    ids = list(by_id)
    for i in range(0, len(ids), 5000):
        for pk, hid, name, person in Contact.objects.filter(hcp_id__in=ids[i:i + 5000]).order_by("pk").values_list("pk", "hcp_id", "name", "contact_person"):
            c = by_id[hid]
            counts["matched"] += 1
            new_name, new_person = hcp.name_and_person(c["first"], c["last"], c["display"], c["company"], c["business"])
            old_name, _ = hcp.name_and_person(c["first"], c["last"], c["display"], "", False)      # what the import made before the business rule
            if _same(new_name, old_name):
                counts["person"] += 1                                          # not a business: its name is right as it is
            elif _same(name, new_name):
                counts["already"] += 1
            elif not _same(name, old_name):
                counts["edited"] += 1                                          # renamed by hand since the import: left alone
            elif " ".join(new_name.lower().split()) in taken:
                counts["name_taken"] += 1
                if len(taken_examples) < 10:
                    taken_examples.append(new_name)
            else:
                rows.append({"pk": pk, "old": name, "new": new_name, "person": "" if person else (new_person or name)})
                taken.add(" ".join(new_name.lower().split()))                  # two customers must not both become the same business
    counts["to_fix"] = len(rows)
    return rows, {**dict(counts), "taken_examples": taken_examples}


def build(user, stream):
    """Read the customer export and save a preview. Raises hcp.ImportFileError for a wrong file."""
    customers = hcp.parse_customers(stream)
    rows, counts = plan(customers)
    return HcpImport.objects.create(created_by=user, status=HcpImport.Status.PREVIEW, payload={"rows": rows}, summary={"kind": "names", **counts}, total_steps=len(rows),
                                    message=f"{len(rows)} names to fix")


def apply(user, imp, expect):
    """Make the changes from a saved preview. `expect` is the count the person saw. Returns how many customers were changed."""
    if imp.summary.get("kind") != "names" or imp.status != HcpImport.Status.PREVIEW:
        raise ValueError("That list has already been used or thrown away.")
    rows = imp.payload.get("rows", [])
    if len(rows) != int(expect or 0):
        raise ValueError("The list changed. Look at it again, then choose.")
    who = (user.get_full_name() or user.get_username())[:150]
    done, logs = 0, []
    with transaction.atomic():
        for r in rows:
            ct = Contact.objects.filter(pk=r["pk"], name=r["old"]).first()        # only if it is still what the preview saw
            if ct is None:
                continue
            ct.name = r["new"][:200]
            changes = [{"field": "Name", "old": r["old"], "new": ct.name}]
            if r["person"] and not ct.contact_person:
                ct.contact_person = r["person"][:200]
                changes.append({"field": "Contact person", "old": "", "new": ct.contact_person})
            ct.save(update_fields=["name", "contact_person", "updated_at"])
            logs.append(ChangeLog(user=user, who=who, action=ChangeLog.Action.CHANGED, model="contact", label="Customer", object_id=ct.pk, object_repr=ct.name[:200], changes=changes))
            done += 1
        ChangeLog.objects.bulk_create(logs, batch_size=500)
        HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.DONE, payload={}, result={"changed": done}, done_steps=done, message=f"{done} names fixed.", updated_at=timezone.now())
    return done
