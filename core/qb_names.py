"""
How Topside names customers and jobs the way the accountant does in QuickBooks (used by the QuickBooks Desktop matching, core/qbd_match.py).

  * A customer is "Hayes, Pat and Sam" (last name first), unless the name already has a comma, a business word or digits, which are left as typed.
  * A job is its own name ("Re-roof 2026.10.02"), or, when it has none, "<label> <sold date>" with the label from the QuickBooks link settings (QbdLink.job_label, "Roofing" by default).
Moved here from the QuickBooks Online code when that was retired (r344).
"""
import re

from django.utils import timezone

_BUSINESS = {"llc", "inc", "co", "corp", "company", "ltd", "church", "school", "properties", "group", "partners", "homes", "construction",
             "ministries", "apartments", "association", "associates", "holdings", "enterprises", "trust", "lp", "pllc", "services", "realty", "bank"}


def customer_name(contact):
    """'Pat and Sam Hayes' -> 'Hayes, Pat and Sam'. Names with a comma, a business word or digits are left as typed."""
    name = " ".join((contact.name or "").split())
    if not name or "," in name:
        return name or "Customer"
    words = name.split(" ")
    if len(words) < 2 or any(w.strip(".").lower() in _BUSINESS for w in words) or re.search(r"\d", name):
        return name
    return f"{words[-1]}, {' '.join(words[:-1])}"[:100]


def name_options(contact):
    """The names a customer might have in QuickBooks: the accountant's style first, then as typed."""
    typed = " ".join((contact.name or "").split()) or "Customer"
    return list(dict.fromkeys([customer_name(contact), typed]))


def job_name(job, label):
    if (job.name or "").strip():
        return " ".join(job.name.split())[:100]            # the job's own name ("Re-roof 2026.10.02"), the same one people see in Topside
    day = job.sold_at or timezone.localdate(job.created_at)
    return f"{(label or 'Roofing').strip()} {day:%Y.%m.%d}"[:100]
