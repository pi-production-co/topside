"""Tests: merging duplicate customers (r300)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .. import contact_merge, hcp_import
from ..models import Building, ChangeLog, Contact, ContactAlias, Job, Property, QbdMatch, QbdRecord, StageDefinition, TextMessage


class Base(TestCase):
    def setUp(self):
        self.stage = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        self.user = get_user_model().objects.create_superuser("boss", "b@x.com", "pw")
        self.client.force_login(self.user)

    def cust(self, name="University of Central Arkansas", hcp="", phone="", email="", addr="201 Donaghey Ave", **kw):
        c = Contact.objects.create(name=name, hcp_id=hcp, phone=phone, email=email, **kw)
        p = Property.objects.create(contact=c, address=addr, city="Conway", state="AR", zip_code="72035")
        return c, p

    def job(self, c, p, n=1):
        for _ in range(n):
            Job.objects.create(site=p, primary_contact=c, stage=self.stage)


class Finding(Base):
    def test_same_name_once_capitals_punctuation_and_inc_are_ignored(self):
        for name in ("University of Central Arkansas", "UNIVERSITY OF CENTRAL ARKANSAS", "The University of Central Arkansas, Inc.", "Other Customer"):
            self.cust(name)
        groups = contact_merge.find()
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["rows"]), 3)

    def test_the_one_with_most_jobs_is_suggested_and_not_a_duplicate_is_remembered(self):
        a, pa = self.cust(); b, pb = self.cust()
        self.job(b, pb, 3); self.job(a, pa, 1)
        g = contact_merge.find()[0]
        self.assertEqual(g["keeper"], b.pk)
        contact_merge.mark_separate([a.pk, b.pk])
        self.assertEqual(contact_merge.find(), [])

    def test_search_finds_differently_named_customers(self):
        self.cust("UCA Athletics"); self.cust("Univ. of Central Arkansas (UCA)")
        self.assertEqual(len(contact_merge.find("UCA")[0]["rows"]), 2)
        self.assertEqual(contact_merge.find("nothing like it"), [])


class Merging(Base):
    def test_everything_moves_and_blanks_fill_but_nothing_is_overwritten(self):
        a, pa = self.cust(hcp="H1", phone="501-555-0001")
        b, pb = self.cust(hcp="H2", phone="501-555-9999", email="fac@uca.edu", sms_opt_out=True, contact_person="Pat")
        c, pc = self.cust(hcp="H3", addr="1 Other Rd")
        self.job(a, pa, 2); self.job(b, pb, 3); self.job(c, pc, 1)
        Building.objects.create(property=pa, name="Gym"); Building.objects.create(property=pb, name="Gym"); Building.objects.create(property=pb, name="Library")
        TextMessage.objects.create(contact=b, direction="in", body="hi") if hasattr(TextMessage, "direction") else None
        r = contact_merge.merge(a.pk, [b.pk, c.pk], self.user)
        self.assertEqual((r["customers"], r["jobs"], r["addresses"]), (2, 4, 2))
        self.assertEqual(Contact.objects.count(), 1)
        a.refresh_from_db()
        self.assertEqual((a.phone, a.email, a.contact_person, a.sms_opt_out), ("501-555-0001", "fac@uca.edu", "Pat", True))       # phone not overwritten; email filled; opt-out wins
        self.assertEqual(Job.objects.filter(primary_contact=a).count(), 6)
        self.assertEqual(sorted(Property.objects.filter(contact=a).values_list("address", flat=True)), ["1 Other Rd", "201 Donaghey Ave"])   # the same address is one address
        self.assertEqual(sorted(Building.objects.filter(property__address="201 Donaghey Ave").values_list("name", flat=True)), ["Gym", "Gym (merged)", "Library"])
        self.assertEqual(Job.objects.filter(site__address="201 Donaghey Ave").count(), 5)
        self.assertEqual(set(ContactAlias.objects.values_list("hcp_id", flat=True)), {"H2", "H3"})
        log = ChangeLog.objects.filter(model="contact", object_id=a.pk).last()
        self.assertIn("Merged in 2 duplicate customers", str(log.changes))

    def test_refuses_nonsense(self):
        a, _ = self.cust()
        with self.assertRaises(contact_merge.MergeError):
            contact_merge.merge(a.pk, [a.pk])
        with self.assertRaises(contact_merge.MergeError):
            contact_merge.merge(a.pk, [999999])

    def test_quickbooks_matches_on_the_duplicate_are_dropped(self):
        a, _ = self.cust(); b, _ = self.cust()
        rec = QbdRecord.objects.create(kind="customer", list_id="Q1", full_name="UCA")
        QbdMatch.objects.create(contact=b, record=rec, confirmed=True)
        contact_merge.merge(a.pk, [b.pk])
        self.assertFalse(QbdMatch.objects.exists())

    def test_a_later_import_files_the_old_hcp_customer_under_the_kept_one(self):
        a, pa = self.cust(hcp="H1"); b, pb = self.cust(hcp="H2")
        contact_merge.merge(a.pk, [b.pk])
        totals = {k: 0 for k in ("customers_existing", "customers_linked", "phones_filled", "emails_filled")}
        c = {"id": "H2", "name": "University of Central Arkansas", "cp": "", "ph": "", "em": "", "pref": "sms", "oo": False, "nr": False, "so": "", "cr": "", "pr": [], "nt": "", "dns": False}
        hcp_import._batch([0], [c], {}, {}, {}, {}, None, totals)
        self.assertEqual(Contact.objects.count(), 1)
        self.assertEqual(totals["customers_existing"], 1)


class Page(Base):
    def test_page_needs_the_confirm_box_then_merges(self):
        a, pa = self.cust(); b, pb = self.cust()
        self.job(a, pa); self.job(b, pb)
        self.assertContains(self.client.get(reverse("merge_customers")), "University of Central Arkansas")
        self.client.post(reverse("merge_customers"), {"action": "merge", "keeper": a.pk, "member": [a.pk, b.pk]})
        self.assertEqual(Contact.objects.count(), 2)                              # not confirmed: nothing happened
        self.client.post(reverse("merge_customers"), {"action": "merge", "keeper": a.pk, "member": [a.pk, b.pk], "sure": "1"})
        self.assertEqual(Contact.objects.count(), 1)
        self.assertEqual(Job.objects.filter(primary_contact=a).count(), 2)

    def test_only_the_owner(self):
        u = get_user_model().objects.create_user("nobody", password="x", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("merge_customers")).status_code, 403)
