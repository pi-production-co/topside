"""Shared imports, helper functions, constants and test base classes used by the test modules."""
# ruff: noqa
from datetime import date, datetime, time, timedelta


from django.contrib.auth import get_user_model

import unittest


from django.db import connection as _conn

from django.test import TestCase

from django.urls import reverse

from django.utils import timezone


from .. import directory as dir_

from .. import visit_list as vl

from .. import schedule as sched

from ..models import (
    Contact,
    Crew,
    Employee,
    Job,
    Property,
    ScheduleEntry,
    StageDefinition,
    Subcontractor,
)


MONDAY = date(2026, 10, 5)  # a Monday

def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))

class BoardTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        stage = StageDefinition.objects.create(key="lead", label="Lead")
        contact = Contact.objects.create(name="Pat Customer")
        site = Property.objects.create(contact=contact, address="12 Oak St", city="Little Rock")
        cls.job = Job.objects.create(site=site, primary_contact=contact, stage=stage)
        cls.lead = Employee.objects.create(name="Lee Lead", role="crew_lead")
        cls.a = Employee.objects.create(name="Al Laborer", role="laborer")
        cls.b = Employee.objects.create(name="Bo Laborer", role="laborer")
        cls.rep = Employee.objects.create(name="Sam Sales", role="sales")
        cls.owner = Employee.objects.create(name="Olive Owner", role="owner")
        cls.crew = Crew.objects.create(name="Crew A", lead=cls.lead)
        cls.crew.members.set([cls.a, cls.b])
        cls.sub = Subcontractor.objects.create(company="Roof Pros")

    def visit(self, day, start_h=7, end_h=15, days=0, **kwargs):
        kwargs.setdefault("kind", "install")
        return ScheduleEntry.objects.create(
            job=self.job,
            starts_at=at(day, start_h),
            ends_at=at(day + timedelta(days=days), end_h),
            **kwargs,
        )

    def lane(self, board, label):
        return next(lane for lane in board.lanes if lane.label == label)

# ---------------------------------------------------------------------------
# Drag to reschedule
# ---------------------------------------------------------------------------
import json  # noqa: E402


from django.contrib.auth.models import Permission  # noqa: E402


from .. import moves  # noqa: E402

from ..models import TimeEntry  # noqa: E402

from .. import pipeline as pl  # noqa: E402

from ..models import JobStageHistory, Note  # noqa: E402

class PipelineTestBase(TestCase):
    def setUp(self):
        self.s = {}
        for i, (key, label, applies) in enumerate([
            ("lead", "Lead", "both"), ("claim_filed", "Claim filed", "insurance"), ("estimate", "Estimate", "both"),
            ("contracted", "Contracted", "both"), ("scheduled", "Scheduled", "both"), ("complete", "Complete", "both"),
            ("invoiced", "Invoiced", "both"), ("paid", "Paid", "both"), ("lost", "Lost", "both"),
        ]):
            self.s[key] = StageDefinition.objects.create(key=key, label=label, applies_to=applies, sort_order=i)
        self.rep = Employee.objects.create(name="Sam Sales", role="sales")
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")

    def job(self, stage="lead", name="Pat Customer", address="12 Oak St", job_type="retail", **kw):
        contact, _ = Contact.objects.get_or_create(name=name)
        site, _ = Property.objects.get_or_create(contact=contact, address=address, defaults={"city": "Little Rock"})
        return Job.objects.create(site=site, primary_contact=contact, stage=self.s[stage], job_type=job_type, **kw)

    def col(self, board, key):
        return next(c for c in board.columns if c.stage.key == key)

from decimal import Decimal  # noqa: E402


from django.test import override_settings  # noqa: E402


from .. import customers as cu  # noqa: E402

from ..models import Communication, Invoice, InvoiceLine, MeasurementReport, Payment  # noqa: E402

from io import StringIO  # noqa: E402

from unittest import mock  # noqa: E402

from urllib.error import URLError  # noqa: E402


from django.contrib.messages import get_messages  # noqa: E402

from django.core.management import call_command  # noqa: E402


from .. import geocoding  # noqa: E402


CENSUS_HIT = {"result": {"addressMatches": [{"coordinates": {"x": -92.289600, "y": 34.746500}}]}}

CENSUS_MISS = {"result": {"addressMatches": []}}

class VisitListBase(PipelineTestBase):
    """Shared setup and helpers for the visit list tests."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.crew_a = Crew.objects.create(name="Crew A")
        self.crew_b = Crew.objects.create(name="Crew B")
        self.hayes = self.job("contracted", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.save()
        self.hayes2 = self.job("scheduled", name="Pat Hayes", address="40 Elm Ct")
        self.lee = self.job("scheduled", name="Dana Lee", address="9 Oak St")
        self.n = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)

    def visit(self, job, kind="install", days=1, hours=6, crew=None, **kw):
        s = self.n + timedelta(days=days)
        return ScheduleEntry.objects.create(job=job, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours), assigned_crew=crew, **kw)

    def build(self, **kw):
        return vl.build_visit_list(**kw)

    def names(self, **kw):
        return [c.name for c in self.build(**kw).customers]

# ==========================================================================
# Branding
# ==========================================================================
import shutil

import tempfile


from django.core.exceptions import ValidationError

from django.core.files.uploadedfile import SimpleUploadedFile

from django.test import override_settings


from .. import branding

from ..models import BrandSettings

from ..models import REMINDER_DEFAULT


PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")

# ==========================================================================
# Dashboard
# ==========================================================================
from django.contrib.auth.models import Permission  # noqa: E402


from .. import dashboard as dash  # noqa: E402

from ..models import Note, JobStageHistory  # noqa: E402


TODAY = date(2026, 10, 15)

class DashboardBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def invoice(self, job, cents, status="sent", due=None, paid=0):
        inv = Invoice.objects.create(job=job, status=status, due_date=due)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=cents)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=TODAY)
        return inv

    def limited_user(self, *codenames):
        u = get_user_model().objects.create_user("limited", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
        self.client.force_login(u)
        return u

# ==========================================================================
# Address suggestions (Google Places)
# ==========================================================================
from .. import places  # noqa: E402

# ==========================================================================
# My day (crew page + time clock)
# ==========================================================================
from django.db import IntegrityError  # noqa: E402


from .. import myday  # noqa: E402

from ..models import EmployeePayRate, TimeEntry  # noqa: E402

class MyDayBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.lead = Employee.objects.create(name="Lee Lead", role="crew_lead")
        self.al = Employee.objects.create(name="Al Laborer", role="laborer")
        self.bo = Employee.objects.create(name="Bo Laborer", role="laborer")
        self.cy = Employee.objects.create(name="Cy Other", role="laborer")
        self.crew = Crew.objects.create(name="Crew A", lead=self.lead)
        self.crew.members.set([self.al, self.bo])
        self.other_crew = Crew.objects.create(name="Crew B")
        self.other_crew.members.set([self.cy])
        for e in (self.lead, self.al, self.bo, self.cy):
            EmployeePayRate.objects.create(employee=e, hourly_rate_cents=2500, effective_from=date(2020, 1, 1))
        self.al_user = User.objects.create_user("al", password="pw", is_staff=True)
        self.al.user = self.al_user
        self.al.save()
        self.job1 = self.job("scheduled", name="Hayes", address="12 Oak St")
        self.job2 = self.job("scheduled", name="Lee", address="9 Elm Ct")
        self.n = timezone.localtime().replace(hour=7, minute=0, second=0, microsecond=0)

    def visit(self, job=None, days=0, hours=8, kind="install", crew="crew", named=None, **kw):
        s = self.n + timedelta(days=days)
        e = ScheduleEntry.objects.create(job=job or self.job1, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours),
                                         assigned_crew=self.crew if crew == "crew" else crew, **kw)
        if named:
            e.employees.set(named)
        return e

    def post(self, name, payload, client=None):
        import json as _json
        return (client or self.client).post(reverse(name), _json.dumps(payload), content_type="application/json")

# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
import shutil as _shutil

import sqlite3 as _sqlite3

import tempfile as _tempfile

import zipfile as _zipfile

from pathlib import Path as _Path


from django.test import TransactionTestCase, override_settings


from .. import backup as bk

# ---------------------------------------------------------------------------
# Job photos
# ---------------------------------------------------------------------------
import io as _io


from django.core.files.uploadedfile import SimpleUploadedFile


from .. import photos as ph

from ..models import JobFile

def make_image(size=(400, 300), fmt="JPEG", mode="RGB", exif_orientation=None, color=(200, 30, 30)):
    from PIL import Image

    im = Image.new(mode, size, color if mode == "RGB" else color + (128,))
    buf = _io.BytesIO()
    kw = {}
    if exif_orientation:
        ex = Image.Exif()
        ex[0x0112] = exif_orientation
        kw["exif"] = ex
    im.save(buf, fmt, **kw)
    return buf.getvalue()

def upload_of(data=None, name="p.jpg", ctype="image/jpeg", **kw):
    return SimpleUploadedFile(name, data if data is not None else make_image(**kw), content_type=ctype)

class PhotoBase(MyDayBase):
    def setUp(self):
        super().setUp()
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(MEDIA_ROOT=self.tmp)
        self.ov.enable()
        self.addCleanup(lambda: (self.ov.disable(), _shutil.rmtree(self.tmp, ignore_errors=True)))
        self.visit()
        self.office = self.staffer("office")
        self.sales = self.staffer("sales")
        self.dispatch = self.staffer("dispatcher")
        self.cy_user = get_user_model().objects.create_user("cy", password="pw", is_staff=True)
        self.cy.user = self.cy_user
        self.cy.save()

    def staffer(self, role):
        u = get_user_model().objects.create_user(f"s_{role}", password="pw")
        Employee.objects.create(name=f"S {role}", role=role, user=u)
        return u

    def upload(self, client=None, job=None, **extra):
        data = {"job": (job or self.job1).pk, "photo": upload_of(), **extra}
        return (client or self.client).post(reverse("photo_upload"), data)

    def make(self, user=None, job=None, **kw):
        return ph.save_photo(job or self.job1, user or self.al_user, upload_of(), **kw)

# ---- Cloudflare R2 (cloud file storage) ---------------------------------------------------------------
import subprocess as _subprocess  # noqa: E402

import sys as _sys  # noqa: E402

from django.core.files.base import ContentFile as _ContentFile  # noqa: E402

from django.core.files.storage import InMemoryStorage as _InMemoryStorage  # noqa: E402


from django.conf import settings  # noqa: E402


from .. import cloud as cl  # noqa: E402

from .. import views  # noqa: E402

class FakeCloudStorage(_InMemoryStorage):
    """Stands in for the R2 bucket: files in memory, and the same extra methods core.storage.R2Storage has."""

    def signed_url(self, name, expire=900, filename=None, content_type=None, attachment=False):
        return f"https://bucket.example/{name}?sig=abc&expire={expire}&type={content_type}&attachment={int(bool(attachment))}"

class FlakyCloudStorage(FakeCloudStorage):
    def _save(self, name, content):
        if "bad" in name:
            raise OSError("InvalidAccessKeyId: the keys are wrong")
        return super()._save(name, content)

def cloud_settings(backend="core.tests.common.FakeCloudStorage"):
    return override_settings(STORAGES={
        "default": {"BACKEND": backend},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }, R2_BUCKET="topsidecrm")

class CloudBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.cov = cloud_settings()
        self.cov.enable()
        self.addCleanup(self.cov.disable)
        self.client.force_login(self.al_user)

    def put_local(self, name, data=b"old"):
        f = self.tmp / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f

# ---- Printable and emailable estimates ---------------------------------------------------------------
from django.contrib.admin.models import LogEntry as _LogEntry  # noqa: E402

from django.core import mail as _mail  # noqa: E402


from .. import estimates as est_mod  # noqa: E402

from ..models import Estimate, EstimateLine, PriceBookItem  # noqa: E402


LOCMEM = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}

class EstimateBase(TestCase):
    def setUp(self):
        stage = StageDefinition.objects.create(key="lead", label="Lead")
        self.contact = Contact.objects.create(name="Pat Customer", phone="501-555-0100", email="pat@example.com")
        site = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock", state="AR", zip_code="72201")
        self.job = Job.objects.create(site=site, primary_contact=self.contact, stage=stage)
        brand = BrandSettings(company_name="Acme Roofing", primary_color="#1d4ed8", company_phone="501-555-0199",
                              company_email="office@acme.test", company_address="1 Shop Rd, Little Rock, AR", license_number="LIC-4242",
                              estimate_terms="50% deposit due at signing. Balance due on completion.")
        brand.save()
        self.est = Estimate.objects.create(job=self.job, version=1, tax_rate=Decimal("0.0825"), notes="Tear off one layer.\nNew ice and water at eaves.")
        EstimateLine.objects.create(estimate=self.est, description="Architectural shingles", quantity=Decimal("20"), unit_price_cents=45000, unit_cost_cents=31234, sort_order=1)
        EstimateLine.objects.create(estimate=self.est, description="Pipe boots", quantity=Decimal("1"), unit_price_cents=35050, unit_cost_cents=4321, sort_order=2)
        U = get_user_model()
        self.boss = U.objects.create_superuser("boss", "b@x.com", "pw")
        self.office = U.objects.create_user("off", password="pw")
        Employee.objects.create(name="Off", role="office", user=self.office)
        self.laborer = U.objects.create_user("lab", password="pw")
        Employee.objects.create(name="Lab", role="laborer", user=self.laborer)
        self.client.force_login(self.boss)

    def page(self, est=None, **q):
        url = reverse("estimate_print", args=[(est or self.est).pk])
        return self.client.get(url, q)

    def tier(self, tier, version=1, price=100000):
        e = Estimate.objects.create(job=self.job, version=version, tier=tier)
        EstimateLine.objects.create(estimate=e, description=f"{tier} roof", quantity=1, unit_price_cents=price)
        return e

from .. import attention as att  # noqa: E402

from .. import search as gsearch  # noqa: E402

from ..models import InsuranceClaim  # noqa: E402

# ---------------------------------------------------------------------------
# r26: time corrections
# ---------------------------------------------------------------------------
from unittest import mock  # noqa: E402


from .. import corrections as corr  # noqa: E402

from .. import followups as fu  # noqa: E402

from .. import my_work as mw  # noqa: E402

from .. import roles  # noqa: E402

from .. import reminders as rem  # noqa: E402

from .. import sms as smsmod  # noqa: E402

from ..models import ReminderSent, TimeCorrection  # noqa: E402

def iso_local(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")

class CorrectionBase(MyDayBase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.cin = self.now - timedelta(days=2, hours=9)
        self.cout = self.now - timedelta(days=2, hours=1)
        self.entry = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=self.cin, clock_out=self.cout, break_minutes=30)

    def fix(self, **kw):
        a = dict(emp=self.al, entry_id=self.entry.pk, clock_in=iso_local(self.cin), clock_out=iso_local(self.cout + timedelta(hours=1)),
                 break_minutes=30, reason="Forgot to clock out", now=self.now)
        a.update(kw)
        return corr.request_fix(a.pop("emp"), a.pop("entry_id"), a.pop("clock_in"), a.pop("clock_out"), a.pop("break_minutes"), a.pop("reason"), now=a.pop("now"))

TWILIO_ENV = {"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15005550006"}

class ReminderBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.get(username="boss"))
        self.crew = Crew.objects.create(name="Crew A")
        self.local_now = timezone.localtime().replace(hour=17, minute=0, second=0, microsecond=0)
        self.now = self.local_now
        self.hayes = self.job("scheduled", name="Pat Hayes", address="12 Oak St")
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="(501) 555-0123", preferred_contact="sms")      # r396: new customers default to Call
        self.env = mock.patch.dict("os.environ", TWILIO_ENV)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.fake = mock.patch.object(smsmod, "_post", return_value={"sid": "SMabc"})
        self.post = self.fake.start()
        self.addCleanup(self.fake.stop)

    def visit(self, job=None, hours_from_now=15, kind="install", **kw):
        s = self.now + timedelta(hours=hours_from_now)
        return ScheduleEntry.objects.create(job=job or self.hayes, kind=kind, starts_at=s, ends_at=s + timedelta(hours=4), assigned_crew=self.crew, **kw)

    def brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

# ---------------------------------------------------------------------------
# r27: unpaid invoices, printable invoices, crew day sheet
# ---------------------------------------------------------------------------
from .. import day_sheet as dsheet  # noqa: E402

from .. import invoices as invmod  # noqa: E402

from .. import receivables as recv  # noqa: E402

# ---------------------------------------------------------------------------
# r28: job heads-up note, saved filters
# ---------------------------------------------------------------------------
from .. import saved_filters as sfmod  # noqa: E402

from ..models import SavedFilter  # noqa: E402

# ---------------------------------------------------------------------------
# Job profit report
# ---------------------------------------------------------------------------
from django.contrib.auth.models import Group  # noqa: E402

from .. import profit as profitmod  # noqa: E402

from ..models import MaterialOrder, MaterialOrderLine, SubPayment, SubWorkOrder, Subcontractor, Supplier  # noqa: E402

class ProfitBase(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = date(2026, 10, 15)
        self.crew = Employee.objects.create(name="Al Crew", role="laborer")
        EmployeePayRate.objects.create(employee=self.crew, hourly_rate_cents=2500, effective_from=date(2020, 1, 1))
        self.supplier = Supplier.objects.create(name="ABC Supply")
        self.sub = Subcontractor.objects.create(company="Top Crew LLC")

    def done(self, name="Pat Hayes", address="1 Main", contract=1000000, completed=date(2026, 9, 1), sold=date(2026, 8, 1), **kw):
        return self.job("complete", name=name, address=address, contract_total_cents=contract, completed_at=completed, sold_at=sold, **kw)

    def material(self, job, qty, unit, status="delivered"):
        o = MaterialOrder.objects.create(job=job, supplier=self.supplier, status=status)
        MaterialOrderLine.objects.create(order=o, description="Shingles", quantity=qty, unit_cost_cents=unit)

    def hours(self, job, hrs, approved=True, closed=True):
        start = timezone.now() - timedelta(days=3)
        e = TimeEntry.objects.create(employee=self.crew, job=job, clock_in=start, clock_out=start + timedelta(hours=hrs) if closed else None)
        if approved:
            TimeEntry.objects.filter(pk=e.pk).update(approved_at=timezone.now())
        return e

    def sub_pay(self, job, cents_, kind="draw"):
        wo = SubWorkOrder.objects.filter(job=job).first() or SubWorkOrder.objects.create(
            job=job, subcontractor=self.sub, scope="Install", agreed_squares=10, rate_per_square_cents=10000)
        SubPayment.objects.create(work_order=wo, kind=kind, amount_cents=cents_, paid_at=date(2026, 9, 2))

# ---------------------------------------------------------------------------
# Customer-facing estimate link
# ---------------------------------------------------------------------------
from .. import estimate_share as shr  # noqa: E402

from ..models import Contract  # noqa: E402


BROWSER = {"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"}

class ShareBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.contracted = StageDefinition.objects.create(key="contracted", label="Contracted", sort_order=5)
        self.est.status, self.est.sent_at = "sent", timezone.now()
        self.est.save()
        self.token = shr.ensure_token(self.est)
        self.url = reverse("estimate_public", args=[self.token])
        self.anon = self.client_class()

    def get(self, **kw):
        return self.anon.get(self.url, **{**BROWSER, **kw})

    def post(self, data, **kw):
        return self.anon.post(self.url, data, follow=True, **{**BROWSER, **kw})

    def three(self):
        self.est.delete()
        self.good, self.better, self.best = (self.tier("good", price=500000), self.tier("better", price=700000), self.tier("best", price=900000))
        for e in (self.good, self.better, self.best):
            Estimate.objects.filter(pk=e.pk).update(status="sent", sent_at=timezone.now())
        self.token = shr.ensure_token(Estimate.objects.get(pk=self.better.pk))
        self.url = reverse("estimate_public", args=[self.token])

# ---------------------------------------------------------------------------
# Review requests
# ---------------------------------------------------------------------------
from .. import reviews as rev  # noqa: E402

from ..models import ReviewRequest  # noqa: E402


REVIEW_LINK = "https://g.page/r/abc123/review"

class ReviewBase(EstimateBase):
    def setUp(self):
        super().setUp()
        BrandSettings.objects.filter(pk=1).update(review_url=REVIEW_LINK)
        self.today = timezone.localdate()
        Job.objects.filter(pk=self.job.pk).update(completed_at=self.today - timedelta(days=3))
        self.anon = self.client_class()

    def act(self, action, job=None, **kw):
        import json as _json
        r = self.client.post(reverse("review_act"), _json.dumps({"job": (job or self.job).pk, "action": action}), content_type="application/json", **kw)
        return r.json()

    def asked(self):
        self.act("mark_text")
        return ReviewRequest.objects.get(job=self.job)

# ---------------------------------------------------------------------------
# Branded sign-in page, app name and home-screen icon
# ---------------------------------------------------------------------------
from .. import app_icon  # noqa: E402

class _BrandHelpers(PipelineTestBase):
    """The setup and helpers of BrandSettingsTests, without re-running its tests."""

    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.client.force_login(self.boss)

    def tearDown(self):
        self._ov.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        super().tearDown()

    def save_brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

    def png(self, name="logo.png"):
        return SimpleUploadedFile(name, make_image(size=(32, 32), fmt="PNG"), content_type="image/png")

# ---------------------------------------------------------------------------
# Insurance claim tracker (core/claims.py, core/claim_views.py)
# ---------------------------------------------------------------------------
import json as _json  # noqa: E402


from .. import claims as claimmod  # noqa: E402

from ..models import ClaimAmount  # noqa: E402


CLAIM_TODAY = date(2026, 10, 15)

class ClaimBase(DashboardBase):
    def claim(self, name="Pat Hayes", address="1 Main", carrier="State Farm", status="filed", **kw):
        job = self.job("claim_filed", name=name, address=address, job_type="insurance")
        return InsuranceClaim.objects.create(job=job, carrier=carrier, status=status, **kw)

    def amount(self, claim, kind, cents_, day=date(2026, 10, 1)):
        return ClaimAmount.objects.create(claim=claim, kind=kind, amount_cents=cents_, recorded_at=day)

    def insurer_check(self, claim, cents_):
        inv = Invoice.objects.create(job=claim.job, status="sent")
        return Payment.objects.create(invoice=inv, method="insurance_check", amount_cents=cents_, received_at=CLAIM_TODAY)

    def build(self, **kw):
        return claimmod.build(now=CLAIM_TODAY, **kw)

    def row(self, **kw):
        return self.build(**kw)["rows"][0]

# ---------------------------------------------------------------------------
# Housecall Pro import (core/hcp_import.py, core/hcp_views.py)
# ---------------------------------------------------------------------------
import csv as _csv  # noqa: E402

import io as _io  # noqa: E402


from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402

from django.test import override_settings  # noqa: E402


from .. import hcp_import as hcp  # noqa: E402

from ..models import HcpImport  # noqa: E402


CUST_COLS = ["First Name", "Last Name", "Display Name", "Mobile Number", "Home Number", "Email", "Company", "Tags", "Notes", "ID",
             "Customer Type", "Customer notifications enabled", "Lead Source", "Customer created at", "Do Not Service",
             "Address_1 Street Line 1", "Address_1 Street Line 2", "Address_1 City", "Address_1 State", "Address_1 Postal Code", "Address_1 Notes",
             "Address_2 Street Line 1", "Address_2 Street Line 2", "Address_2 City", "Address_2 State", "Address_2 Postal Code", "Address_2 Notes"]

JOB_COLS = ["Job #", "Customer name", "Job description", "Job status", "Address", "Job created date", "Job scheduled start date",
            "Assigned employees", "Job amount", "Due amount"]

def csv_text(cols, rows):
    out = _io.StringIO()
    w = _csv.writer(out)
    w.writerow(cols)
    for r in rows:
        d = dict(r)
        w.writerow([d.get(c, "") for c in cols])
    return out.getvalue()

def cust(id_, first, last, **kw):
    base = {"ID": id_, "First Name": first, "Last Name": last, "Display Name": f"{first} {last}", "Mobile Number": "5015550101",
            "Customer Type": "homeowner", "Customer notifications enabled": "true", "Customer created at": "2021-03-01T10:00:00Z",
            "Address_1 Street Line 1": "12 Oak St", "Address_1 City": "Little Rock", "Address_1 State": "AR", "Address_1 Postal Code": "72205"}
    base.update(kw)
    return base

def hjob(num, name, status="Completed", amount="$1000.00", due="$0.00", address="12 Oak St, Little Rock, AR 72205", **kw):
    base = {"Job #": f'="{num}"', "Customer name": name, "Job description": "Repair 2021.01.01", "Job status": status, "Address": address,
            "Job created date": "2021-03-02T09:00:00-06:00", "Job scheduled start date": "2021-03-03T08:00:00-06:00",
            "Assigned employees": "", "Job amount": amount, "Due amount": due}
    base.update(kw)
    return base

def stream(text):
    return _io.StringIO(text)

class HcpBase(DashboardBase):
    def setUp(self):
        super().setUp()
        for key in ("in_progress",):
            StageDefinition.objects.create(key=key, label=key, applies_to="both", sort_order=50)

    def plan(self, customers, jobs):
        return hcp.make_plan(hcp.parse_customers(stream(csv_text(CUST_COLS, customers))), hcp.parse_jobs(stream(csv_text(JOB_COLS, jobs))))

    def imp(self, customers, jobs):
        return hcp.build_import(self.boss, stream(csv_text(CUST_COLS, customers)), stream(csv_text(JOB_COLS, jobs)))

    def run_import(self, customers, jobs):
        imp = self.imp(customers, jobs)
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        return imp

# --------------------------------------------------------------------------
# Match visits to crews
# --------------------------------------------------------------------------
from .. import crew_match as cm  # noqa: E402

from ..models import Crew  # noqa: E402

# --------------------------------------------------------------------------
# Insurance finder and employee/sub sorter
# --------------------------------------------------------------------------
from .. import insurance_scan as ins  # noqa: E402

from .. import people_sort as ps  # noqa: E402

from ..models import InsuranceClaim, Subcontractor  # noqa: E402

# --------------------------------------------------------------------------
# Match new visits to crews automatically
# --------------------------------------------------------------------------
from .. import branding as brandmod  # noqa: E402

# --------------------------------------------------------------------------
# Housecall Pro segments: one job, many days
# --------------------------------------------------------------------------
from .. import job_merge as jm  # noqa: E402

from .. import job_days as jdays  # noqa: E402

from ..models import Estimate  # noqa: E402

from django.core.management.base import CommandError  # noqa: E402

QBO_SAMPLE = '''"Sales by Product/Service Detail"
"Acme Roofing"
"January 1-October 11, 2026"

"Date","Transaction type","Num","Customer","Memo/Description","Product/Service","Qty","Sales price","Amount","Open balance"
"01/05/2026","Invoice","INV-1001","Pat Customer","Job 5001 tear off","Labor","10","$100.00","$1,000.00","$400.00"
"","","","","Architectural shingles","Materials","24","$50.00","$1,200.00",""
"01/09/2026","Invoice","INV-1002","Solo Person","Roof repair","Labor","1","$300.00","$300.00","$0.00"
"01/10/2026","Payment","PMT-7","Pat Customer","Payment","","","","($600.00)",""
"01/11/2026","Invoice","INV-1003","Nobody Known","Gutter","Labor","1","$80.00","$80.00","$80.00"
"Total","","","","","","","","$2,580.00",""
'''

QBO_REAL_INV = (
    '"ACME ROOFING, LLC",,,,,,,,,,,,\r\n"Sales by Product/Service Detail",,,,,,,,,,,,\r\n"October 1-12, 2026",,,,,,,,,,,,\r\n\r\n'
    ',Transaction date,Transaction type,Num,Customer full name,Description,Qty,u1,Transaction Qty,u2,Sales price,Amount,Balance\r\n'
    'Discount,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,29000807,"Hayes, Pat and Sam:Gutters 2026.07.16",pmp,1.00,,1.00,,-350.00,-350.00,-350.00\r\n'
    'Total for Discount,,,,,,1.00,,,,,-$350.00,\r\n'
    'Revenue,,,,,,,,,,,,\r\nGutter,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,29000807,"Hayes, Pat and Sam:Gutters 2026.07.16","Acme Roofing will complete the following:\r\n> Remove 200\' of gutter screens\r\n\r\n> Clean out debris",1.00,,1.00,,"1,850.00","1,850.00","2,550.00"\r\n'
    ',10/12/2026,Invoice,46146,"Lee, Dana:Gutters 2026.09.23","Acme Roofing will complete the following:\r\n> New gutter",0.50,,0.50,,"4,355.00","2,177.50","4,727.50"\r\n'
    'Total for Gutter,,,,,,2.50,,,,,"$4,727.50",\r\n'
    'Repair,,,,,,,,,,,,\r\n'
    ',10/02/2026,Invoice,29000836,"Moss, Carl:Repair 2026.09.29",See notes,1.00,,1.00,,199.00,199.00,199.00\r\n'
    'Total for Repair,,,,,,1.00,,,,,"$199.00",\r\n'
    'Unallocated Income,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,28999460-18,"Nobody, The",Re-roof 2025.08.12,1.00,,1.00,,$0.00,$0.00,$0.00\r\n'
    'Total for Unallocated Income,,,,,,1.00,,,,,$0.00,\r\n'
    ',10/02/2026,Invoice,29000836,"Moss, Carl:Repair 2026.09.29",,,,,,,$0.00,$0.00\r\n'
    'TOTAL,,,,,,25.00,,,,,"$35,095.86",\r\n'
)

QBO_REAL_PO = (
    ',"Date","Num","Name","Source Name","Memo","Deliv Date","Qty","Rcv\'d","U/M","Backordered","Amount","Open Balance"\r\n'
    '"Parts",,,,,,,,,,,,\r\n"Labor",,,,,,,,,,,,\r\n'
    '"Roofing Subcontractor (Tear off and replace felt and shingles \u2013 1 layer - _ sq -_...",,,,,,,,,,,,\r\n'
    ',"06/22/2026","13571","Hayes, Pat and Sam:Re-roof 2026.02.10","DC Roofing LLC","Job description: tear off 59 squares","06/22/2026",1,0,,1,14000.00,14000.00\r\n'
    '"Total Roofing Subcontractor (Tear off...)",,,,,,,6,0,,6,34268.00,34268.00\r\n'
    '"P.O. ITEMS",,,,,,,,,,,,\r\n"Fasteners (Fasteners)",,,,,,,,,,,,\r\n'
    ',"09/22/2026","13655","Lee Holdings","ABC Supply","Clamp","09/22/2026",1,0,,1,205.90,205.90\r\n'
    ',"09/22/2026","13655","Lee Holdings:Re-roof 2026.07.30","ABC Supply","Nails","09/22/2026",2,0,,2,370.00,370.00\r\n'
    '"Total Fasteners (Fasteners)",,,,,,,3,0,,3,575.90,575.90\r\n'
    '"TOTAL",,,,,,,22885.81,4.6,,22881.18,866374.52,703569.26\r\n'
)

QBO_OPEN = (
    '"Open Invoices",,,,,,,,,\r\n"As of October 12, 2026",,,,,,,,,\r\n\r\n'
    ',"Type","Date","Num","P. O. #","Terms","Due Date","Class","Aging","Open Balance"\r\n'
    '"Hayes, Pat and Sam",,,,,,,,,\r\n"Gutter 2026.07.16",,,,,,,,,\r\n'
    ',"Invoice","07/20/2026","29000807",,"Net 30","08/19/2026","Residential","54",400.00\r\n'
    ',"Payment","08/01/2026","1234",,,,,,-100.00\r\n'
    '"Total Gutter 2026.07.16",,,,,,,,,300.00\r\n'
    '"Total Hayes, Pat and Sam",,,,,,,,,300.00\r\n'
    '"Zed Co",,,,,,,,,\r\n,"Invoice","01/01/2026","50001",,,"01/31/2026",,"",90.00\r\n'
)

QBO_JOBCOST = (
    '"ACME ROOFING, LLC",,,\r\n"Job Profitability Summary",,,\r\n\r\n'
    ',"Act. Cost","Act. Revenue","($) Diff."\r\n'
    '"Hayes, Pat and Sam","","",\r\n'
    '"Gutter 2026.07.16",1200.50,1500.00,299.50\r\n'
    '"Re-roof 2026.02.10",9000.00,14000.00,5000.00\r\n'
    '"Total Hayes, Pat and Sam",10200.50,15500.00,5299.50\r\n'
    '"Alessi Keyes","","",\r\n"NLR Station","","",\r\n'
    '"General 2024.07.31 Panels",500.00,900.00,400.00\r\n'
    '"Total NLR Station",500.00,900.00,400.00\r\n'
    '"Total Alessi Keyes",500.00,900.00,400.00\r\n'
    '"Zed Co","","",\r\n"Callback 2026.03.09",0.00,0.00,0.00\r\n"Total Zed Co",0.00,0.00,0.00\r\n'
    '"TOTAL",10700.50,16400.00,5699.50\r\n'
)

QBO_ESTIMATES = (
    ',"Type","Date","Num","Memo","Estimate Active","Amount"\r\n'
    '"Hayes, Pat and Sam",,,,,,\r\n'
    '"Gutter 2026.07.16",,,,,,\r\n'
    ',"Estimate","07/16/2026","44001",,"X",1400.00\r\n'
    ',"Estimate","07/20/2026","44002",,"X",1500.00\r\n'
    '"Total Gutter 2026.07.16",,,,,,2900.00\r\n'
    '"Re-roof 2026.02.10",,,,,,\r\n'
    ',"Estimate","02/12/2026","43001",,"X",14000.00\r\n'
    '"Total Re-roof 2026.02.10",,,,,,14000.00\r\n'
    '"Total Hayes, Pat and Sam",,,,,,16900.00\r\n'
    '"Zed Co",,,,,,\r\n,"Estimate","03/01/2026","43500",,"X",0.00\r\n"Total Zed Co",,,,,,0.00\r\n'
    '"TOTAL",,,,,,16900.00\r\n'
)

QBO_DETAIL_REROOF = (
    ',"Act. Cost","Act. Revenue","($) Diff."\r\n"Parts","","",\r\n"Labor","","",\r\n'
    '"Roofing Subcontractor (Tear off and replace)",18225.00,0.00,-18225.00\r\n"Total Labor",18225.00,0.00,-18225.00\r\n'
    '"P.O. ITEMS","","",\r\n"Delivery (Delivery)",50.00,0.00,-50.00\r\n"Metal Roofing (Metal Roofing)",11432.00,0.00,-11432.00\r\n'
    '"Sales Tax (Sales Tax)",1170.41,0.00,-1170.41\r\n"Total P.O. ITEMS",12652.41,0.00,-12652.41\r\n"Total Parts",30877.41,0.00,-30877.41\r\n'
    '"Service","","",\r\n"Payroll",1143.39,0.00,-1143.39\r\n"Revenue","","",\r\n"Re-Roof",0.00,56934.00,56934.00\r\n"Total Revenue",0.00,56934.00,56934.00\r\n'
    '"Total Service",1143.39,56934.00,55790.61\r\n"Other Charges","","",\r\n"Credit Card Fee (Credit Card Fee)",1877.04,1708.02,-169.02\r\n'
    '"Total Other Charges",1877.04,1708.02,-169.02\r\n"TOTAL",33897.84,58642.02,24744.18\r\n'
)

QBO_PO_SAMPLE = '''"Purchases by Vendor Detail"

"Date","Transaction type","Num","Vendor","Customer","Memo/Description","Qty","Rate","Amount"
"02/01/2026","Purchase Order","PO-77","ABC Supply","Pat Customer","Job 5001 shingles","24","$30.00","$720.00"
"","","","","","Underlayment","4","$50.00","$200.00"
"02/02/2026","Bill","B-9","ABC Supply","","Misc","1","$25.00","$25.00"
"02/03/2026","Invoice","X-1","Someone","","not a purchase","1","$5.00","$5.00"
'''
