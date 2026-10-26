"""
Send the week's numbers to Ninety (core/ninety.py talks to Ninety, core/ninety_measures.py works the numbers out).

  preview(week_start)           what each linked row would receive, nothing sent
  push(week_start, user=None)   send them; every number is logged (NinetyPush) whether it worked or not
  auto_push(now=None)           what the hourly job calls: on or after Monday, once per week, only when switched on

Only rows that have been linked to a Topside number are sent. A number with nothing honest to say (a closing rate in a week with no
estimates) is skipped, never sent as zero. Topside never reads other scores, never deletes anything in Ninety.
"""
from django.utils import timezone

from . import ninety, ninety_measures as nm
from .models import NinetyLink, NinetyPush, NinetySettings

START_HOUR = 6          # the automatic push waits until 6 in the morning, company time


def settings_row():
    row = NinetySettings.objects.first()
    return row or NinetySettings.objects.create()


def links():
    return {l.measure_key: l for l in NinetyLink.objects.all() if l.measure_key in nm.MEASURES}


def save_links(chosen, rows):
    """chosen = {measure_key: kpi_id or ''}; rows = the Ninety rows just loaded ([{'id','title'}]) to remember titles. Returns how many are linked."""
    titles = {r["id"]: r["title"] for r in rows}
    n = 0
    for key in nm.MEASURES:
        kid = (chosen.get(key) or "").strip()
        if not kid:
            NinetyLink.objects.filter(measure_key=key).delete()
            continue
        NinetyLink.objects.update_or_create(measure_key=key, defaults={"kpi_id": kid, "kpi_title": titles.get(kid, "")})
        n += 1
    return n


def preview(week_start):
    """[{'key','label','how','linked','row','value'}] for every measure, linked or not, for the week starting `week_start`."""
    start, end = nm.week_of(week_start)
    have = links()
    out = []
    for key, (label, unit, how, _fn) in nm.MEASURES.items():
        link = have.get(key)
        out.append({"key": key, "label": label, "unit": unit, "how": how, "linked": bool(link), "row": link.kpi_title if link else "", "value": nm.compute(key, start, end)})
    return out


def push(week_start, user=None, auto=False, keys=None):
    """Send every linked number for the week. Returns [{'key','label','value','status','message'}]; status is sent, skipped or failed."""
    start, end = nm.week_of(week_start)
    have = links()
    results, stop = [], None
    for key in nm.MEASURES:
        if keys is not None and key not in keys:
            continue
        link = have.get(key)
        if not link:
            continue
        res = {"key": key, "label": nm.label(key), "value": None, "status": "failed", "message": ""}
        results.append(res)
        if stop:
            res["message"] = "Not sent: " + stop
            continue
        value = nm.compute(key, start, end)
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
            NinetyPush.objects.create(week_start=start, measure_key=key, kpi_id=link.kpi_id, value=value, ok=False, error=str(exc)[:200], auto=auto, by=user if getattr(user, "pk", None) else None)
            continue
        res["status"], res["message"] = "sent", f"Sent to {link.kpi_title or 'Ninety'}."
        NinetyPush.objects.create(week_start=start, measure_key=key, kpi_id=link.kpi_id, value=value, ok=True, auto=auto, by=user if getattr(user, "pk", None) else None)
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
