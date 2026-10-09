"""
Find insurance jobs among the jobs imported from Housecall Pro.

Housecall Pro has no insurance fields, so the only clue is what people typed: the job description and the notes. This reads
the notes on every imported job that has no claim yet and looks for
  * strong words: claim, adjuster, insurance, insurer, deductible, RCV/ACV
  * insurance company names (State Farm, Allstate, ...). A few company names are also ordinary words (Progressive, Shelter,
    Allied ...); those only count when a strong word is there too.
Applying turns the job into an Insurance job and starts a claim on the claim tracker (carrier filled in when one was named,
claim number when it was written as "claim # 12345"). Finished (paid) jobs start as Closed so the tracker stays about open claims.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/sort_views.py.
"""
import re

from django.db import transaction

from .models import InsuranceClaim, Job, Note

STRONG = re.compile(r"\b(claims?|adjust(?:er|or)s?|insurance|insurer|insured|deductible|ins\.? co|supplements?\s+(?:to|for|from)|rcv|acv)\b", re.I)
CARRIERS = [
    "State Farm", "Allstate", "Farmers", "USAA", "Liberty Mutual", "Travelers", "Nationwide", "American Family", "Safeco", "Chubb",
    "Auto-Owners", "Auto Owners", "Country Financial", "Hartford", "Farm Bureau", "Foremost", "MetLife", "Amica", "Homesite", "Hanover",
    "Erie Insurance", "Progressive", "Shelter", "Allied", "Citizens", "Universal", "Mercury", "Kemper", "Cincinnati Insurance", "Westfield",
    "Frontline", "Heritage", "Branch", "Lemonade", "Root", "Geico", "Texas Farm Bureau", "Southern Farm Bureau", "Arkansas Farm Bureau",
]
# Names that are also everyday words: only believed next to a strong word.
AMBIGUOUS = {"progressive", "shelter", "allied", "citizens", "universal", "mercury", "branch", "root", "heritage", "frontline", "hartford", "kemper"}
CLAIM_NO = re.compile(r"\bclaim\s*(?:number|no\.?|num|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,24})", re.I)
CARRIER_RE = [(name, re.compile(r"\b" + re.escape(name) + r"\b", re.I)) for name in CARRIERS]
LIMIT = 500


def detect(text):
    """(is_insurance, carrier or '', claim number or '') for a bit of text."""
    text = text or ""
    strong = bool(STRONG.search(text))
    carrier = ""
    for name, rx in CARRIER_RE:
        if rx.search(text):
            if name.lower().split()[0] in AMBIGUOUS and not strong:
                continue
            carrier = name
            break
    m = CLAIM_NO.search(text)
    number = m.group(1).upper() if m else ""
    if number and not any(ch.isdigit() for ch in number):
        number = ""          # "claim number provided" and the like
    return (strong or bool(carrier)), carrier, number


def _snippet(text, width=160):
    m = STRONG.search(text)
    if not m:
        for _name, rx in CARRIER_RE:
            m = rx.search(text)
            if m:
                break
    start = max((m.start() if m else 0) - 50, 0)
    out = " ".join(text[start:start + width].split())
    return ("…" if start else "") + out + ("…" if len(text) > start + width else "")


def find():
    """{"rows": [...], "total": n, "shown": n}: imported jobs with no claim whose notes look like insurance."""
    notes = {}
    for jid, body in (Note.objects.filter(job__hcp_id__gt="", job__claim__isnull=True)
                      .order_by("created_at").values_list("job_id", "body")):
        notes.setdefault(jid, []).append(body)
    hits = []
    for jid, bodies in notes.items():
        text = "\n".join(bodies)
        ok, carrier, number = detect(text)
        if ok:
            hits.append((jid, text, carrier, number))
    jobs = Job.objects.select_related("primary_contact", "site", "stage").in_bulk([h[0] for h in hits])
    rows = []
    for jid, text, carrier, number in hits:
        job = jobs.get(jid)
        if job:
            rows.append({"job": job, "carrier": carrier, "number": number, "snippet": _snippet(text), "done": job.stage.key == "paid"})
    rows.sort(key=lambda r: (r["done"], r["job"].job_number or ""))
    return {"rows": rows[:LIMIT], "total": len(rows), "shown": min(len(rows), LIMIT)}


def apply(choices):
    """choices = [(job id, carrier text)]. Makes each an insurance job with a claim. Returns {"made": n, "skipped": n}."""
    found = {r["job"].pk: r for r in find()["rows"]}
    made = skipped = 0
    with transaction.atomic():
        for jid, carrier in choices:
            row = found.get(jid)
            if row is None:
                skipped += 1
                continue
            carrier = " ".join((carrier or "").split())[:200] or row["carrier"] or "Unknown insurance company"
            job = row["job"]
            Job.objects.filter(pk=job.pk).update(job_type=Job.JobType.INSURANCE)
            InsuranceClaim.objects.create(
                job=job, carrier=carrier, claim_number=row["number"],
                status=InsuranceClaim.Status.CLOSED if row["done"] else InsuranceClaim.Status.FILED)
            made += 1
    return {"made": made, "skipped": skipped}
