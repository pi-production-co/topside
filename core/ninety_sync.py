"""
Send the week's numbers to Ninety (core/ninety.py talks to Ninety, core/ninety_measures.py works the numbers out).

  preview(week_start)           what each linked row would receive, nothing sent
  push(week_start, user=None)   send them; every number is logged (NinetyPush) whether it worked or not
  auto_push(now=None)           what the hourly job calls: on or after Monday, once per week, only when switched on

Only rows that have been linked to a Topside number are sent (one number may feed several rows). A number with nothing honest to say (cash with no bank account in the books) is skipped, never sent as zero. Topside never reads other scores, never deletes anything in Ninety.
"""
from django.utils import timezone

from . import ninety, ninety_measures as nm
from .models import NinetyLink, NinetyPush, NinetySettings

START_HOUR = 6          # the automatic push waits until 6 in the morning, company time


def settings_row():
    row = NinetySettings.objects.first()
    return row or NinetySettings.objects.create()


def links():
    """{kpi_id: NinetyLink} for every linked Ninety row whose Topside number still exists."""
    return {l.kpi_id: l for l in NinetyLink.objects.order_by("measure_key", "kpi_title") if l.measure_key in nm.MEASURES}


def save_links(chosen, rows):
    """chosen = {kpi_id: measure_key or ''} for the rows shown; rows = Ninety rows just loaded ([{'id','title'}]) to remember titles.
    Rows not mentioned keep their link. Returns how many rows are linked now."""
    titles = {r["id"]: r["title"] for r in rows}
    for kid, key in chosen.items():
        if not key or key not in nm.MEASURES:
            NinetyLink.objects.filter(kpi_id=kid).delete()
            continue
        old = NinetyLink.objects.filter(kpi_id=kid).first()
        NinetyLink.objects.update_or_create(kpi_id=kid, defaults={"measure_key": key, "kpi_title": titles.get(kid) or (old.kpi_title if old else "")})
    return NinetyLink.objects.count()


def auto_match(rows):
    """{kpi_id: measure_key} for Ninety rows whose title is the same as a Topside number's (capitals and punctuation ignored)."""
    return {r["id"]: k for r in rows for k in [nm.match_title(r["title"])] if k}


def preview(week_start):
    """[{'key','label','unit','how','asof','value','rows'}] for every Topside number; `rows` = titles of the Ninety rows it goes to."""
    start, end = nm.week_of(week_start)
    to = {}
    for l in links().values():
        to.setdefault(l.measure_key, []).append(l.kpi_title or l.kpi_id)
    out = []
    for key, (label, unit, how, _fn, asof) in nm.MEASURES.items():
        out.append({"key": key, "label": label, "unit": unit, "how": how, "asof": asof, "rows": to.get(key, []), "linked": key in to, "value": nm.compute(key, start, end)})
    return out


def push(week_start, user=None, auto=False, keys=None):
    """Send every linked row. Returns [{'key','label','value','status','message'}] (one per Ninety row); status is sent, skipped or failed."""
    start, end = nm.week_of(week_start)
    results, stop, cache = [], None, {}
    who = user if getattr(user, "pk", None) else None
    for link in links().values():
        key = link.measure_key
        if keys is not None and key not in keys:
            continue
        res = {"key": key, "label": nm.label(key), "row": link.kpi_title, "value": None, "status": "failed", "message": ""}
        results.append(res)
        if stop:
            res["message"] = "Not sent: " + stop
            continue
        if key not in cache:
            cache[key] = nm.compute(key, start, end)
        value = cache[key]
        res["value"] = value
        if value is None:
            res["status"], res["message"] = "skipped", "Nothing to send this week."
            continue
        try:
            ninety.put_score(link.kpi_id, start, float(value))
        except ninety.NinetyError as exc:
            res["message"], res["auth"] = str(exc), exc.auth
            if exc.auth:
                stop = str(exc)
            NinetyPush.objects.create(week_start=start, measure_key=key, kpi_id=link.kpi_id, value=value, ok=False, error=str(exc)[:200], auto=auto, by=who)
            continue
        res["status"], res["message"] = "sent", f"Sent to {link.kpi_title or 'Ninety'}."
        NinetyPush.objects.create(week_start=start, measure_key=key, kpi_id=link.kpi_id, value=value, ok=True, auto=auto, by=who)
    return results


def auto_push(now=None):
    """Called every hour. Sends last week's numbers once, on or after Monday morning, when the switch is on. Returns the results, or None when it did nothing."""
    now = timezone.localtime(now or timezone.now())
    row = settings_row()
    if not row.auto_push or not ninety.configured() or not links():
        return None
    start, _ = nm.last_full_week(now.date())
    if row.last_auto_week and row.last_auto_week >= start:
        return None
    if now.weekday() == 0 and now.hour < START_HOUR:
        return None
    results = push(start, auto=True)
    if not any(r.get("auth") for r in results):
        row.last_auto_week = start                    # tried: do not hammer Ninety every hour; "Send now" repeats it by hand
        row.save(update_fields=["last_auto_week"])
    return results


def recent(limit=30):
    return list(NinetyPush.objects.select_related("by")[:limit])
