from django.urls import reverse
from django.utils import timezone

from core import lead_dupes
from core.models import CallRecord, Contact, Prospect, SequenceSend
from core.tests.common import DashboardBase


class DupeTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.a = Prospect.objects.create(name="Ann Lee", phone="(501) 555-0101", notes="first")
        self.b = Prospect.objects.create(name="Ann L.", phone="501-555-0101", email="ann@x.com", address="1 Oak St", status="contacted", follow_up_on=timezone.localdate(), notes="second")
        self.c = Prospect.objects.create(name="Ann Lee", email="ANN@x.com", city="Conway")
        self.d = Prospect.objects.create(name="Zed", phone="501-555-0999")
        self.e = Prospect.objects.create(name="Done", phone="501-555-0101", status="converted")

    def test_find(self):
        gs = lead_dupes.find()
        self.assertEqual(len(gs), 1)
        self.assertEqual({p.pk for p in gs[0]["people"]}, {self.a.pk, self.b.pk, self.c.pk})
        self.assertEqual(gs[0]["keeper"], self.b.pk)
        self.assertIn("Same phone", gs[0]["why"])

    def test_same_name_address(self):
        Prospect.objects.create(name="Bo K", address="9 Elm St.")
        Prospect.objects.create(name="bo k", address="9 elm st")
        self.assertEqual(len(lead_dupes.find()), 2)

    def test_merge(self):
        call = CallRecord.objects.create(direction="out", prospect=self.a)
        SequenceSend.objects.create(prospect=self.a, sent_to="a@x.com", subject="hi")
        r = lead_dupes.merge(self.b.pk, [self.a.pk, self.c.pk, self.b.pk])
        k = r["keeper"]
        self.assertEqual(Prospect.objects.filter(pk__in=[self.a.pk, self.c.pk]).count(), 0)
        self.assertEqual((k.status, k.city, k.email, k.address), ("contacted", "Conway", "ann@x.com", "1 Oak St"))
        self.assertIn("second", k.notes)
        self.assertIn("first", k.notes)
        self.assertIn("Merged in Ann Lee", k.notes)
        self.assertEqual(k.sequence_sends.count(), 1)
        call.refresh_from_db()
        self.assertEqual(call.prospect_id, k.pk)
        self.assertEqual(k.created_at, min(self.a.created_at, self.b.created_at))

    def test_converted_refused(self):
        with self.assertRaises(ValueError):
            lead_dupes.merge(self.a.pk, [self.e.pk])

    def test_page(self):
        r = self.client.get(reverse("lead_duplicates"))
        self.assertContains(r, "lead-dupes")
        r = self.client.post(reverse("lead_duplicates"), {"keeper": self.b.pk, "member": [self.a.pk, self.b.pk, self.c.pk]})
        self.assertEqual(Prospect.objects.exclude(status="converted").count(), 2)
        r = self.client.post(reverse("lead_duplicates"), {"keeper": self.b.pk, "member": [self.b.pk, self.d.pk]})
        self.assertTrue(Prospect.objects.filter(pk=self.d.pk).exists())          # not in the same group: refused

    def test_permission_and_button(self):
        self.assertContains(self.client.get(reverse("admin:core_prospect_changelist")), "find-dupes")
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("lead_duplicates")).status_code, 403)
