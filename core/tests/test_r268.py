"""Tests: daily work reports and the customer portal photos (core/daily_reports.py)."""
# ruff: noqa
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.core.files.base import ContentFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from .. import daily_reports, portal
from ..models import DailyReport, JobFile
from .common import DashboardBase

TMP = tempfile.mkdtemp()
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")


@override_settings(MEDIA_ROOT=TMP)
class Base(DashboardBase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", "Daily roof", "7 Pine St")
        self.today = timezone.localdate()
        self.p1 = self.photo(self.j)
        self.p2 = self.photo(self.j)
        self.url = reverse("daily_report", args=[self.j.pk])

    def photo(self, job):
        p = JobFile(job=job, kind="photo", taken_at=timezone.now())
        p.file.save("a.png", ContentFile(PNG), save=False)
        p.thumb.save("a.png", ContentFile(PNG), save=False)
        p.save()
        return p

    def post(self, **kw):
        d = {"day": self.today.isoformat(), "summary": "Tore off the north slope.", "photo": [self.p1.pk], "action": "publish"}
        d.update(kw)
        return self.client.post(self.url, d)


class WriteTests(Base):
    def test_form_lists_todays_photos_ticked(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Daily report")
        self.assertContains(r, f'value="{self.p1.pk}" checked')

    def test_publish_and_portal_shows_only_ticked(self):
        portal.turn_on(self.j)
        self.assertEqual(self.post().status_code, 302)
        r = DailyReport.objects.get()
        self.assertIsNotNone(r.published_at)
        self.assertEqual([p.pk for p in r.photos.all()], [self.p1.pk])
        c = Client()
        page = c.get(portal.public_path(self.j))
        self.assertContains(page, "Tore off the north slope.")
        self.assertContains(page, reverse("portal_photo", args=[self.j.portal_token, self.p1.pk]))
        self.assertNotContains(page, reverse("portal_photo", args=[self.j.portal_token, self.p2.pk]))
        self.assertEqual(c.get(reverse("portal_photo", args=[self.j.portal_token, self.p1.pk])).status_code, 200)
        self.assertEqual(c.get(reverse("portal_photo", args=[self.j.portal_token, self.p2.pk])).status_code, 404)

    def test_draft_not_visible_and_unpublish(self):
        portal.turn_on(self.j)
        self.post(action="draft")
        c = Client()
        self.assertNotContains(c.get(portal.public_path(self.j)), "Tore off")
        self.assertEqual(c.get(reverse("portal_photo", args=[self.j.portal_token, self.p1.pk])).status_code, 404)
        self.post()
        self.assertContains(c.get(portal.public_path(self.j)), "Tore off")
        self.post(action="unpublish")
        self.assertNotContains(c.get(portal.public_path(self.j)), "Tore off")

    def test_other_jobs_photo_cannot_be_attached_or_fetched(self):
        other = self.job("estimate", "Other", "9 Elm St")
        foreign = self.photo(other)
        portal.turn_on(self.j)
        self.post(photo=[foreign.pk, self.p1.pk])
        self.assertEqual([p.pk for p in DailyReport.objects.get().photos.all()], [self.p1.pk])
        self.assertEqual(Client().get(reverse("portal_photo", args=[self.j.portal_token, foreign.pk])).status_code, 404)

    def test_empty_publish_refused_and_update_same_day(self):
        r = self.post(summary="", photo=[])
        self.assertContains(r, "Write a few words")
        self.assertEqual(DailyReport.objects.count(), 0)
        self.post()
        self.post(summary="Changed.")
        self.assertEqual(DailyReport.objects.count(), 1)
        self.assertEqual(DailyReport.objects.get().summary, "Changed.")

    def test_future_day_clamped_and_delete(self):
        self.post(day=(self.today + timedelta(days=5)).isoformat())
        self.assertEqual(DailyReport.objects.get().day, self.today)
        self.post(action="delete")
        self.assertEqual(DailyReport.objects.count(), 0)

    def test_permissions(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(DailyReport.objects.count(), 0)
        self.assertNotContains(self.client.get(reverse("job_overview", args=[self.j.pk])), 'id="jo-daily"')

    def test_job_page_card(self):
        self.post()
        page = self.client.get(reverse("job_overview", args=[self.j.pk]))
        self.assertContains(page, 'id="jo-daily"')
        self.assertContains(page, "shown to the customer")

    def test_notify_texts_or_reports_failure(self):
        with mock.patch("core.daily_reports.notify", return_value="text") as n:
            self.post(notify="1")
            self.assertTrue(n.called)
        with mock.patch("core.daily_reports.notify", side_effect=daily_reports.ReportError("No phone.")):
            r = self.post(notify="1", summary="Again.", follow=False)
        self.assertEqual(DailyReport.objects.get().summary, "Again.")

    def test_notify_without_contact_info_raises(self):
        self.post()
        with self.assertRaises(daily_reports.ReportError):
            daily_reports.notify(DailyReport.objects.get())
