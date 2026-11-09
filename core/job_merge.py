"""
Merge Housecall Pro "segments" into one job with a day for each segment.

Housecall Pro can only start a time clock on a job, so every extra day of work on a job was added as a "segment" with a new
number: 1800-1 is the job, 1800-2 and 1800-3 are its extra days. In Topside a job has visits (days), so those segments belong
on one job. For each family of numbers with the same base, the same customer and the same address this
  * keeps the lowest-numbered job (usually -1) as the one job, and gives it the whole total (the amounts are added);
  * turns every segment into a day (a visit) of that job, labelled with its Housecall Pro number, so 1800-3 can still be found;
  * moves each segment's notes, photos, hours, invoices and everything else onto the job, filed under its day;
  * removes the emptied segment jobs.
Nothing is deleted unless everything on it has been moved; a segment with something that can't move is left alone and reported.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/merge_views.py.
"""
import re
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from .models import Job, JobFile, Note, ScheduleEntry, TimeEntry

SEGMENT = re.compile(r"^(.*\S)-(\d{1,3})$")
DAY_HOURS = 8
CLOSED_STAGES = {"paid", "lost", "complete", "invoiced", "closed_out"}
# Left behind on purpose (they go away with the segment job): its own stage log, plus its review request or claim when the main job already has one.
DROP_WITH_CHILD = {"JobStageHistory"}


def number_of(job):
    """The Housecall Pro job number, without the ~date suffix that duplicate numbers get."""
    return (job.hcp_id or "").split("~")[0].strip()


def split_number(number):
    """('1800', 2) for '1800-2', or None when it is not a segment number."""
    m = SEGMENT.match((number or "").strip())
    return (m.group(1), int(m.group(2))) if m else None


def stays_separate(main_amount, amount):
    """True for a later segment that is really its own job. Extra days are entered at $0 (or repeat the main amount by mistake),
    so a segment with a different price of its own is separate work, such as a repeat service."""
    return main_amount > 0 and amount > 0 and amount != main_amount


def counted(amounts):
    """Add up segment amounts. A later segment with exactly the main segment's amount is counted once, not twice.

    Housecall Pro sometimes puts the whole price on the first two segments of a job (an entry slip). Later segments
    that match each other are NOT dropped: repeat work (four $179 gutter cleanings) is real money.
    Returns (total, repeated) where repeated is True when a later segment repeated the main amount."""
    if not amounts:
        return 0, False
    main, total, repeated = amounts[0], amounts[0], False
    for a in amounts[1:]:
        if a > 0 and a == main:
            repeated = True
            continue
        total += a
    return total, repeated


def find():
    """Families of imported jobs that are really one job. Returns a list of dicts, biggest first."""
    jobs = (Job.objects.filter(hcp_id__gt="").select_related("stage", "primary_contact", "site")
            .annotate(n_notes=Count("notes", distinct=True), n_files=Count("files", distinct=True), n_visits=Count("schedule_entries", distinct=True),
                      n_hours=Count("time_entries", distinct=True)))
    families = defaultdict(list)
    for job in jobs:
        parts = split_number(number_of(job))
        if parts:
            families[(parts[0], job.primary_contact_id, job.site_id)].append((parts[1], job))
    out = []
    for (base, _contact, _site), members in families.items():
        if len({n for n, _ in members}) < 2:
            continue
        members.sort(key=lambda m: (m[0], m[1].pk))
        main_amount = members[0][1].contract_total_cents
        separate = [(n, j) for n, j in members[1:] if stays_separate(main_amount, j.contract_total_cents)]
        members = [m for m in members if m not in separate]
        if len({n for n, _ in members}) < 2:
            continue
        parent = members[0][1]
        total, repeated = counted([j.contract_total_cents for _, j in members])
        out.append({"repeated": repeated, "separate": [{"number": number_of(j), "dollars": f"{j.contract_total_cents / 100:,.2f}"} for _, j in separate],
            "base": base, "parent": parent, "members": [{"suffix": n, "job": j, "number": number_of(j)} for n, j in members],
            "children": [j for _, j in members[1:]], "total_cents": total,
            "customer": parent.primary_contact.name, "address": str(parent.site),
        })
        out[-1]["total_dollars"] = f"{out[-1]['total_cents'] / 100:,.2f}"
        for m in out[-1]["members"]:
            m["dollars"] = f"{m['job'].contract_total_cents / 100:,.2f}"
    out.sort(key=lambda g: (-len(g["members"]), g["base"]))
    return out


def _day_for(job, number):
    """The visit that stands for this segment: its earliest visit (labelled), or a finished day made for it."""
    visits = list(job.schedule_entries.order_by("starts_at"))
    for v in visits:
        if v.hcp_ref == number:
            return v
    if visits:
        first = next((v for v in visits if not v.hcp_ref), None)
        if first is not None:
            first.hcp_ref = number
            first.save(update_fields=["hcp_ref", "updated_at"])
            return first
    when = timezone.localtime(job.created_at).date()
    start = timezone.make_aware(datetime.combine(when, time(7, 0)))
    return ScheduleEntry.objects.create(job=job, kind=ScheduleEntry.Kind.INSTALL, starts_at=start, ends_at=start + timedelta(hours=DAY_HOURS),
                                        status=ScheduleEntry.Status.DONE, hcp_ref=number,
                                        notes="Day from Housecall Pro job " + number + ". The length of the day is a guess.")


def _file_under(job, day):
    """Put the job's loose notes, photos and hours under its day."""
    Note.objects.filter(job=job, visit__isnull=True).update(visit=day)
    JobFile.objects.filter(job=job, visit__isnull=True).update(visit=day)
    TimeEntry.objects.filter(job=job, schedule_entry__isnull=True).update(schedule_entry=day)


def _move_everything(child, parent):
    """Point every row of `child` at `parent`. Returns what could not move, as {model name: count}."""
    stuck = {}
    for rel in Job._meta.related_objects:
        model, field = rel.related_model, rel.field.name
        if model.__name__ in DROP_WITH_CHILD:
            continue
        rows = model.objects.filter(**{field: child})
        if not rows.exists():
            continue
        if rel.one_to_one:
            if not model.objects.filter(**{field: parent}).exists():
                rows.update(**{field: parent})
            continue
        try:
            with transaction.atomic():
                rows.update(**{field: parent})
        except IntegrityError:
            stuck[model.__name__] = rows.count()
    return stuck


def merge(parent_id, child_ids):
    """Merge the given child jobs into the parent. Returns {"merged": n, "days": n, "kept": [numbers that could not be emptied]}."""
    kept, days = [], 0
    with transaction.atomic():
        parent = Job.objects.select_related("stage").select_for_update(of=("self",)).get(pk=parent_id)
        children = list(Job.objects.select_related("stage").filter(pk__in=child_ids).exclude(pk=parent.pk))
        children.sort(key=lambda j: ((split_number(number_of(j)) or ("", 0))[1], j.pk))
        parent_number = number_of(parent) or parent.job_number
        _file_under(parent, _day_for(parent, parent_number))
        days += 1
        amounts, merged = [parent.contract_total_cents], []
        open_stages = []
        for child in children:
            number = number_of(child) or child.job_number
            day = _day_for(child, number)
            _file_under(child, day)
            stuck = _move_everything(child, parent)
            days += 1
            amounts.append(child.contract_total_cents)
            if child.stage.key not in CLOSED_STAGES:
                open_stages.append(child.stage)
            child.refresh_from_db()
            leftovers = {r.related_model.__name__ for r in Job._meta.related_objects if not r.one_to_one and r.related_model.objects.filter(**{r.field.name: child}).exists()}
            if stuck or leftovers - DROP_WITH_CHILD:
                kept.append(number)
                continue
            child.delete()
            merged.append(number)
        total, repeated = counted(amounts)
        parent.contract_total_cents = total
        fields = ["contract_total_cents", "updated_at"]
        if open_stages and parent.stage.key in CLOSED_STAGES:
            parent.stage = max(open_stages, key=lambda s: s.sort_order)
            parent.completed_at = None
            fields += ["stage", "completed_at"]
        parent.save(update_fields=fields)
        if merged:
            Note.objects.create(job=parent, body="Merged Housecall Pro segments into this job as days: " + ", ".join(merged) + "."
                                + (" A later segment repeated the main segment's amount, so it was counted once." if repeated else ""), visit=None)
    return {"merged": len(merged), "days": days, "kept": kept}


def merge_all(base_keys=None):
    """Merge every family found (or only those whose base number is in base_keys). Returns the summed result."""
    result = {"families": 0, "merged": 0, "days": 0, "kept": []}
    for g in find():
        if base_keys is not None and g["base"] not in base_keys:
            continue
        r = merge(g["parent"].pk, [j.pk for j in g["children"]])
        result["families"] += 1
        result["merged"] += r["merged"]
        result["days"] += r["days"]
        result["kept"] += r["kept"]
    return result
