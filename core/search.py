"""
Global search: one box that finds a customer or a job from anywhere.

It matches any part of a name, email, phone (any formatting), street address, city, zip, job number
or claim number (a number a job used to have too), and every word typed has to match something, so "smith oak" finds the Smith with a
job on Oak St. Customers are shown only to people allowed to see customers, jobs only to people
allowed to see jobs.

Pure data layer (no HTML) so it can be unit-tested. Matching is done in Python over a few light
queries, like the customer directory, which is plenty fast for one roofing company's records.
"""
import re

from .directory import digits, tokens_of
from .models import Contact, InsuranceClaim, Job, Note, Property

LIMIT = 6                 # results shown per group
MIN_CHARS = 2


def _hit(toks, text, phone_digits):
    for t in toks:
        if t in text:
            continue
        d = digits(t)
        if len(d) >= 3 and d in phone_digits:
            continue
        return False
    return True


def search(q, *, customers=True, jobs=True, limit=LIMIT):
    """{"customers": [...], "jobs": [...]}; each result is {id, title, sub, extra}."""
    q = (q or "").strip()[:100]
    out = {"customers": [], "jobs": []}
    toks = tokens_of(q)
    if len(q) < MIN_CHARS or not toks or not (customers or jobs):
        return out

    contacts = {c["id"]: c for c in Contact.objects.values("id", "name", "phone", "email", "hcp_id")}
    props = {}
    for p in Property.objects.values("contact_id", "address", "city", "zip_code"):
        props.setdefault(p["contact_id"], []).append(p)
    claims = {}
    for c in InsuranceClaim.objects.values("job_id", "claim_number"):
        claims.setdefault(c["job_id"], []).append(c["claim_number"] or "")
    old_numbers = {}                  # numbers a job used to have (Job page > Change job number leaves a note)
    for job_id, body in Note.objects.filter(body__startswith="Job number changed from ").values_list("job_id", "body"):
        m = re.match(r"Job number changed from (\S+) to ", body)
        if m:
            old_numbers.setdefault(job_id, []).append(m.group(1))
    job_rows = list(Job.objects.values("id", "job_number", "hcp_id", "primary_contact_id", "job_type", "stage__label", "site__address", "site__city", "site__zip_code"))
    jobs_of = {}
    for j in job_rows:
        jobs_of.setdefault(j["primary_contact_id"], []).append(j)
    type_labels = dict(Job.JobType.choices)
    first = toks[0]

    if customers:
        found = []
        for cid, c in contacts.items():
            cj = jobs_of.get(cid, [])
            parts = [c["name"], c["email"], c["phone"], c["hcp_id"]]
            for p in props.get(cid, []):
                parts += [p["address"], p["city"], p["zip_code"]]
            for j in cj:
                parts += [j["job_number"] or "", f"j{j['id']:05d}", j["hcp_id"]] + old_numbers.get(j["id"], []) + claims.get(j["id"], [])
            if not _hit(toks, " ".join(parts).lower(), digits(c["phone"])):
                continue
            rank = 0 if c["name"].lower().startswith(first) else 1 if first in c["name"].lower() else 2
            where = next((", ".join(x for x in [p["address"], p["city"]] if x) for p in props.get(cid, [])), "")
            found.append((rank, c["name"].lower(), {
                "id": cid, "title": c["name"], "sub": " · ".join(x for x in [c["phone"], where] if x),
                "extra": f"{len(cj)} job{'s' if len(cj) != 1 else ''}",
            }))
        out["customers"] = [f[2] for f in sorted(found, key=lambda f: f[:2])[:limit]]

    if jobs:
        found = []
        for j in job_rows:
            c = contacts.get(j["primary_contact_id"], {"name": "", "phone": "", "email": ""})
            number = j["job_number"] or ""
            addr = ", ".join(x for x in [j["site__address"], j["site__city"]] if x)
            text = " ".join([number, f"j{j['id']:05d}", j["hcp_id"], c["name"], c["phone"], c["email"], j["site__address"], j["site__city"], j["site__zip_code"]] + old_numbers.get(j["id"], []) + claims.get(j["id"], [])).lower()
            if not _hit(toks, text, digits(c["phone"])):
                continue
            rank = 0 if number.lower() == q.lower() else 1 if number.lower().startswith(first) else 2
            found.append((rank, -j["id"], {
                "id": j["id"], "title": f"{number or '#' + str(j['id'])} · {c['name']}",
                "sub": " · ".join(x for x in [addr, type_labels.get(j["job_type"], j["job_type"])] if x), "extra": j["stage__label"],
            }))
        out["jobs"] = [f[2] for f in sorted(found, key=lambda f: f[:2])[:limit]]
    return out


def command_results(request, term):
    """
    Feeds the search box in the sidebar (Ctrl+K anywhere). Customers and jobs come first, each group
    only for people allowed to see it. Returns Unfold SearchResult items.
    """
    from django.urls import reverse
    from unfold.dataclasses import SearchResult

    user = request.user
    may = lambda model: user.has_perm(f"core.view_{model}") or user.has_perm(f"core.change_{model}")  # noqa: E731
    found = search(term, customers=may("contact"), jobs=may("job"))
    out = []
    for r in found["customers"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Customer", r["sub"], r["extra"]] if x),
                                link=reverse("customer_page", args=[r["id"]]), icon="person"))
    for r in found["jobs"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Job", r["sub"], r["extra"]] if x),
                                link=reverse("admin:core_job_change", args=[r["id"]]), icon="roofing"))
    return out
