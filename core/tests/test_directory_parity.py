"""Tests: the fast Customers search gives exactly the same answers as the old read-everything version."""
# ruff: noqa
import datetime as dt
import random

from django.test import TestCase
from django.utils import timezone

from core import directory as new
from core.models import Building, Contact, InsuranceClaim, Job, Property, ScheduleEntry, StageDefinition
from . import old_directory as old

QUERIES = ["", "smith", "SMITH", "oak", "smith oak", "5015", "501-555", "(501) 555", "123", "9", "claim", "state farm", "build", "tower", "zzz", "john smith", "elm st", "72032", "conway little", "a", "  smith   oak  "]


def summarize(d):
    return {
        "total": d.total, "page": d.page, "pages": d.pages, "all_open": d.all_open,
        "rows": [
            (c.id, c.name, c.open_count, c.next_visit, c.child_hit, c.expanded, c.empty_properties,
             [(j.id, j.number, j.address, j.stage, j.hit, j.is_open, j.building, [(v.kind, v.when, v.status) for v in j.visits]) for j in c.jobs],
             [(g.address, [(n, [j.id for j in kids]) for n, kids in g.buildings], [j.id for j in g.loose]) for g in c.groups])
            for c in d.customers
        ],
    }


class ParityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        rnd = random.Random(7)
        cls.stage_open = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        cls.stage_closed = StageDefinition.objects.create(key="paid", label="Paid", sort_order=2, applies_to="both")
        first = ["John", "Mary", "Pat", "Lee", "Dana", "Sam", "Alex"]
        last = ["Smith", "Jones", "Oak", "Brown", "Tower", "Hayes"]
        streets = ["Oak", "Elm", "Maple", "Tower", "Main"]
        base = timezone.now() - dt.timedelta(days=400)
        contacts = []
        for i in range(45):
            contacts.append(Contact.objects.create(
                name=f"{rnd.choice(first)} {rnd.choice(last)}" + (f" {i}" if i % 3 else ""),
                phone=rnd.choice(["(501) 555-%04d" % i, "501555%04d" % i, "501.555.%04d" % i, ""]),
                email=rnd.choice(["", f"p{i}@mail.test"]),
                hcp_id=rnd.choice(["", f"cus_{i:04d}"]),
            ))
        for i, c in enumerate(contacts):
            Contact.objects.filter(pk=c.pk).update(created_at=base + dt.timedelta(hours=i * 7))
        props = []
        for c in contacts:
            for _ in range(rnd.choice([0, 1, 1, 2])):
                props.append(Property.objects.create(
                    contact=c, address=f"{rnd.randint(1, 999)} {rnd.choice(streets)} St", city=rnd.choice(["Conway", "Little Rock", "Maumelle"]),
                    zip_code=rnd.choice(["72032", "72201", ""])))
        for p in props[::5]:
            Building.objects.create(property=p, name=rnd.choice(["Building C", "Tower One", "Clubhouse"]))
        n = 0
        jobs = []
        for c in contacts:
            for _ in range(rnd.choice([0, 1, 2, 3])):
                site = rnd.choice(props) if rnd.random() < 0.15 else (rnd.choice([p for p in props if p.contact_id == c.pk] or props))
                b = Building.objects.filter(property=site).first() if rnd.random() < 0.5 else None
                n += 1
                j = Job.objects.create(site=site, primary_contact=c, stage=rnd.choice([cls.stage_open, cls.stage_closed]),
                                       job_number=f"{rnd.randint(1000, 9999)}{rnd.randint(1000, 9999)}-{n}", building=b)
                Job.objects.filter(pk=j.pk).update(created_at=base + dt.timedelta(hours=n * 20 + rnd.randint(0, 9)))
                jobs.append(j)
        for j in jobs[::4]:
            InsuranceClaim.objects.create(job=j, carrier=rnd.choice(["State Farm", "Allstate"]), claim_number=f"CLAIM-{j.pk}")
        now = timezone.now()
        for j in jobs[::3]:
            ScheduleEntry.objects.create(job=j, kind=rnd.choice(["install", "estimate"]), starts_at=now + dt.timedelta(days=rnd.randint(-3, 9), hours=1),
                                         ends_at=now + dt.timedelta(days=rnd.randint(-3, 9), hours=3) + dt.timedelta(days=1),
                                         status=rnd.choice(["planned", "done", "cancelled", "confirmed"]))

    def same(self, **kw):
        a, b = summarize(old.build_directory(**kw)), summarize(new.build_directory(**kw))
        self.assertEqual(a, b, kw)

    def test_every_query_and_filter_combination_matches_the_old_search(self):
        for q in QUERIES:
            for open_only in (False, True):
                for upcoming_only in (False, True):
                    self.same(q=q, open_only=open_only, upcoming_only=upcoming_only)

    def test_the_data_is_rich_enough_to_mean_something(self):
        self.assertGreater(new.build_directory(q="smith").total, 2)
        self.assertGreater(new.build_directory(q="claim").total, 1)
        self.assertGreater(new.build_directory(q="5015").total, 1)
        self.assertEqual(new.build_directory(q="zzz").total, 0)
        self.assertTrue(any(c.groups for c in new.build_directory(q="").customers + new.build_directory(q="", page=2).customers))

    def test_sorting_and_paging_match(self):
        for sort in ("recent", "name"):
            for q in ("", "smith"):
                for page in (1, 2, 3, 99):
                    self.same(q=q, sort=sort, page=page, per_page=7)
