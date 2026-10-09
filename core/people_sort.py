"""
Sort the people imported from Housecall Pro into employees and subcontractors.

Housecall Pro gives everyone a "seat", so subcontractors arrive as employees. For each person chosen as a subcontractor this
  * finds or starts the Subcontractor (people typing the same company name are merged into one record, so a sub who shows up as
    both "DC Roofing" and "Dan Cole" ends up as one);
  * moves their visits: the person's name comes off the visit and the visit is assigned to the subcontractor (visits that
    already have a subcontractor keep it);
  * takes them out of any crew;
  * marks the employee record inactive (kept, so old hours and history stay).
People with a login, or who are an Owner/Office/Sales/PM role, are not offered, since they are clearly staff.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/sort_views.py.
"""
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Crew, Employee, ScheduleEntry, Subcontractor

STAFF_ROLES = ("owner", "office", "dispatcher", "sales", "pm")


def people():
    """Active employees who could be subcontractors, with the clues that help decide."""
    now = timezone.now()
    qs = (Employee.objects.filter(active=True, user__isnull=True).exclude(role__in=STAFF_ROLES)
          .annotate(hours=Count("time_entries", distinct=True),
                    visits=Count("schedule_entries", distinct=True),
                    upcoming=Count("schedule_entries", filter=Q(schedule_entries__starts_at__gte=now), distinct=True))
          .order_by("name"))
    return list(qs)


def convert(choices):
    """choices = [(employee id, company name)]. Returns {"converted": n, "visits": n, "new": n, "merged": n, "skipped": n}."""
    out = {"converted": 0, "visits": 0, "new": 0, "merged": 0, "skipped": 0}
    through = ScheduleEntry.employees.through
    with transaction.atomic():
        for emp_id, company in choices:
            emp = Employee.objects.filter(pk=emp_id, active=True, user__isnull=True).first()
            company = " ".join((company or "").split())[:200]
            if emp is None or emp.role in STAFF_ROLES:
                out["skipped"] += 1
                continue
            company = company or emp.name
            sub = Subcontractor.objects.filter(company__iexact=company).first()
            if sub is None:
                sub = Subcontractor.objects.create(company=company, contact_name=emp.name if emp.name.lower() != company.lower() else "",
                                                   phone=emp.phone, email=emp.email)
                out["new"] += 1
            else:
                changed = []
                for field, value in (("phone", emp.phone), ("email", emp.email), ("contact_name", emp.name if emp.name.lower() != company.lower() else "")):
                    if value and not getattr(sub, field):
                        setattr(sub, field, value)
                        changed.append(field)
                if changed:
                    sub.save(update_fields=changed + ["updated_at"])
                out["merged"] += 1
            ids = list(through.objects.filter(employee_id=emp.pk).values_list("scheduleentry_id", flat=True))
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                ScheduleEntry.objects.filter(pk__in=chunk, assigned_subcontractor__isnull=True).update(assigned_subcontractor=sub)
            through.objects.filter(employee_id=emp.pk).delete()
            out["visits"] += len(ids)
            for crew in Crew.objects.filter(Q(members=emp) | Q(lead=emp)).distinct():
                crew.members.remove(emp)
                if crew.lead_id == emp.pk:
                    crew.lead = None
                    crew.save(update_fields=["lead", "updated_at"])
            emp.active = False
            emp.save(update_fields=["active", "updated_at"])
            out["converted"] += 1
    return out
