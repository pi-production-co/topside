"""DEMO COPY ONLY: fictional clocked hours for the last few weeks, so Time & payroll > Payroll hours has something to show.

If there is no field crew yet (a fresh demo_reset --load has none), five fictional people are added first. Every field crew member gets a regular Monday-to-Friday week on open jobs, a bit of shop and travel time, a training morning,
one person works long enough to go over 40, and the most recent week is left unapproved. Safe to run twice (entries carry a fixed
external id). Never run on real data: the commands that call this refuse unless CRM_DEMO=1.
"""
from datetime import datetime, time, timedelta

from django.utils import timezone

from ..models import Employee, EmployeePayRate, Job, TimeEntry
from ..pipeline import CLOSED_KEYS

CREW = [("Jo Whitaker", "crew_lead", 32), ("Dee Ortiz", "laborer", 22), ("Marcus Bell", "laborer", 21), ("Ray Castillo", "crew_lead", 31), ("Tina Park", "laborer", 22)]
WEEKS_BACK = 3                      # full weeks before this one
FIELD_ROLES = ("crew_lead", "laborer")


def _at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def add_payroll(today=None):
    """Returns how many time entries were added."""
    today = today or timezone.localdate()
    people = list(Employee.objects.filter(active=True, role__in=FIELD_ROLES).order_by("name"))
    if not people:                      # after demo_reset --load nobody has been added yet, so make a small fictional crew
        for i, (name, role, rate) in enumerate(CREW):
            emp = Employee.objects.create(name=name, role=role, hcp_id=f"demo-{i}")
            EmployeePayRate.objects.create(employee=emp, hourly_rate_cents=rate * 100, effective_from=today - timedelta(days=400))
        people = list(Employee.objects.filter(active=True, role__in=FIELD_ROLES).order_by("name"))
    jobs = list(Job.objects.exclude(stage__key__in=CLOSED_KEYS).filter(schedule_entries__isnull=False).distinct().order_by("pk")[:12]) \
        or list(Job.objects.exclude(stage__key__in=CLOSED_KEYS).order_by("pk")[:12])
    if not people or not jobs:
        return 0
    this_monday = today - timedelta(days=today.weekday())
    added = 0

    def add(emp, ext, day, start, end, job=None, activity="job", brk=0, approved=True):
        nonlocal added
        if TimeEntry.objects.filter(source=TimeEntry.Source.MANUAL, external_id=ext).exists():
            return
        stamp = timezone.now()
        t = TimeEntry(employee=emp, job=job, activity=activity, clock_in=_at(day, *start), clock_out=_at(day, *end), break_minutes=brk,
                      source=TimeEntry.Source.MANUAL, external_id=ext)
        if approved:
            t.approved_at, t.approved_by = stamp, None
        t.save()
        added += 1

    for w in range(-WEEKS_BACK, 1):
        monday = this_monday + timedelta(weeks=w)
        approved = w < -1               # the last full week and this one still wait for approval
        for pi, emp in enumerate(people):
            long_week = pi == 0         # the first person works long days and a Saturday
            for d in range(6 if long_week else 5):
                day = monday + timedelta(days=d)
                if day >= today:
                    continue
                key = f"demo-pay-{emp.pk}-{day.isoformat()}"
                job = jobs[(pi + d + w) % len(jobs)]
                if d == 1 and w == -2 and pi % 2 == 0:          # a training morning
                    add(emp, key + "-t", day, (7, 0), (11, 0), activity="training", approved=approved)
                    add(emp, key + "-j", day, (11, 30), (16, 0), job, approved=approved)
                elif d == 4 and pi % 3 == 1:                    # Friday in the shop, then a supplier run
                    add(emp, key + "-s", day, (7, 0), (11, 30), activity="shop", approved=approved)
                    add(emp, key + "-r", day, (11, 30), (12, 15), activity="travel", approved=approved)
                    add(emp, key + "-j", day, (12, 45), (16, 0), job, approved=approved)
                elif long_week and d < 5:
                    add(emp, key, day, (7, 0), (17, 0), job, brk=30, approved=approved)
                elif long_week:                                 # Saturday
                    add(emp, key, day, (7, 0), (12, 0), job, approved=approved)
                else:
                    add(emp, key, day, (7, 0), (15, 30), job, brk=30, approved=approved)
                    if d in (0, 2) and pi % 2 == 0:             # the drive back to the shop
                        add(emp, key + "-d", day, (15, 30), (16, 0), activity="travel", approved=approved)
    return added
