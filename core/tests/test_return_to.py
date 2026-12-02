"""Tests: after Save or Delete, a record form goes back to the page it was opened from (r390, core/return_to.py)."""
from datetime import timedelta

from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from .. import return_to
from ..models import Contact, ScheduleEntry
from .common import EstimateBase


def form_data(response):
    """What the form would send back unchanged: the main form's values and each inline's management numbers."""
    ctx = response.context
    form = ctx["adminform"].form
    data = {}
    for name, field in form.fields.items():
        value = form[name].value()
        if value is None or value is False:
            continue
        if hasattr(field.widget, "widgets"):                    # a date and a time box: name_0, name_1
            value = timezone.localtime(value) if hasattr(value, "tzinfo") and value.tzinfo else value
            for i, part in enumerate(field.widget.decompress(value)):
                if part is not None:
                    data[f"{name}_{i}"] = part.strftime("%Y-%m-%d") if i == 0 and hasattr(part, "strftime") else (part.strftime("%H:%M") if hasattr(part, "strftime") else part)
        elif isinstance(value, (list, tuple)):
            data[name] = [str(v) for v in value]
        else:
            data[name] = field.widget.format_value(value) if hasattr(field.widget, "format_value") and not isinstance(value, str) else value
    for inline in ctx["inline_admin_formsets"]:
        fs = inline.formset
        data.update({f"{fs.prefix}-TOTAL_FORMS": "0", f"{fs.prefix}-INITIAL_FORMS": "0", f"{fs.prefix}-MIN_NUM_FORMS": "0", f"{fs.prefix}-MAX_NUM_FORMS": "1000"})
    return data


class Cleaning(SimpleTestCase):
    def req(self, **meta):
        return RequestFactory().get("/app/core/contact/1/change/", **meta)

    def test_only_pages_of_this_site_are_followed(self):
        r = self.req()
        self.assertEqual(return_to.clean(r, "/app/jobs/1/overview/"), "/app/jobs/1/overview/")
        self.assertEqual(return_to.clean(r, "http://testserver/app/schedule/?days=14"), "/app/schedule/?days=14")
        self.assertEqual(return_to.clean(r, "https://evil.example/app/"), "")
        self.assertEqual(return_to.clean(r, "//evil.example/app/"), "")
        self.assertEqual(return_to.clean(r, "javascript:alert(1)"), "")

    def test_never_the_form_itself_or_sign_in(self):
        r = self.req()
        self.assertEqual(return_to.clean(r, "/app/core/contact/1/change/"), "")
        self.assertEqual(return_to.clean(r, reverse("admin:login")), "")

    def test_next_wins_over_the_referer(self):
        r = RequestFactory().get("/app/core/contact/1/change/?next=/app/visits/", HTTP_REFERER="http://testserver/app/")
        self.assertEqual(return_to.remembered(r), "/app/visits/")


class SaveGoesBack(EstimateBase):
    def setUp(self):
        super().setUp()
        start = timezone.now().replace(microsecond=0) + timedelta(days=2)
        self.visit = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=start, ends_at=start + timedelta(hours=6))
        self.job_page = reverse("job_overview", args=[self.job.pk])

    def open(self, url, came_from):
        r = self.client.get(url, HTTP_REFERER=f"http://testserver{came_from}")
        self.assertEqual(r.status_code, 200)
        return r

    def test_editing_a_visit_from_the_job_page_goes_back_to_the_job_page(self):
        url = reverse("admin:core_scheduleentry_change", args=[self.visit.pk])
        r = self.open(url, self.job_page)
        self.assertContains(r, f'name="_return_to" value="{self.job_page}"')
        data = {**form_data(r), "_return_to": self.job_page, "_save": "Save"}
        resp = self.client.post(url, data)
        self.assertRedirects(resp, self.job_page, fetch_redirect_response=False)

    def test_a_form_with_a_mistake_still_remembers_where_to_go(self):
        url = reverse("admin:core_scheduleentry_change", args=[self.visit.pk])
        r = self.open(url, self.job_page)
        data = {**form_data(r), "_return_to": self.job_page, "_save": "Save", "starts_at_0": ""}
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'name="_return_to" value="{self.job_page}"')

    def test_save_and_continue_keeps_the_page_for_later(self):
        url = reverse("admin:core_contact_change", args=[self.contact.pk])
        came_from = reverse("customer_page", args=[self.contact.pk])
        r = self.open(url, came_from)
        resp = self.client.post(url, {**form_data(r), "_return_to": came_from, "_continue": "1"})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("next=", resp["Location"])
        r2 = self.client.get(resp["Location"])
        self.assertContains(r2, f'name="_return_to" value="{came_from}"')

    def test_with_nowhere_to_go_back_to_it_is_the_list_as_before(self):
        url = reverse("admin:core_scheduleentry_change", args=[self.visit.pk])
        r = self.client.get(url)
        self.assertNotContains(r, 'name="_return_to"')
        resp = self.client.post(url, {**form_data(r), "_save": "Save"})
        self.assertRedirects(resp, reverse("admin:core_scheduleentry_changelist"), fetch_redirect_response=False)

    def test_a_record_with_its_own_rule_keeps_it(self):
        """A contact goes to its customer page after Save (an older rule), wherever the form was opened from."""
        url = reverse("admin:core_contact_change", args=[self.contact.pk])
        r = self.open(url, reverse("admin:core_contact_changelist"))
        resp = self.client.post(url, {**form_data(r), "_return_to": reverse("admin:core_contact_changelist"), "_save": "Save"})
        self.assertRedirects(resp, reverse("customer_page", args=[self.contact.pk]), fetch_redirect_response=False)

    def test_booked_from_a_pick_a_job_page_goes_to_the_job(self):
        add = reverse("admin:core_scheduleentry_add") + f"?job={self.job.pk}"
        picker = reverse("visit_pick_job")
        r = self.open(add, picker)
        start = timezone.localtime(timezone.now() + timedelta(days=3))
        data = {**form_data(r), "job": str(self.job.pk), "kind": "inspection", "status": "planned",
                "starts_at_0": start.strftime("%Y-%m-%d"), "starts_at_1": "09:00", "ends_at_0": start.strftime("%Y-%m-%d"), "ends_at_1": "10:00",
                "_return_to": picker, "_save": "Save"}
        resp = self.client.post(add, data)
        self.assertRedirects(resp, self.job_page, fetch_redirect_response=False)

    def test_the_schedule_board_keeps_its_own_way_back(self):
        add = reverse("admin:core_scheduleentry_add") + "?from_board=1&board_start=2026-11-30&board_days=7&board_mode=people"
        r = self.open(add, self.job_page)
        start = timezone.localtime(timezone.now() + timedelta(days=3))
        data = {**form_data(r), "job": str(self.job.pk), "kind": "inspection", "status": "planned",
                "starts_at_0": start.strftime("%Y-%m-%d"), "starts_at_1": "09:00", "ends_at_0": start.strftime("%Y-%m-%d"), "ends_at_1": "10:00",
                "_return_to": self.job_page, "_save": "Save"}
        resp = self.client.post(add, data)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(reverse("schedule_board")), resp["Location"])


class DeleteGoesBack(EstimateBase):
    def test_delete_from_a_form_opened_on_the_customer_page_returns_there(self):
        other = Contact.objects.create(name="Spare Person")
        came_from = reverse("customer_directory")
        change = reverse("admin:core_contact_change", args=[other.pk])
        r = self.client.get(change, HTTP_REFERER=f"http://testserver{came_from}")
        self.assertContains(r, "next=%2Fapp%2F")              # the Delete button carries the page along
        delete = reverse("admin:core_contact_delete", args=[other.pk]) + "?next=" + came_from
        self.assertEqual(self.client.get(delete).status_code, 200)
        resp = self.client.post(delete, {"post": "yes"})
        self.assertRedirects(resp, came_from, fetch_redirect_response=False)
        self.assertFalse(Contact.objects.filter(pk=other.pk).exists())

    def test_never_back_to_the_page_of_the_record_just_deleted(self):
        other = Contact.objects.create(name="Spare Person")
        own = reverse("admin:core_contact_change", args=[other.pk])
        delete = reverse("admin:core_contact_delete", args=[other.pk]) + "?next=" + own
        resp = self.client.post(delete, {"post": "yes"})
        self.assertRedirects(resp, reverse("admin:core_contact_changelist"), fetch_redirect_response=False)
