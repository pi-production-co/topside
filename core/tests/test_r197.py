import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone as tz

from .. import pricebook_import as pb
from .. import sales_report
from ..models import Employee, PriceBookItem, SubDocument, Subcontractor
from .common import PhotoBase


class R197Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r197boss", "b@x.com", "pw")
        self.client.force_login(self.boss)


class SubDocTests(R197Base):
    def make(self, kind="w9", expires=None, name="w9.pdf"):
        sub = Subcontractor.objects.first() or Subcontractor.objects.create(company="Ace Gutters")
        return SubDocument.objects.create(subcontractor=sub, kind=kind, expires_on=expires, file=SimpleUploadedFile(name, b"%PDF-1.4 test"))

    def test_w9_sets_flag_and_insurance_sets_expiry(self):
        sub = Subcontractor.objects.create(company="Ace Gutters")
        d = tz.localdate() + timedelta(days=200)
        SubDocument.objects.create(subcontractor=sub, kind="w9", file=SimpleUploadedFile("w.pdf", b"x"))
        SubDocument.objects.create(subcontractor=sub, kind="insurance", expires_on=d, file=SimpleUploadedFile("c.pdf", b"x"))
        sub.refresh_from_db()
        self.assertTrue(sub.w9_on_file)
        self.assertEqual(sub.coi_expires_on, d)

    def test_older_certificate_does_not_shorten_expiry(self):
        sub = Subcontractor.objects.create(company="Ace Gutters")
        late, early = tz.localdate() + timedelta(days=300), tz.localdate() + timedelta(days=30)
        for d in (late, early):
            SubDocument.objects.create(subcontractor=sub, kind="insurance", expires_on=d, file=SimpleUploadedFile("c.pdf", b"x"))
        sub.refresh_from_db()
        self.assertEqual(sub.coi_expires_on, late)

    def test_sub_page_has_documents_section(self):
        sub = Subcontractor.objects.create(company="Ace Gutters")
        r = self.client.get(reverse("admin:core_subcontractor_change", args=[sub.pk]))
        self.assertContains(r, "Documents (W-9")

    def test_validator_rejects_odd_types(self):
        from django.core.exceptions import ValidationError
        from ..models import _check_sub_doc
        _check_sub_doc(SimpleUploadedFile("a.pdf", b"x"))
        with self.assertRaises(ValidationError):
            _check_sub_doc(SimpleUploadedFile("a.exe", b"x"))

    def test_files_locked_to_people_who_see_subs(self):
        doc = self.make()
        url = "/media/" + doc.file.name
        self.assertNotEqual(self.client.get(url).status_code, 404)
        crew = get_user_model().objects.create_user("crewx", "c@x.com", "pw", is_staff=True)
        self.client.force_login(crew)
        self.assertEqual(self.client.get(url).status_code, 404)


class PmReportTests(R197Base):
    def test_group_by_pm(self):
        pm = Employee.objects.create(name="Pam Manager", role="pm")
        self.job1.project_manager = pm
        self.job1.save()
        rep = sales_report.build(group="pm")
        labels = {r["label"] for r in rep["rows"]}
        self.assertIn("Pam Manager", labels)
        self.assertEqual(sales_report.build(group="pm", pm_id=pm.pk)["group_label"], "Project manager")

    def test_page_and_csv_accept_pm(self):
        pm = Employee.objects.create(name="Pam Manager", role="pm")
        self.job1.project_manager = pm
        self.job1.save()
        r = self.client.get(reverse("sales_report"), {"group": "pm", "pm": pm.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Project manager")
        self.assertEqual(self.client.get(reverse("sales_report_csv"), {"group": "pm"}).status_code, 200)


class PriceBookImportTests(R197Base):
    CSV = ("Item,Type,UOM,Our cost,Sell price\n"
           "GAF Timberline HDZ,Shingles,Bundle,$38.50,52\n"
           "Ridge vent,Ventilation,Each,9.25,15\n"
           "Mystery thing,Gizmos,box of 6,1,2\n"
           ",Other,Each,1,1\n"
           "Bad price,Other,Each,abc,1\n")

    def plan(self, text):
        return pb.make_plan(pb.parse(io.StringIO(text, newline="")))

    def test_plan_new_and_errors(self):
        plan = self.plan(self.CSV)
        self.assertEqual(pb.counts(plan), {"new": 3, "update": 0, "same": 0, "error": 2})
        gaf = plan[0]
        self.assertEqual((gaf["category"], gaf["unit"], gaf["cost"], gaf["price"]), ("shingle", "bundle", 3850, 5200))
        self.assertTrue(plan[2]["warn"])

    def test_update_only_present_columns_and_same(self):
        PriceBookItem.objects.create(name="Ridge Vent", category="ventilation", unit="ea", cost_cents=900, price_cents=1500)
        plan = self.plan("name,price\nridge vent,16\n")
        self.assertEqual(plan[0]["action"], "update")
        self.assertEqual(plan[0]["changes"], ["price"])
        pb.apply(plan)
        it = PriceBookItem.objects.get(name="Ridge Vent")
        self.assertEqual((it.cost_cents, it.price_cents), (900, 1600))
        self.assertEqual(self.plan("name,price\nridge vent,16\n")[0]["action"], "same")

    def test_repeated_name_last_wins(self):
        plan = self.plan("name,price\nTape,5\ntape,6\n")
        self.assertEqual([r["action"] for r in plan], ["error", "new"])

    def test_no_name_column(self):
        with self.assertRaises(pb.FileError):
            pb.parse(io.StringIO("sku,price\n1,2\n", newline=""))

    def test_page_flow(self):
        r = self.client.get(reverse("pricebook_import"))
        self.assertContains(r, "Import price book")
        self.assertContains(self.client.get(reverse("pricebook_import"), {"sample": 1}), "Timberline")
        r = self.client.post(reverse("pricebook_import"), {"sheet": SimpleUploadedFile("p.csv", self.CSV.encode())})
        self.assertContains(r, "pb-apply")
        self.assertEqual(PriceBookItem.objects.filter(name="Ridge vent").count(), 0)      # nothing yet
        r = self.client.post(reverse("pricebook_import"), {"do": "import"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PriceBookItem.objects.filter(name="Ridge vent").exists())

    def test_needs_permission(self):
        crew = get_user_model().objects.create_user("crewy", "c@x.com", "pw", is_staff=True)
        self.client.force_login(crew)
        self.assertEqual(self.client.get(reverse("pricebook_import")).status_code, 403)


class NewCustomerEstimateTests(R197Base):
    def test_button_for_customer_without_jobs(self):
        from ..models import Contact
        c = Contact.objects.create(name="Brand New Customer")
        r = self.client.get(reverse("customer_page", args=[c.pk]))
        self.assertContains(r, 'id="cp-new-estimate"')
        self.assertContains(r, "then=estimate")

    def _add_response(self, query, post):
        from django.contrib import admin
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory
        from ..models import Contact, Job, Property, StageDefinition
        c = Contact.objects.create(name="Brand New Customer")
        site = Property.objects.create(contact=c, address="1 Main St", city="NLR", state="AR", zip_code="72114")
        job = Job.objects.create(primary_contact=c, site=site, stage=StageDefinition.objects.first())
        req = RequestFactory().post(reverse("admin:core_job_add") + query, post)
        req.user = self.boss
        req.session = {}
        req._messages = FallbackStorage(req)
        return job, admin.site._registry[Job].response_add(req, job)

    def test_saving_the_job_carries_on_to_estimate(self):
        job, r = self._add_response("?then=estimate", {"_save": "Save"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], f"{reverse('admin:core_estimate_add')}?job={job.pk}&version=1")

    def test_normal_job_save_is_unchanged(self):
        job, r = self._add_response("", {"_save": "Save"})
        self.assertNotIn(reverse("admin:core_estimate_add"), r["Location"])


class OnMyWayTests(R197Base):
    def setUp(self):
        super().setUp()
        from datetime import datetime, time
        from .. import sms
        from ..models import Employee, ScheduleEntry
        self.sent = []
        self._send, sms.send = sms.send, lambda to, body: self.sent.append((to, body)) or "SM1"
        self._conf, sms.configured = sms.configured, lambda: True
        self.addCleanup(lambda: setattr(sms, "send", self._send))
        self.addCleanup(lambda: setattr(sms, "configured", self._conf))
        self.lead = Employee.objects.create(name="Dale Lead", role="crew_lead")
        now = tz.now()
        self.visit = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=now, ends_at=now + timedelta(hours=6))
        self.visit.employees.add(self.lead)
        c = self.job1.primary_contact
        c.phone, c.sms_consent_at, c.sms_opt_out = "5015550123", now, False
        c.save()
        self.contact = c

    def test_sends_once_and_logs(self):
        from .. import on_my_way
        row = on_my_way.send(self.lead, self.visit.pk, 20)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("about 20 minutes", self.sent[0][1])
        self.assertIn("Dale", self.sent[0][1])
        self.assertTrue(self.contact.communications.filter(channel="sms", direction="out").exists())
        with self.assertRaises(on_my_way.OnMyWayError):
            on_my_way.send(self.lead, self.visit.pk, 20)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(on_my_way.status(self.visit)["sent_at"], row.created_at)

    def test_just_heading_there_has_no_minutes(self):
        from .. import on_my_way
        on_my_way.send(self.lead, self.visit.pk, 0)
        self.assertNotIn("minutes", self.sent[0][1])

    def test_blocked_cases(self):
        from .. import on_my_way
        from ..models import Employee
        other = Employee.objects.create(name="Not Mine", role="laborer")
        with self.assertRaises(on_my_way.OnMyWayError):
            on_my_way.send(other, self.visit.pk, 10)                    # not their visit
        with self.assertRaises(on_my_way.OnMyWayError):
            on_my_way.send(self.lead, self.visit.pk, 7)                 # not one of the offered choices
        self.contact.sms_opt_out = True
        self.contact.save()
        with self.assertRaises(on_my_way.OnMyWayError):
            on_my_way.send(self.lead, self.visit.pk, 10)
        self.assertEqual(self.sent, [])
        self.assertIn("asked not to get texts", on_my_way.status(self.visit)["why"])

    def test_delivery_and_old_visits_are_skipped(self):
        from .. import on_my_way
        self.visit.kind = "delivery"
        self.visit.save()
        self.assertTrue(on_my_way.status(self.visit)["why"])

    def test_field_page_shows_button_and_endpoint_works(self):
        import json
        self.lead.user = get_user_model().objects.create_user("lead1", "l@x.com", "pw", is_staff=True)
        self.lead.save()
        self.client.force_login(self.lead.user)
        page = self.client.get(reverse("field_mode"))
        self.assertContains(page, "fm-omwbtn")
        r = self.client.post(reverse("myday_on_my_way"), json.dumps({"visit": self.visit.pk, "minutes": 30}), content_type="application/json")
        self.assertEqual(r.json()["ok"], True)
        self.assertContains(self.client.get(reverse("field_mode")), "texted at")
        r = self.client.post(reverse("myday_on_my_way"), json.dumps({"visit": self.visit.pk, "minutes": 30}), content_type="application/json")
        self.assertEqual(r.json()["ok"], False)


class CrewNoteOnMyDayTests(R197Base):
    def setUp(self):
        super().setUp()
        from ..models import Employee, ScheduleEntry
        self.lead = Employee.objects.create(name="Dale Lead", role="crew_lead")
        self.lead.user = get_user_model().objects.create_user("lead2", "l2@x.com", "pw", is_staff=True)
        self.lead.save()
        now = tz.now()
        self.est = ScheduleEntry.objects.create(job=self.job1, kind="estimate", starts_at=now, ends_at=now + timedelta(hours=1))
        self.est.employees.add(self.lead)
        self.other = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=now + timedelta(hours=2), ends_at=now + timedelta(hours=8))
        self.other.employees.add(self.lead)
        self.client.force_login(self.lead.user)

    def post(self, **data):
        import json
        return self.client.post(reverse("myday_note"), json.dumps(data), content_type="application/json")

    def test_my_day_shows_note_button_and_dictation_settings(self):
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "cn-open")
        self.assertContains(r, 'id="cn-cfg"')
        self.assertContains(r, f'data-cn-visit="{self.est.pk}"')
        self.assertNotContains(r, "Needs: note_cfg")                 # a multi-line {# #} comment once printed itself onto the page
        self.assertNotContains(r, 'data-cn-visit="..">')
        self.assertContains(r, 'data-cn-visit="')

    def test_field_page_does_not_print_template_comments(self):
        r = self.client.get(reverse("field_mode"))
        self.assertNotContains(r, "Needs: note_cfg")

    def test_note_lands_on_the_chosen_estimate_visit_and_shows_back(self):
        from ..models import Note
        r = self.post(job=self.job1.pk, visit=self.est.pk, body="Customer wants metal option")
        self.assertTrue(r.json()["ok"])
        n = Note.objects.get(body="Customer wants metal option")
        self.assertEqual(n.visit_id, self.est.pk)                      # not the install visit that is also today
        self.assertEqual(n.author, self.lead.user)
        self.assertContains(self.client.get(reverse("myday")), "Customer wants metal option")

    def test_someone_elses_visit_is_not_stamped(self):
        from ..models import Employee, Note
        other = Employee.objects.create(name="Else", role="laborer")
        self.est.employees.set([other])
        self.post(job=self.job1.pk, visit=self.est.pk, body="x note")
        self.assertNotEqual(Note.objects.get(body="x note").visit_id, self.est.pk)

    def test_read_only_view_has_no_note_button(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("myday"), {"as": self.lead.pk})
        self.assertNotContains(r, "cn-open")


class LockSqlTests(PhotoBase):
    """Postgres refuses FOR UPDATE across a nullable join; `of=("self",)` keeps the lock on the one row. SQLite hides the mistake,
    so check the generated SQL's lock clause instead."""

    def test_correction_lock_is_limited_to_its_own_row(self):
        from core.models import TimeCorrection
        qs = TimeCorrection.objects.select_for_update(of=("self",)).select_related("employee", "time_entry", "job")
        self.assertEqual(qs.query.select_for_update_of, ("self",))
        import inspect
        from core import corrections, on_my_way, reminders, job_merge
        for mod in (corrections, on_my_way, reminders, job_merge):
            self.assertIn('select_for_update(of=("self",))', inspect.getsource(mod), mod.__name__)


class OldMacCsvTests(PhotoBase):
    """A spreadsheet saved as 'CSV (Macintosh)' ends lines with a bare carriage return; it used to crash the reader."""

    def test_trial_balance_with_old_mac_line_endings(self):
        from core import opening
        text = "Account,Debit,Credit\rChecking,1000.00,\rLoan,,1000.00\r"
        rows = opening.parse(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(opening.parse(text.replace("\r", "\n"))), 2)


class TemplateCommentTests(PhotoBase):
    """Django's {# #} comment works on one line only; a longer one prints itself onto the page. Use {% comment %} for those."""

    def test_no_template_has_a_multiline_hash_comment(self):
        import re
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "templates"
        bad = []
        for f in root.rglob("*.html"):
            text = f.read_text(encoding="utf-8")
            for m in re.finditer(r"\{#((?:(?!#\}).)*)#\}", text, re.S):
                if "\n" in m.group(1):
                    bad.append(f"{f.relative_to(root)} line {text[:m.start()].count(chr(10)) + 1}")
        self.assertEqual(bad, [])
