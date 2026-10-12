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
from .models import Contact, Estimate, InsuranceClaim, Invoice, Job, Note, Property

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


def _snippet(body, toks, width=140):
    """A short piece of a note around the first word that matched."""
    body = " ".join((body or "").split())
    low = body.lower()
    at = min([i for i in (low.find(t) for t in toks) if i >= 0] or [0])
    start = max(0, at - 40)
    return ("…" if start else "") + body[start:start + width] + ("…" if start + width < len(body) else "")


def search(q, *, customers=True, jobs=True, estimates=False, invoices=False, notes=False, limit=LIMIT):
    """{"customers","jobs","estimates","invoices","notes"}; each result is {id, title, sub, extra}.
    Estimates, invoices and notes are off unless asked for (they are shown only to people allowed to see them)."""
    q = (q or "").strip()[:100]
    out = {"customers": [], "jobs": [], "estimates": [], "invoices": [], "notes": []}
    toks = tokens_of(q)
    if len(q) < MIN_CHARS or not toks or not (customers or jobs or estimates or invoices or notes):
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

    def job_text(j):
        c = contacts.get(j["primary_contact_id"], {"name": "", "phone": "", "email": ""})
        return c, " ".join([j["job_number"] or "", f"j{j['id']:05d}", c["name"], c["phone"], c["email"], j["site__address"], j["site__city"], j["site__zip_code"]]).lower()

    jobs_by_id = {j["id"]: j for j in job_rows}

    if estimates:
        found = []
        for e in Estimate.objects.values("id", "job_id", "version", "tier", "status"):
            j = jobs_by_id.get(e["job_id"])
            if not j:
                continue
            c, text = job_text(j)
            num = f"{j['job_number'] or 'J'}-{e['version']}"
            if not _hit(toks, num.lower() + " " + text, digits(c["phone"])):
                continue
            found.append((0 if num.lower() == q.lower() else 1, -e["id"], {
                "id": e["id"], "job_id": j["id"], "title": f"Estimate {num} · {c['name']}",
                "sub": ", ".join(x for x in [j["site__address"], j["site__city"]] if x), "extra": e["status"].title() if e["tier"] == "single" else f"{e['tier'].title()} · {e['status'].title()}",
            }))
        out["estimates"] = [f[2] for f in sorted(found, key=lambda f: f[:2])[:limit]]

    if invoices:
        found = []
        for i in Invoice.objects.values("id", "job_id", "status", "source_ref"):
            j = jobs_by_id.get(i["job_id"])
            if not j:
                continue
            c, text = job_text(j)
            num = f"INV-{i['id']:04d}"
            if not _hit(toks, f"{num} {i['source_ref']} ".lower() + text, digits(c["phone"])):
                continue
            found.append((0 if q.lower() in (num.lower(), (i["source_ref"] or "").lower()) else 1, -i["id"], {
                "id": i["id"], "job_id": j["id"], "title": f"Invoice {num} · {c['name']}",
                "sub": ", ".join(x for x in [j["site__address"], j["site__city"]] if x), "extra": i["status"].title(),
            }))
        out["invoices"] = [f[2] for f in sorted(found, key=lambda f: f[:2])[:limit]]

    if notes:
        found = []
        for n in Note.objects.exclude(body__startswith="Job number changed from ").values("id", "job_id", "body", "pinned"):
            j = jobs_by_id.get(n["job_id"])
            if not j:
                continue
            body = (n["body"] or "").lower()
            if not all(t in body for t in toks):
                continue
            c, _ = job_text(j)
            found.append((0 if n["pinned"] else 1, -n["id"], {
                "id": n["id"], "job_id": j["id"], "title": _snippet(n["body"], toks),
                "sub": f"{j['job_number'] or '#' + str(j['id'])} · {c['name']}", "extra": "Pinned" if n["pinned"] else "",
            }))
        out["notes"] = [f[2] for f in sorted(found, key=lambda f: f[:2])[:limit]]
    return out


def allowed(user):
    """Which groups this person may search."""
    may = lambda model: user.has_perm(f"core.view_{model}") or user.has_perm(f"core.change_{model}")  # noqa: E731
    return {"customers": may("contact"), "jobs": may("job"), "estimates": may("estimate"), "invoices": may("invoice"), "notes": may("note")}


def command_results(request, term):
    """
    Feeds the search box in the sidebar (Ctrl+K anywhere). Customers and jobs come first, then
    estimates, invoices and notes, each group only for people allowed to see it, then a link to the
    full results page. Returns Unfold SearchResult items.
    """
    from django.urls import reverse
    from unfold.dataclasses import SearchResult

    found = search(term, limit=4, **allowed(request.user))
    out = []
    for r in found["customers"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Customer", r["sub"], r["extra"]] if x),
                                link=reverse("customer_page", args=[r["id"]]), icon="person"))
    for r in found["jobs"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Job", r["sub"], r["extra"]] if x),
                                link=reverse("admin:core_job_change", args=[r["id"]]), icon="roofing"))
    for r in found["estimates"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Estimate", r["sub"], r["extra"]] if x),
                                link=reverse("admin:core_estimate_change", args=[r["id"]]), icon="request_quote"))
    for r in found["invoices"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Invoice", r["sub"], r["extra"]] if x),
                                link=reverse("admin:core_invoice_change", args=[r["id"]]), icon="receipt_long"))
    for r in found["notes"]:
        out.append(SearchResult(title=r["title"], description=" · ".join(x for x in ["Note", r["sub"], r["extra"]] if x),
                                link=reverse("job_overview", args=[r["job_id"]]), icon="sticky_note_2"))
    if out:
        out.append(SearchResult(title=f"See all results for “{term.strip()[:60]}”", description="Full list, every group",
                                link=reverse("search_page") + "?" + __import__("urllib.parse", fromlist=["urlencode"]).urlencode({"q": term.strip()[:100]}), icon="search"))
    return out
