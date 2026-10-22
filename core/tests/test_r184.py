"""Tests: business names + contact person, find-a-job cards, back to prospect, no-materials jobs (r184)."""
# ruff: noqa
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import customer_moves as cm, deliveries as dv, hcp_import as hcp, job_finder, send_link as sl
from ..models import Contact, Job, JobPhase, Payment, Prospect, StageDefinition
from .test_deliveries import DeliveryBase


class Base(DeliveryBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r184boss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.contact = self.job1.primary_contact


class BusinessNameTests(Base):
    def test_greeting_uses_the_contact_person(self):
        self.contact.name, self.contact.contact_person = "Willow Creek Apartments", "Dee Ortiz"
        self.contact.save()
        self.assertEqual(self.contact.greeting_name, "Dee")
        self.contact.contact_person = ""
        self.assertEqual(self.contact.greeting_name, "Willow")

    def test_send_link_words_greet_the_person(self):
        self.contact.name, self.contact.contact_person = "Willow Creek Apartments", "Dee Ortiz"
        self.contact.save()
        t = sl.target("timeline", self.job1.pk)
        self.assertIn("Hi Dee,", sl.default_message(t, "email"))
        self.assertNotIn("Hi Willow", sl.default_message(t, "email"))

    def test_import_names_a_business_by_its_company(self):
        self.assertEqual(hcp.name_and_person("Dee", "Ortiz", "x", "Willow Creek Apts", True), ("Willow Creek Apts", "Dee Ortiz"))
        self.assertEqual(hcp.name_and_person("Dee", "", "x", "Willow Creek Apts", False), ("Willow Creek Apts", "Dee"))   # first name only plus a company
        self.assertEqual(hcp.name_and_person("Pat", "Hayes", "x", "", False), ("Pat Hayes", ""))
        self.assertEqual(hcp.name_and_person("Pat", "Hayes", "x", "Hayes Plumbing", False), ("Pat Hayes", ""))          # a person who also has a company stays a person
        self.assertEqual(hcp.person_name("Jo", "Smith", "x", "Acme Roofing", True), "Acme Roofing")

    def test_import_job_types_include_pmp(self):
        self.assertEqual(hcp.job_type_for("PMP 2020", False), "pmp")
        self.assertEqual(hcp.job_type_for("Gutter cleaning", False), "pmp")
        self.assertEqual(hcp.job_type_for("Gutter replacement", False), "retail")
        self.assertEqual(hcp.job_type_for("PMP", True), "commercial")

    def test_review_list_and_fixing(self):
        one = Contact.objects.create(name="Willow", phone="501-555-0101")
        two = Contact.objects.create(name="Pat Lee", phone="501-555-0102")
        names = [c.name for c in cm.review_candidates()]
        self.assertIn("Willow", names)
        self.assertNotIn("Pat Lee", names)
        r = self.client.get(reverse("business_names"))
        self.assertContains(r, "Business names to review")
        self.client.post(reverse("business_names_save", args=[one.pk]), {"name": "Willow Creek Apartments", "contact_person": "Dee Ortiz"})
        one.refresh_from_db()
        self.assertEqual((one.name, one.contact_person, one.name_reviewed), ("Willow Creek Apartments", "Dee Ortiz", True))
        self.assertNotIn(one.pk, [c.pk for c in cm.review_candidates()])

    def test_this_is_fine_takes_it_off_the_list(self):
        c = Contact.objects.create(name="Cher")
        self.client.post(reverse("business_names_save", args=[c.pk]), {"action": "fine", "name": "Cher"})
        self.assertNotIn(c.pk, [x.pk for x in cm.review_candidates()])

    def test_commercial_customer_is_listed(self):
        self.job1.job_type = "commercial"
        self.job1.save()
        self.assertIn(self.contact.pk, [c.pk for c in cm.review_candidates()])

    def test_empty_name_rejected(self):
        c = Contact.objects.create(name="Willow")
        self.client.post(reverse("business_names_save", args=[c.pk]), {"name": "  ", "contact_person": "x"})
        c.refresh_from_db()
        self.assertEqual(c.name, "Willow")

    def test_needs_permission(self):
        u = get_user_model().objects.create_user("noperm", "n@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("business_names")).status_code, 403)

    def test_person_shows_on_the_customer_page_and_directory_links_to_review(self):
        self.contact.contact_person = "Dee Ortiz"
        self.contact.save()
        self.assertContains(self.client.get(reverse("customer_page", args=[self.contact.pk])), "Dee Ortiz")
        self.assertContains(self.client.get(reverse("customer_directory")), "Review business names")


class FindJobCardTests(Base):
    def test_search_helper(self):
        found = job_finder.search(self.contact.name.split()[0])
        self.assertTrue(any(f["job"].pk == self.job1.pk for f in found))
        self.assertEqual(job_finder.search("  "), [])

    def test_change_orders_page_card(self):
        r = self.client.get(reverse("change_orders") + "?find=" + self.contact.name.split()[0])
        self.assertContains(r, 'id="co-new"')
        self.assertContains(r, reverse("change_order_new", args=[self.job1.pk]))
        self.assertContains(r, "Start change order")

    def test_timelines_page_card(self):
        r = self.client.get(reverse("gantt") + "?find=" + self.contact.name.split()[0])
        self.assertContains(r, 'id="gt-new"')
        self.assertContains(r, "Start timeline")
        self.assertContains(r, reverse("job_timeline", args=[self.job1.pk]) + "#gt-edit")

    def test_timeline_link_says_open_when_phases_exist(self):
        today = timezone.localdate()
        JobPhase.objects.create(job=self.job1, name="Tear-off", start_on=today, end_on=today + timedelta(days=2), sort_order=1)
        r = self.client.get(reverse("gantt") + "?find=" + self.contact.name.split()[0])
        self.assertContains(r, "Open timeline")


class BackToProspectTests(Base):
    def lose(self, job=None):
        job = job or self.job1
        job.stage = StageDefinition.objects.get(key="lost")
        job.save()
        return job

    def test_active_job_blocks_the_move(self):
        self.assertIn("not marked Lost", cm.blocker(self.contact))
        with self.assertRaises(cm.MoveError):
            cm.back_to_prospect(self.contact)

    def test_payments_block_the_move(self):
        from ..models import Invoice
        self.lose()
        inv = Invoice.objects.create(job=self.job1)
        Payment.objects.create(invoice=inv, amount_cents=100, method="check", received_at=timezone.localdate())
        self.assertIn("payments", cm.blocker(self.contact))

    def test_move_makes_a_prospect_and_hides_the_customer(self):
        self.lose()
        p = cm.back_to_prospect(self.contact, self.boss)
        self.contact.refresh_from_db()
        self.assertIsNotNone(self.contact.back_to_prospect_at)
        self.assertEqual((p.name, p.status, p.converted_contact_id), (self.contact.name, "contacted", self.contact.pk))
        self.assertEqual(p.follow_up_on, timezone.localdate() + timedelta(days=14))
        self.assertIn("Moved back from customers", p.notes)
        self.assertIn(self.job1.job_number, p.notes)
        self.assertEqual(p.address, self.job1.site.address)
        self.assertNotContains(self.client.get(reverse("customer_directory")), self.contact.name)
        self.assertContains(self.client.get(reverse("customer_directory") + "?q=" + self.contact.name.split()[0]), self.contact.name)

    def test_cannot_move_twice(self):
        self.lose()
        cm.back_to_prospect(self.contact)
        self.assertIn("already", cm.blocker(self.contact))

    def test_button_and_banner(self):
        self.lose()
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, "Move back to prospects")
        r = self.client.post(reverse("back_to_prospect", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 302)
        p = Prospect.objects.get(converted_contact=self.contact)
        self.assertIn(str(p.pk), r["Location"])
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(page, "Not a customer right now")
        self.assertNotContains(page, "Move back to prospects")

    def test_button_not_offered_with_live_work(self):
        self.assertNotContains(self.client.get(reverse("customer_page", args=[self.contact.pk])), "Move back to prospects")

    def test_customer_again_closes_the_prospect(self):
        self.lose()
        p = cm.back_to_prospect(self.contact)
        self.client.post(reverse("customer_again", args=[self.contact.pk]))
        self.contact.refresh_from_db()
        p.refresh_from_db()
        self.assertIsNone(self.contact.back_to_prospect_at)
        self.assertEqual(p.status, "converted")

    def test_a_new_job_makes_them_a_customer_again(self):
        self.lose()
        p = cm.back_to_prospect(self.contact)
        Job.objects.create(site=self.job1.site, primary_contact=self.contact, stage=StageDefinition.objects.get(key="lead") if StageDefinition.objects.filter(key="lead").exists() else self.job1.stage)
        self.contact.refresh_from_db()
        p.refresh_from_db()
        self.assertIsNone(self.contact.back_to_prospect_at)
        self.assertEqual(p.status, "converted")

    def test_prospect_convert_reuses_the_same_customer(self):
        self.lose()
        self.contact.phone = ""
        self.contact.save()
        p = cm.back_to_prospect(self.contact)
        p.phone = ""
        p.status = "qualified"
        p.save()
        before = Contact.objects.count()
        c, created = p.convert()
        self.assertEqual((c.pk, created, Contact.objects.count()), (self.contact.pk, False, before))
        c.refresh_from_db()
        self.assertIsNone(c.back_to_prospect_at)

    def test_move_needs_permission(self):
        self.lose()
        u = get_user_model().objects.create_user("noperm2", "n@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("back_to_prospect", args=[self.contact.pk])).status_code, 403)


class NoMaterialsTests(Base):
    def test_property(self):
        self.assertFalse(self.job1.no_materials)
        self.job1.needs_materials = False
        self.assertTrue(self.job1.no_materials)
        self.job1.needs_materials, self.job1.job_type = True, "pmp"
        self.assertTrue(self.job1.no_materials)

    def test_pmp_and_no_materials_jobs_are_not_flagged_as_needing_an_order(self):
        self.work(self.job1, 4)
        self.work(self.job2, 4)
        self.assertEqual({r["job"].pk for r in dv.jobs_needing_orders(self.today)}, {self.job1.pk, self.job2.pk})
        self.job1.job_type = "pmp"
        self.job1.save()
        self.job2.needs_materials = False
        self.job2.save()
        self.assertEqual(dv.jobs_needing_orders(self.today), [])
        self.assertEqual(dv.flags_bulk([self.job1.pk, self.job2.pk], self.today), {})

    def test_job_page_badge_and_card(self):
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-materials"')
        self.assertNotContains(r, 'id="jo-nomat"')
        self.job1.job_type = "pmp"
        self.job1.save()
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-nomat"')
        self.assertNotContains(r, 'id="jo-materials"')

    def test_pipeline_shows_pmp_label(self):
        self.job1.job_type = "pmp"
        self.job1.save()
        self.assertContains(self.client.get(reverse("pipeline_board")), "PMP")

    def test_pmp_is_a_job_type_everywhere(self):
        self.assertIn("pmp", dict(Job.JobType.choices))
        self.assertIn("pmp", dict(Prospect._meta.get_field("interest").choices))
