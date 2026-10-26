"""Setup > Ninety scorecard: check the connection, link each Topside number to a scorecard row, see the week's numbers, send them (core/ninety_sync.py)."""
from datetime import date, timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import ninety, ninety_measures as nm, ninety_sync as sync

ROWS_KEY = "ninety_rows"


def may_use(user):
    return user.has_perm("core.change_brandsettings")


def _week(text):
    """The Monday of the chosen week; this page only offers the last few weeks, never the future."""
    today = timezone.localdate()
    try:
        d = date.fromisoformat((text or "").strip())
    except ValueError:
        d = nm.last_full_week(today)[0]
    start = nm.week_of(d)[0]
    if start > nm.week_of(today)[0]:
        start = nm.last_full_week(today)[0]
    if start < today - timedelta(days=7 * 12):
        start = nm.last_full_week(today)[0]
    return start


@never_cache
def ninety_page(request):
    if not may_use(request.user):
        raise PermissionDenied
    here = reverse("ninety")
    if request.method == "POST":
        action = request.POST.get("do")
        week = _week(request.POST.get("week"))
        back = f"{here}?week={week:%Y-%m-%d}"
        try:
            if action == "check":
                teams = ninety.check()
                names = ", ".join(t["name"] for t in teams if t["name"]) or "no teams listed"
                messages.success(request, f"Connected to Ninety. This token belongs to: {names}.")
            elif action == "load":
                rows = ninety.weekly_rows()
                request.session[ROWS_KEY] = rows
                messages.success(request, f"Found {len(rows)} weekly scorecard rows in Ninety. Pick which Topside number feeds each one below.")
            elif action == "links":
                shown = request.session.get(ROWS_KEY, [])
                ids = [r["id"] for r in shown] or list(sync.links())
                chosen = {kid: request.POST.get(f"row_{kid}", "") for kid in ids if f"row_{kid}" in request.POST}
                if any(v and v not in nm.MEASURES for v in chosen.values()):
                    raise ninety.NinetyError("One of those numbers is not on the list. Refresh the page and choose again.")
                n = sync.save_links(chosen, shown)
                messages.success(request, f"Saved. {n} Ninety row{'' if n == 1 else 's'} linked to a Topside number.")
            elif action == "match":
                shown = request.session.get(ROWS_KEY, [])
                if not shown:
                    raise ninety.NinetyError('Press "Load my Ninety rows" first.')
                have = sync.links()
                pick = {k: v for k, v in sync.auto_match(shown).items() if k not in have}
                sync.save_links(pick, shown)
                left = sum(1 for r in shown if r["id"] not in have and r["id"] not in pick)
                messages.success(request, f"Matched {len(pick)} row{'' if len(pick) == 1 else 's'} by title." + (f" {left} still need a choice below (or can stay unlinked)." if left else ""))
            elif action == "push":
                if not ninety.configured():
                    raise ninety.NinetyError("The Ninety token is not set up yet. Add NINETY_API_TOKEN on Render.")
                results = sync.push(week, user=request.user)
                if not results:
                    raise ninety.NinetyError("Nothing is linked to a Ninety row yet. Link at least one number first.")
                sent = sum(1 for r in results if r["status"] == "sent")
                failed = [r for r in results if r["status"] == "failed"]
                skipped = sum(1 for r in results if r["status"] == "skipped")
                text = f"Sent {sent} number{'' if sent == 1 else 's'} for the week of {week:%B} {week.day}."
                if skipped:
                    text += f" {skipped} left out (nothing to send)."
                if failed:
                    messages.error(request, text + f" {len(failed)} did not go: {failed[0]['message']}")
                else:
                    messages.success(request, text)
            elif action == "auto":
                row = sync.settings_row()
                row.auto_push = request.POST.get("auto_push") == "1"
                row.save(update_fields=["auto_push"])
                messages.success(request, "Every Monday the last full week will be sent to Ninety." if row.auto_push else "Automatic sending is off.")
            else:
                raise ninety.NinetyError("That button was not understood. Refresh the page.")
        except ninety.NinetyError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(back)

    week = _week(request.GET.get("week"))
    today = timezone.localdate()
    weeks = [nm.week_of(today - timedelta(days=7 * i)) for i in range(1, 9)]
    loaded = request.session.get(ROWS_KEY) or []
    have = sync.links()
    rows = loaded or [{"id": l.kpi_id, "title": l.kpi_title or l.kpi_id, "unit": "", "owner": "", "scorecards": []} for l in have.values()]
    for r in rows:
        r["chosen"] = have[r["id"]].measure_key if r["id"] in have else ""
    items = sync.preview(week)
    start, end = nm.week_of(week)
    no_type_sold, no_type_paid = nm.unclassified(start, end)
    measures = [(k, v[0]) for k, v in nm.MEASURES.items()]
    ctx = {
        **admin.site.each_context(request), "title": "Ninety scorecard", "configured": ninety.configured(), "week": week, "week_end": week + timedelta(days=6),
        "weeks": weeks, "rows": rows, "loaded": bool(loaded), "items": items, "measures": measures, "no_type_sold": no_type_sold, "no_type_paid": no_type_paid, "auto": sync.settings_row().auto_push,
        "sources": nm.lead_sources(), "history": sync.recent(), "floor": nm.MARGIN_FLOOR, "linked_count": len(have), "unlinked_numbers": [i["label"] for i in items if not i["linked"]],
    }
    return render(request, "core/ninety.html", ctx)
