from django.urls import reverse

from core.models import Contract
from .common import DashboardBase
from .test_pay_apps import PayAppBase


class PaperPayAppTests(PayAppBase):
    def test_pay_app_page_is_a_sheet(self):
        html = self.client.get(reverse("pay_app_new", args=[self.job.pk])).content.decode()
        for want in ("pp-sheet", "APPLICATION FOR PAYMENT", "pay-app-items"):
            self.assertIn(want, html)

    def test_setup_page_is_a_sheet(self):
        html = self.client.get(reverse("progress_setup", args=[self.job.pk])).content.decode()
        for want in ("pp-sheet", "SCHEDULE OF VALUES", 'id="items"'):
            self.assertIn(want, html)


class PaperContractTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.c = Contract.objects.create(job=self.job_, signer_name="Avery Alder")
        self.client.force_login(self.boss)

    def test_contract_page_opens_and_saves(self):
        url = reverse("admin:core_contract_change", args=[self.c.pk])
        html = self.client.get(url).content.decode()
        for want in ("pp-sheet", "CONTRACT", "Avery Alder", "12 Oak St"):
            self.assertIn(want, html)
        r = self.client.post(url, {"job": self.job_.pk, "estimate": "", "file": "", "signed_at_0": "", "signed_at_1": "", "signer_name": "Pat Alder", "_continue": "1"})
        self.assertEqual(r.status_code, 302)
        self.c.refresh_from_db()
        self.assertEqual(self.c.signer_name, "Pat Alder")

    def test_add_page_opens(self):
        self.assertEqual(self.client.get(reverse("admin:core_contract_add")).status_code, 200)

    def test_print_stylesheet_and_button_exist(self):
        from pathlib import Path
        base = Path(__file__).resolve().parents[1] / "static" / "core"
        self.assertIn("@media print", (base / "paper.css").read_text())
        self.assertIn("Print this page", (base / "paper.js").read_text())


class BackToJobButtonTests(DashboardBase):
    def test_estimate_invoice_and_contract_pages_have_a_back_to_job_button(self):
        from core.models import Estimate
        job = self.job("estimate", "Avery Alder", "12 Oak St")
        est = Estimate.objects.create(job=job, version=1)
        inv = self.invoice(job, 10000, "sent", None, None)
        con = Contract.objects.create(job=job)
        self.client.force_login(self.boss)
        back = reverse("job_overview", args=[job.pk])
        for name, obj in (("estimate", est), ("invoice", inv), ("contract", con)):
            html = self.client.get(reverse(f"admin:core_{name}_change", args=[obj.pk])).content.decode()
            self.assertIn('class="pp-backbtn" href="%s"' % back, html, name)


class BackToJobMoreTests(PayAppBase):
    def test_setup_and_pay_app_pages_have_the_button(self):
        back = reverse("job_overview", args=[self.job.pk])
        for name in ("progress_setup", "pay_app_new"):
            html = self.client.get(reverse(name, args=[self.job.pk])).content.decode()
            self.assertIn('class="pp-backbtn" href="%s"' % back, html, name)
