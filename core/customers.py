"""
Data for the customer page: one contact with their properties, jobs, money,
visits, notes and messages. Kept free of HTML so it can be unit-tested.
"""
from urllib.parse import quote, urlencode

from django.conf import settings
from django.utils import timezone

from .models import Communication, Invoice, Job, MeasurementReport, Note, Payment, ScheduleEntry

CLOSED_STAGE_KEYS = {"paid", "warranty", "lost", "closed_out"}


def money(cents):
    """Exact dollars and cents: 1234500 -> '12,345.00'; negatives keep their sign."""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


def full_address(prop):
    tail = f"{prop.state} {prop.zip_code}".strip()
    return ", ".join(x for x in [prop.address, prop.city, tail] if x)


def aerial_for(prop):
    """
    Where to look at a property from above.

    With GOOGLE_MAPS_API_KEY set, returns an embeddable satellite view. Without
    one, returns a link that opens Google Maps in satellite view in a new tab
    (needs no key and costs nothing).
    """
    address = full_address(prop)
    has_coords = prop.latitude is not None and prop.longitude is not None
    where = f"{prop.latitude},{prop.longitude}" if has_coords else address
    key = getattr(settings, "GOOGLE_MAPS_API_KEY", "")
    embed = ""
    if key and where:
        embed = "https://www.google.com/maps/embed/v1/place?" + urlencode(
            {"key": key, "q": where, "maptype": "satellite", "zoom": 20}, quote_via=quote
        )
    if has_coords:
        link = "https://www.google.com/maps/@?" + urlencode(
            {"api": 1, "map_action": "map", "center": where, "zoom": 20, "basemap": "satellite"}
        )
    else:
        link = "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": address}, quote_via=quote)
    return {"embed_url": embed, "link": link, "exact": has_coords}


def build_customer(contact):
    today = timezone.localdate()
    props = list(contact.properties.all().order_by("pk"))
    jobs = list(
        Job.objects.filter(primary_contact=contact)
        .select_related("site", "stage", "sales_rep", "project_manager")
        .order_by("-created_at")
    )
    job_ids = [j.pk for j in jobs]

    # money (computed live from invoices and payments; nothing is stored)
    invoices = list(Invoice.objects.filter(job__in=job_ids).exclude(status=Invoice.Status.VOID).select_related("job").prefetch_related("lines", "payments")
                    .order_by("-created_at"))
    invoiced = sum(i.total_cents for i in invoices)
    collected = sum(p.amount_cents for p in Payment.objects.filter(invoice__job__in=job_ids))
    sold = sum(j.contract_total_cents for j in jobs if j.sold_at and j.stage.key != "lost")

    by_site = {}
    for j in jobs:
        by_site.setdefault(j.site_id, []).append(j)
    reports = {}
    for r in MeasurementReport.objects.filter(job__in=job_ids).select_related("job").order_by("-created_at"):
        reports.setdefault(r.job.site_id, r)

    from . import streetview
    budget = streetview.Budget()                     # r400: a few new street view lookups per page at most
    properties = []
    for p in props:
        properties.append({
            "prop": p,
            "address": full_address(p),
            "aerial": aerial_for(p),
            "street": streetview.view_for(p, budget),
            "jobs": by_site.get(p.pk, []),
            "report": reports.get(p.pk),
        })

    visits = list(
        ScheduleEntry.objects.filter(job__in=job_ids)
        .exclude(status__in=[ScheduleEntry.Status.CANCELLED])
        .select_related("job")
        .order_by("starts_at")
    )
    now = timezone.now()
    upcoming = [v for v in visits if v.ends_at >= now and v.status not in ("done", "rained_out")][:6]
    past = [v for v in reversed(visits) if v.ends_at < now or v.status == "done"][:5]

    notes = list(Note.objects.filter(job__in=job_ids).select_related("job", "author")[:8])
    messages = list(
        Communication.objects.filter(contact=contact).select_related("job")[:10]
    )
    open_jobs = [j for j in jobs if j.stage.key not in CLOSED_STAGE_KEYS]
    invoice_rows = []
    for i in invoices:
        total, paid = i.total_cents, sum(p.amount_cents for p in i.payments.all())
        invoice_rows.append({"inv": i, "job": i.job, "total": total, "paid": paid, "balance": total - paid})
    return {
        "invoice_rows": invoice_rows,
        "contact": contact,
        "properties": properties,
        "jobs": jobs,
        "open_jobs": len(open_jobs),
        "tiles": {
            "jobs": len(jobs),
            "open": len(open_jobs),
            "sold": sold,
            "invoiced": invoiced,
            "collected": collected,
            "balance": invoiced - collected,
        },
        "upcoming": upcoming,
        "past": past,
        "notes": notes,
        "comms": messages,
        "today": today,
        "has_aerial_embed": any(p["aerial"]["embed_url"] for p in properties),
    }
