"""Tests: request-form photos are copied onto the customer's job (core/intake_carry.py)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.urls import reverse

from .. import intake, intake_carry
from ..models import Contact, Job, JobFile, Property, Prospect, ProspectPhoto, StageDefinition
from .common import PhotoBase, upload_of


class IntakeCarryTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("icboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.cust = Contact.objects.create(name="Pat Doe", phone="5015550101")
        self.pros = Prospect.objects.create(name="Pat Doe", phone="5015550101", status="converted", converted_contact=self.cust)
        intake.save_photos(self.pros, [upload_of(), upload_of()])

    def mk(self, contact, **kw):
        site = Property.objects.create(contact=contact, address="1 Oak St", city="Conway", state="AR", zip_code="72032")
        stage = StageDefinition.objects.first() or StageDefinition.objects.create(name="Lead", key="lead", sort_order=1)
        return Job(site=site, primary_contact=contact, stage=stage, **kw)

    def new_job(self, **kw):
        j = self.mk(self.cust, **kw)
        j.save()
        return j

    def test_first_new_job_gets_the_photos(self):
        job = self.new_job()
        files = list(job.files.all())
        self.assertEqual(len(files), 2)
        self.assertTrue(all(f.kind == "photo" and f.tags == "request form" and f.thumb for f in files))
        self.assertEqual(self.pros.photos.count(), 2)           # the prospect keeps its own
        self.assertFalse(ProspectPhoto.objects.filter(copied_to__isnull=True).exists())

    def test_second_job_does_not_get_them_again(self):
        self.new_job()
        job2 = self.new_job()
        self.assertEqual(job2.files.count(), 0)

    def test_other_customers_jobs_get_nothing(self):
        other = Contact.objects.create(name="Lee Roe", phone="5015550199")
        job = self.mk(other)
        job.save()
        self.assertEqual(job.files.count(), 0)
        self.assertEqual(ProspectPhoto.objects.filter(copied_to__isnull=True).count(), 2)

    def test_unconverted_prospect_photos_wait(self):
        p = Prospect.objects.create(name="New Person", phone="5015550177")
        intake.save_photos(p, [upload_of()])
        self.assertEqual(self.new_job().files.count(), 2)       # only Pat's, not the open prospect's
        self.assertEqual(ProspectPhoto.objects.filter(prospect=p, copied_to__isnull=True).count(), 1)

    def test_unreadable_photo_is_skipped_not_fatal(self):
        bad = self.pros.photos.first()
        import os
        os.remove(bad.file.path)
        job = self.new_job()
        self.assertEqual(job.files.count(), 1)
        self.assertEqual(ProspectPhoto.objects.filter(copied_to__isnull=True).count(), 1)

    def test_button_adds_photos_to_an_older_job_once(self):
        ProspectPhoto.objects.update(copied_to=None)
        JobFile.objects.all().delete()
        job = self.mk(self.cust, job_number="OLD-1")
        Job.objects.bulk_create([job])
        job = Job.objects.get(job_number="OLD-1")
        r = self.client.get(reverse("job_overview", args=[job.pk]))
        self.assertContains(r, "2 photos the customer sent")
        r = self.client.post(reverse("job_request_photos", args=[job.pk]), follow=True)
        self.assertContains(r, "Added 2 photos")
        self.assertEqual(job.files.count(), 2)
        r = self.client.post(reverse("job_request_photos", args=[job.pk]), follow=True)
        self.assertContains(r, "no request-form photos waiting")
        self.assertEqual(job.files.count(), 2)
        self.assertNotContains(self.client.get(reverse("job_overview", args=[job.pk])), "the customer sent with their request form")

    def test_button_needs_permission(self):
        job = self.new_job()
        self.client.force_login(get_user_model().objects.create_user("nobody2", password="pw", is_staff=True))
        r = self.client.post(reverse("job_request_photos", args=[job.pk]))
        self.assertIn(r.status_code, (302, 403))
        self.assertEqual(JobFile.objects.filter(uploaded_by__username="nobody2").count(), 0)
