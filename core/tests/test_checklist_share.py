"""Tests: the customer's link to a checklist, and checklist photos in the photo report."""
# ruff: noqa
from django.urls import reverse

from .. import checklist_share as share
from .. import checklists as cl
from ..models import JobChecklist
from .common import upload_of
from .test_checklists import ChecklistBase


class ShareBase(ChecklistBase):
    def ready(self):
        c = self.started()
        flash = c.items.get(text="Check flashing")
        cl.attach_photo(flash, self.al_user, upload_of())
        cl.tick(flash, True, self.al_user, note="Rusty nail heads, internal only")
        cl.tick(c.items.get(text="Check shingles"), True, self.al_user)
        return c

    def post(self, c, action, user=None):
        self.client.force_login(user or self.boss)
        return self.client.post(reverse("checklist_share", args=[c.pk]), {"action": action}, follow=False)


class OfficeButtonTests(ShareBase):
    def test_no_link_until_it_is_turned_on(self):
        c = self.ready()
        self.assertIsNone(c.share_token)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("checklist_page", args=[c.pk])), "Make a customer link")

    def test_turn_on_new_and_off(self):
        c = self.ready()
        self.post(c, "on")
        c.refresh_from_db()
        first = c.share_token
        self.assertTrue(first and len(first) >= 32)
        self.post(c, "on")                                       # pressing it again keeps the same link
        c.refresh_from_db()
        self.assertEqual(c.share_token, first)
        self.assertContains(self.client.get(reverse("checklist_page", args=[c.pk])), first)
        self.post(c, "new")
        c.refresh_from_db()
        second = c.share_token
        self.assertNotEqual(first, second)
        self.assertEqual(self.client.get(reverse("checklist_public", args=[first])).status_code, 404)
        self.assertEqual(self.client.get(reverse("checklist_public", args=[second])).status_code, 200)
        self.post(c, "off")
        c.refresh_from_db()
        self.assertIsNone(c.share_token)
        self.assertEqual(self.client.get(reverse("checklist_public", args=[second])).status_code, 404)

    def test_each_change_is_written_to_the_job_history(self):
        c = self.ready()
        self.post(c, "on")
        self.post(c, "off")
        from django.contrib.admin.models import LogEntry
        text = " ".join(LogEntry.objects.values_list("change_message", flat=True))
        self.assertIn("Customer link turned on", text)
        self.assertIn("Customer link turned off", text)

    def test_crew_cannot_turn_the_link_on(self):
        c = self.ready()
        r = self.post(c, "on", user=self.al_user)
        self.assertEqual(r.status_code, 403)
        c.refresh_from_db()
        self.assertIsNone(c.share_token)
        self.client.force_login(self.al_user)
        self.assertNotContains(self.client.get(reverse("checklist_page", args=[c.pk])), "Customer link")

    def test_must_be_signed_in_and_a_post(self):
        c = self.ready()
        self.client.logout()
        r = self.client.post(reverse("checklist_share", args=[c.pk]), {"action": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
        c.refresh_from_db()
        self.assertIsNone(c.share_token)


class PublicPageTests(ShareBase):
    def setUp(self):
        super().setUp()
        self.c = self.ready()
        share.turn_on(self.c)
        self.c.refresh_from_db()
        self.client.logout()

    def url(self):
        return reverse("checklist_public", args=[self.c.share_token])

    def test_customer_sees_items_progress_and_photo_without_signing_in(self):
        r = self.client.get(self.url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Check flashing")
        self.assertContains(r, "Check gutters")
        self.assertContains(r, "Not done yet")
        self.assertContains(r, "2 of 3 items done")
        self.assertContains(r, "/photo/")
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn("no-store", r["Cache-Control"])

    def test_staff_names_and_crew_notes_are_never_shown(self):
        r = self.client.get(self.url())
        body = r.content.decode()
        self.assertNotIn("Rusty nail heads", body)
        self.assertNotIn("Done by", body)
        self.assertNotIn("Check flashing</div>\n        <div class=\"sub\">Done by", body)
        full = self.al_user.get_full_name()
        if full:
            self.assertNotIn(full, body)

    def test_finished_line_is_honest_when_optional_items_are_left(self):
        from ..models import JobChecklistItem
        self.assertNotContains(self.client.get(self.url()), "finished")            # a required item is still open
        JobChecklistItem.objects.filter(checklist=self.c, text="Check gutters").update(required=False)
        shingles = self.c.items.get(text="Check shingles")
        cl.tick(shingles, False, self.al_user)
        cl.tick(shingles, True, self.al_user)                                      # re-checks completion
        r = self.client.get(self.url())
        self.assertContains(r, "All required items finished")
        self.assertContains(r, "2 of 3 items done")
        cl.tick(self.c.items.get(text="Check gutters"), True, self.al_user)
        r = self.client.get(self.url())
        self.assertNotContains(r, "All required items finished")
        self.assertContains(r, "Finished")

    def test_unknown_or_oversized_tokens_get_the_not_available_page(self):
        for t in ("nope", "x" * 40):
            r = self.client.get(reverse("checklist_public", args=[t]))
            self.assertEqual(r.status_code, 404)
            self.assertContains(r, "isn't available", status_code=404)
        self.assertEqual(self.client.get("/c/" + "y" * 80 + "/").status_code, 404)

    def test_only_get_is_allowed(self):
        self.assertEqual(self.client.post(self.url()).status_code, 405)

    def test_section_headings_show_without_a_tick_box(self):
        from ..models import JobChecklistItem
        JobChecklistItem.objects.create(checklist=self.c, text="Step One", is_heading=True, sort_order=0)
        r = self.client.get(self.url())
        self.assertContains(r, 'class="sec">Step One')
        self.assertContains(r, "2 of 3 items done")             # headings are not counted

    def test_the_photo_route_serves_only_this_checklists_photos(self):
        item = self.c.items.get(text="Check flashing")
        r = self.client.get(reverse("checklist_public_photo", args=[self.c.share_token, item.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("image/"))
        self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[self.c.share_token, item.pk]) + "?thumb=1").status_code, 200)
        no_photo = self.c.items.get(text="Check gutters")
        self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[self.c.share_token, no_photo.pk])).status_code, 404)
        # an item from a different checklist (even on the same job) is not reachable through this link
        other = self.started()
        other_item = other.items.get(text="Check flashing")
        cl.attach_photo(other_item, self.al_user, upload_of())
        self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[self.c.share_token, other_item.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("checklist_public_photo", args=["wrong-token", item.pk])).status_code, 404)

    def test_a_loose_job_photo_is_not_reachable(self):
        loose = self.make()
        for n in (loose.pk, loose.pk + 1000):
            self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[self.c.share_token, n])).status_code, 404)

    def test_turning_the_link_off_stops_the_photos_too(self):
        item = self.c.items.get(text="Check flashing")
        token = self.c.share_token
        share.turn_off(self.c)
        self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[token, item.pk])).status_code, 404)

    def test_deleting_the_checklist_ends_the_link(self):
        token = self.c.share_token
        self.c.delete()
        self.assertEqual(self.client.get(reverse("checklist_public", args=[token])).status_code, 404)


class PhotoReportTests(ShareBase):
    def test_checklist_photos_are_labelled_with_their_checklist_and_item(self):
        c = self.ready()
        self.make()                                              # an ordinary job photo as well
        self.client.force_login(self.boss)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]))
        self.assertContains(r, "Roof inspection: Check flashing")
        self.assertContains(r, ">Checklist<")
        self.assertContains(r, "Leave out checklist photos")
        self.assertContains(r, "2 photos")
        # the label is not repeated as a second note
        self.assertEqual(r.content.decode().count("Roof inspection: Check flashing"), 1)

    def test_checklist_photos_can_be_left_out(self):
        self.ready()
        self.make()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]) + "?cl=0")
        self.assertNotContains(r, "Roof inspection: Check flashing")
        self.assertContains(r, "1 photo")
        self.assertContains(r, "Include checklist photos")

    def test_report_of_only_checklist_photos_left_out_is_empty(self):
        self.ready()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]) + "?cl=0")
        self.assertEqual(r.status_code, 404)

    def test_no_checklist_button_when_the_job_has_none(self):
        self.make()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]))
        self.assertNotContains(r, "checklist photos")
        self.assertNotContains(r, ">Checklist<")

    def test_toggle_links_keep_a_chosen_set_of_photos(self):
        c = self.ready()
        keep = c.items.get(text="Check flashing").photo
        other = self.make()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]) + f"?ids={keep.pk},{other.pk}&cl=0")
        self.assertContains(r, f"ids={keep.pk},{other.pk}&amp;who=1&amp;cl=1".replace("&amp;", "&"))


class CloudPhotoTests(ShareBase):
    """With photos in the R2 bucket the customer's page is sent to a short-lived private link, only for this checklist's pictures."""

    def test_photo_redirects_to_a_short_lived_link_when_photos_are_in_the_cloud(self):
        from .common import cloud_settings
        with cloud_settings():
            c = self.ready()
            share.turn_on(c)
            c.refresh_from_db()
            self.client.logout()
            item = c.items.get(text="Check flashing")
            r = self.client.get(reverse("checklist_public_photo", args=[c.share_token, item.pk]))
            self.assertEqual(r.status_code, 302)
            self.assertIn("bucket.example/", r["Location"])
            self.assertIn("expire=900", r["Location"])
            self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
            gutters = c.items.get(text="Check gutters")
            self.assertEqual(self.client.get(reverse("checklist_public_photo", args=[c.share_token, gutters.pk])).status_code, 404)
