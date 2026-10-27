"""Tests: roof pins (core/roof_pins.py, core/roof_pin_views.py)."""
import io
import json
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from .. import roof_pins as rp
from ..models import Employee, JobFile, RoofPin, RoofPlan, ScheduleEntry
from .common import DashboardBase


def png(color=(200, 200, 200), size=(40, 30)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return SimpleUploadedFile("roof.png", out.getvalue(), content_type="image/png")


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", name="Mall", address="9 Plaza")
        self.plan = rp.create_plan(self.j, self.boss, "North roof", upload=png())

    def pin(self, **kw):
        return rp.add_pin(self.plan, self.boss, kw.pop("x", 0.5), kw.pop("y", 0.5), **kw)


class RulesTests(Base):
    def test_plan_made_from_upload_and_from_job_photo(self):
        self.assertTrue(self.plan.image.name.endswith(".jpg"))
        photo = JobFile.objects.create(job=self.j, kind="photo", file=png().__class__("p.png", png().read(), "image/png"))
        p2 = rp.create_plan(self.j, self.boss, "", photo_id=photo.pk)
        self.assertEqual(p2.name, "Roof 2")
        with self.assertRaises(rp.PinError):
            rp.create_plan(self.j, self.boss, "x")
        with self.assertRaises(rp.PinError):
            rp.create_plan(self.j, self.boss, "x", upload=SimpleUploadedFile("a.png", b"not an image"))

    def test_numbers_count_up_and_are_never_reused(self):
        a, b = self.pin(), self.pin()
        self.assertEqual((a.number, b.number), (1, 2))
        a.delete()
        self.assertEqual(self.pin().number, 3)

    def test_validation(self):
        for bad in (dict(x=-0.1), dict(x=1.2), dict(y="abc"), dict(kind="nope"), dict(note="x" * 1001)):
            with self.assertRaises(rp.PinError, msg=str(bad)):
                self.pin(**bad)
        self.assertEqual(RoofPin.objects.count(), 0)

    def test_gps_kept_only_when_complete(self):
        self.assertEqual((self.pin(lat="34.7", lng="-92.2", accuracy="8").accuracy_m), 8.0)
        p = self.pin(lat="34.7")
        self.assertIsNone(p.latitude)
        self.assertIsNone(self.pin(lat="99", lng="0").latitude)

    def test_photo_becomes_a_job_photo_with_the_gps(self):
        p = self.pin(kind="flashing", lat="34.7", lng="-92.2", upload=png((10, 10, 10)))
        self.assertIsNotNone(p.photo)
        self.assertEqual((p.photo.job_id, p.photo.kind), (self.j.pk, "photo"))
        self.assertIn("flashing", p.photo.tags)
        self.assertAlmostEqual(p.photo.latitude, 34.7)

    def test_bad_photo_leaves_no_pin(self):
        with self.assertRaises(rp.PinError):
            self.pin(upload=SimpleUploadedFile("a.png", b"junk"))
        self.assertEqual(RoofPin.objects.count(), 0)

    def test_fixed_and_reopen_and_move(self):
        p = self.pin()
        rp.set_fixed(p, self.boss, True)
        self.assertEqual((p.status, p.fixed_by), ("fixed", self.boss))
        rp.set_fixed(p, self.boss, False)
        self.assertEqual((p.status, p.fixed_at), ("open", None))
        rp.update_pin(p, x=0.1, y=0.9, note="moved")
        p.refresh_from_db()
        self.assertEqual((p.x, p.y, p.note), (0.1, 0.9, "moved"))

    def test_counts(self):
        a = self.pin()
        self.pin()
        rp.set_fixed(a, self.boss, True)
        self.assertEqual(rp.counts(self.j), {"plans": 1, "open": 1, "fixed": 1})

    def test_limits(self):
        for _ in range(rp.MAX_PINS_PER_PLAN):
            RoofPin.objects.create(plan=self.plan, number=RoofPin.objects.count() + 1, x=0, y=0)
        with self.assertRaises(rp.PinError):
            self.pin()


class ViewTests(Base):
    def test_page_shows_the_plan_and_pins(self):
        self.pin(note="Leak at the drain")
        r = self.client.get(reverse("roof_pins", args=[self.j.pk]))
        self.assertContains(r, 'id="roof-config"')
        self.assertContains(r, "Leak at the drain")
        self.assertContains(r, "North roof")

    def test_page_with_no_plan_offers_to_add(self):
        RoofPlan.objects.all().delete()
        self.assertContains(self.client.get(reverse("roof_pins", args=[self.j.pk])), 'id="rp-none"')

    def test_add_plan_through_the_form(self):
        r = self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"name": "South", "image": png()})
        self.assertEqual(RoofPlan.objects.count(), 2)
        self.assertIn("plan=", r["Location"])
        self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"name": "Bad"})
        self.assertEqual(RoofPlan.objects.count(), 2)

    def test_add_update_fix_remove_over_the_wire(self):
        r = self.client.post(reverse("roof_pin_add"), {"plan": self.plan.pk, "x": "0.25", "y": "0.75", "kind": "drain", "note": "ponding", "lat": "34.7", "lng": "-92.2", "accuracy": "5"})
        d = r.json()
        self.assertTrue(d["ok"])
        pid = d["pin"]["id"]
        self.assertEqual(d["pin"]["kind_label"], "Drain or ponding water")
        r = self.client.post(reverse("roof_pin_update", args=[pid]), {"fixed": "1"})
        self.assertEqual(r.json()["pin"]["status"], "fixed")
        r = self.client.post(reverse("roof_pin_update", args=[pid]), {"note": "dry now", "kind": "leak"})
        self.assertEqual(r.json()["pin"]["note"], "dry now")
        r = self.client.post(reverse("roof_pin_update", args=[pid]), {"x": "0.1", "y": "0.2"})
        self.assertEqual((r.json()["pin"]["x"], r.json()["pin"]["y"]), (0.1, 0.2))
        self.assertTrue(self.client.post(reverse("roof_pin_remove", args=[pid])).json()["ok"])
        self.assertEqual(RoofPin.objects.count(), 0)

    def test_bad_input_is_an_error_not_a_crash(self):
        r = self.client.post(reverse("roof_pin_add"), {"plan": self.plan.pk, "x": "5", "y": "0.5"})
        self.assertEqual((r.status_code, r.json()["ok"]), (400, False))
        self.assertEqual(self.client.post(reverse("roof_pin_add"), {"plan": "999", "x": "0.5", "y": "0.5"}).status_code, 404)

    def test_overview_and_gallery_link_to_pins(self):
        self.pin()
        self.assertContains(self.client.get(reverse("job_overview", args=[self.j.pk])), 'id="jo-roof"')
        self.assertContains(self.client.get(reverse("job_photos", args=[self.j.pk])), 'id="ph-roof"')

    def test_delete_plan_needs_permission_and_removes_file(self):
        u = self.limited_user("view_jobfile", "add_jobfile", "view_job")
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("roof_plan_delete", args=[self.plan.pk])).status_code, 403)
        self.client.force_login(self.boss)
        self.client.post(reverse("roof_plan_delete", args=[self.plan.pk]))
        self.assertEqual(RoofPlan.objects.count(), 0)


class PermissionTests(Base):
    def test_viewer_cannot_add_or_change(self):
        p = self.pin()
        u = self.limited_user("view_jobfile", "view_job")
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("roof_pins", args=[self.j.pk])), "North roof")
        self.assertEqual(self.client.post(reverse("roof_pin_add"), {"plan": self.plan.pk, "x": "0.5", "y": "0.5"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("roof_pin_update", args=[p.pk]), {"fixed": "1"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"name": "x", "image": png()}).status_code, 403)

    def test_stranger_sees_nothing(self):
        self.client.force_login(self.limited_user("view_contact"))
        self.assertEqual(self.client.get(reverse("roof_pins", args=[self.j.pk])).status_code, 403)

    def test_remove_window_for_the_person_who_dropped_it(self):
        p = self.pin()
        u = self.limited_user("view_jobfile", "add_jobfile", "view_job")
        p.created_by = u
        p.save()
        self.assertTrue(rp.can_remove(u, p))
        RoofPin.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(days=2))
        p.refresh_from_db()
        self.assertFalse(rp.can_remove(u, p))
        self.assertTrue(rp.can_remove(self.boss, p))


class CrewTests(Base):
    def test_crew_on_the_job_can_pin_and_fix_but_others_cannot(self):
        from django.contrib.auth.models import User
        crew_user = User.objects.create_user("crewy", password="x")
        emp = Employee.objects.create(name="Crew Y", role="crew", user=crew_user)
        start = timezone.now() + timedelta(hours=2)
        visit = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=start, ends_at=start + timedelta(hours=4))
        visit.employees.add(emp)
        outsider = User.objects.create_user("other", password="x")
        Employee.objects.create(name="Other", role="crew", user=outsider)
        self.client.force_login(crew_user)
        self.assertEqual(self.client.get(reverse("roof_pins", args=[self.j.pk])).status_code, 200)
        d = self.client.post(reverse("roof_pin_add"), {"plan": self.plan.pk, "x": "0.4", "y": "0.4", "kind": "leak"}).json()
        self.assertTrue(d["ok"])
        r = self.client.post(reverse("roof_pin_update", args=[d["pin"]["id"]]), {"fixed": "1"})
        self.assertEqual(r.json()["pin"]["status"], "fixed")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("roof_pins", args=[self.j.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("roof_pin_add"), {"plan": self.plan.pk, "x": "0.4", "y": "0.4"}).status_code, 403)
