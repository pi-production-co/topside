"""Tests: job checklists (templates, ticking, photos, the stage hold, pages)."""
# ruff: noqa
import json

from django.core.exceptions import ValidationError
from django.urls import reverse

from .. import checklists as cl
from .. import pipeline
from ..models import ChecklistTemplate, ChecklistTemplateItem, JobChecklist, JobChecklistItem
from .common import PhotoBase, upload_of


class ChecklistBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.tpl = ChecklistTemplate.objects.create(name="Roof inspection", must_finish_before=self.s["complete"])
        for n, (text, photo) in enumerate([("Check flashing", True), ("Check shingles", False), ("Check gutters", False)]):
            ChecklistTemplateItem.objects.create(template=self.tpl, text=text, needs_photo=photo, sort_order=n)

    def started(self, user=None):
        return cl.add_from_template(self.job1, self.tpl, user or self.al_user)

    def tick_all(self, c):
        for i in c.items.all():
            if i.needs_photo and not i.photo_id:
                cl.attach_photo(i, self.al_user, upload_of())
            cl.tick(i, True, self.al_user)


class RulesTests(ChecklistBase):
    def test_adding_copies_the_template_so_later_edits_do_not_change_the_job(self):
        c = self.started()
        self.assertEqual([i.text for i in c.items.all()], ["Check flashing", "Check shingles", "Check gutters"])
        self.assertEqual(c.must_finish_before, self.s["complete"])
        self.tpl.items.first().delete()
        self.tpl.name = "Renamed"
        self.tpl.save()
        c.refresh_from_db()
        self.assertEqual(c.items.count(), 3)
        self.assertEqual(c.name, "Roof inspection")

    def test_a_template_with_no_items_or_switched_off_cannot_be_added(self):
        empty = ChecklistTemplate.objects.create(name="Empty")
        with self.assertRaises(cl.ChecklistError):
            cl.add_from_template(self.job1, empty)
        self.tpl.active = False
        self.tpl.save()
        with self.assertRaises(cl.ChecklistError):
            cl.add_from_template(self.job1, self.tpl)

    def test_a_photo_required_item_cannot_be_ticked_without_a_photo(self):
        c = self.started()
        item = c.items.get(text="Check flashing")
        with self.assertRaises(cl.ChecklistError):
            cl.tick(item, True, self.al_user)
        item.refresh_from_db()
        self.assertFalse(item.done)
        cl.attach_photo(item, self.al_user, upload_of())
        cl.tick(item, True, self.al_user)
        item.refresh_from_db()
        self.assertTrue(item.done)
        self.assertEqual(item.photo.job, self.job1)                       # it is also one of the job's photos
        self.assertIn("Roof inspection: Check flashing", item.photo.caption)

    def test_ticking_records_who_and_when_and_unticking_clears_it(self):
        c = self.started()
        item = c.items.get(text="Check shingles")
        cl.tick(item, True, self.al_user, note="Two cracked tabs")
        item.refresh_from_db()
        self.assertEqual((item.done_by, item.note), (self.al_user, "Two cracked tabs"))
        self.assertIsNotNone(item.done_at)
        cl.tick(item, False, self.al_user)
        item.refresh_from_db()
        self.assertEqual((item.done, item.done_by, item.done_at), (False, None, None))

    def test_finishing_every_item_completes_the_checklist_and_unticking_reopens_it(self):
        c = self.started()
        self.tick_all(c)
        c.refresh_from_db()
        self.assertIsNotNone(c.completed_at)
        self.assertTrue(cl.progress(c)["complete"])
        cl.tick(c.items.first(), False, self.al_user)
        c.refresh_from_db()
        self.assertIsNone(c.completed_at)


class StageHoldTests(ChecklistBase):
    def test_pipeline_move_is_held_until_the_checklist_is_finished(self):
        c = self.started()
        with self.assertRaises(pipeline.PipelineError) as ctx:
            pipeline.move_job(self.job1, self.s["complete"].pk, self.boss)
        self.assertIn("Roof inspection", str(ctx.exception))
        self.tick_all(c)
        self.job1.refresh_from_db()
        pipeline.move_job(self.job1, self.s["complete"].pk, self.boss)
        self.job1.refresh_from_db()
        self.assertEqual(self.job1.stage, self.s["complete"])

    def test_other_stages_are_not_held(self):
        self.started()
        pipeline.move_job(self.job1, self.s["invoiced"].pk, self.boss)

    def test_editing_the_stage_on_the_job_form_is_held_too(self):
        c = self.started()
        self.job1.stage = self.s["complete"]
        with self.assertRaises(ValidationError):
            self.job1.clean()
        self.tick_all(c)
        self.job1.clean()

    def test_a_checklist_with_no_hold_never_blocks(self):
        self.tpl.must_finish_before = None
        self.tpl.save()
        self.started()
        pipeline.move_job(self.job1, self.s["complete"].pk, self.boss)


class PageTests(ChecklistBase):
    def tick_post(self, client, item, done=True, **extra):
        return client.post(reverse("checklist_tick"), json.dumps({"item": item.pk, "done": done, **extra}), content_type="application/json")

    def test_crew_on_the_job_can_open_tick_and_add_a_photo(self):
        c = self.started()
        self.client.force_login(self.al_user)
        page = self.client.get(reverse("checklist_page", args=[c.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Check flashing")
        self.assertContains(page, "Photo required")
        item = c.items.get(text="Check shingles")
        r = self.tick_post(self.client, item)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["progress"]["done"], 1)
        flash = c.items.get(text="Check flashing")
        self.assertEqual(self.tick_post(self.client, flash).status_code, 400)             # no photo yet
        up = self.client.post(reverse("checklist_photo"), {"item": flash.pk, "photo": upload_of()})
        self.assertEqual(up.status_code, 200)
        self.assertEqual(self.tick_post(self.client, flash).status_code, 200)

    def test_crew_not_on_the_job_cannot_see_or_tick_it(self):
        c = self.started()
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("checklist_page", args=[c.pk])).status_code, 403)
        self.assertEqual(self.tick_post(self.client, c.items.first()).status_code, 403)
        self.assertEqual(self.client.post(reverse("checklist_add", args=[self.job1.pk]), {"template": self.tpl.pk}).status_code, 403)

    def test_crew_can_start_a_checklist_from_my_day_and_it_shows_there(self):
        self.client.force_login(self.al_user)
        r = self.client.post(reverse("checklist_add", args=[self.job1.pk]), {"template": self.tpl.pk, "next": "/admin/myday/"})
        self.assertEqual(r.status_code, 302)
        c = JobChecklist.objects.get(job=self.job1)
        self.assertEqual(r.url, reverse("checklist_page", args=[c.pk]))
        day = self.client.get(reverse("myday"))
        self.assertContains(day, "Roof inspection")
        self.assertContains(day, "0 of 3")

    def test_office_sees_checklists_on_the_job_overview_and_can_add_and_remove(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job1.pk])), "+ Add checklist")
        r = self.client.post(reverse("checklist_add", args=[self.job1.pk]), {"template": self.tpl.pk})
        c = JobChecklist.objects.get(job=self.job1)
        ov = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(ov, "Roof inspection")
        self.assertContains(ov, "holds the job from Complete")
        self.client.post(reverse("checklist_delete", args=[c.pk]))
        self.assertFalse(JobChecklist.objects.filter(pk=c.pk).exists())

    def test_printable_copy_shows_items_who_ticked_and_hides_names_on_request(self):
        c = self.started()
        self.tick_all(c)
        self.client.force_login(self.boss)
        html = self.client.get(reverse("checklist_report", args=[c.pk])).content.decode()
        self.assertIn("Check gutters", html)
        self.assertIn("3 of 3 items done", html)
        self.assertIn("Done by al", html)
        hidden = self.client.get(reverse("checklist_report", args=[c.pk]) + "?who=0").content.decode()
        self.assertNotIn("Done by al", hidden)

    def test_template_setup_page_is_in_the_menu_and_office_may_edit_it(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:core_checklisttemplate_changelist")), "Roof inspection")
        from django.contrib.auth.models import Group
        office = Group.objects.get(name="Role - Office")
        self.assertTrue(office.permissions.filter(codename="change_checklisttemplate").exists())
        self.assertTrue(Group.objects.get(name="Role - Project manager").permissions.filter(codename="add_jobchecklist").exists())


class SectionsAndRequiredTests(ChecklistBase):
    def setUp(self):
        super().setUp()
        t = ChecklistTemplate.objects.create(name="Ops list")
        for n, (text, head, req) in enumerate([("Step One", True, True), ("Must do", False, True), ("Nice to do", False, False), ("Step Two", True, True), ("Also nice", False, False)]):
            ChecklistTemplateItem.objects.create(template=t, text=text, is_heading=head, required=req, sort_order=n)
        self.ops = t

    def test_headings_are_copied_and_not_counted(self):
        c = cl.add_from_template(self.job1, self.ops, self.al_user)
        self.assertEqual(c.items.filter(is_heading=True).count(), 2)
        p = cl.progress(c)
        self.assertEqual((p["done"], p["total"], p["complete"]), (0, 3, False))

    def test_finished_when_every_required_item_is_ticked(self):
        c = cl.add_from_template(self.job1, self.ops, self.al_user)
        p = cl.tick(c.items.get(text="Must do"), True, self.al_user)
        self.assertTrue(p["complete"])
        self.assertEqual((p["done"], p["total"]), (1, 3))
        c.refresh_from_db()
        self.assertIsNotNone(c.completed_at)

    def test_a_list_with_nothing_marked_required_needs_every_item(self):
        t = ChecklistTemplate.objects.create(name="All optional")
        for n in range(2):
            ChecklistTemplateItem.objects.create(template=t, text=f"Item {n}", required=False, sort_order=n)
        c = cl.add_from_template(self.job1, t, self.al_user)
        self.assertFalse(cl.tick(c.items.first(), True, self.al_user)["complete"])
        self.assertTrue(cl.tick(c.items.last(), True, self.al_user)["complete"])

    def test_a_heading_cannot_be_ticked(self):
        c = cl.add_from_template(self.job1, self.ops, self.al_user)
        with self.assertRaises(cl.ChecklistError):
            cl.tick(c.items.get(text="Step One"), True, self.al_user)

    def test_page_and_printout_show_headings(self):
        c = cl.add_from_template(self.job1, self.ops, self.al_user)
        self.client.force_login(self.al_user)
        for name in ("checklist_page", "checklist_report"):
            r = self.client.get(reverse(name, args=[c.pk]))
            self.assertContains(r, "Step Two")

    def test_the_operations_list_is_built_in_without_housecall_wording(self):
        t = ChecklistTemplate.objects.get(name="Operations checklist: Re-roofs and Service")
        texts = [i.text for i in t.items.all()]
        self.assertEqual(sum(i.is_heading for i in t.items.all()), 5)
        self.assertFalse([x for x in texts if "HCP" in x or "Housecall" in x])
        self.assertEqual(t.items.filter(required=True, is_heading=False).count(), 4)
