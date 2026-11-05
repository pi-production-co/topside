"""Tests: QuickBooks class on every invoice line (core/qbo_invoices.py class_for)."""
# ruff: noqa
import re
import urllib.parse

from django.urls import reverse

from .. import qbo_invoices as qi
from .test_quickbooks_connect import reply
from .test_quickbooks_invoices import QB, QbInvoiceBase


class QB2(QB):
    """Adds QuickBooks classes to the pretend company."""
    def __init__(self):
        super().__init__()
        self.classes = [{"Id": "C1", "Name": "Residential", "Active": True}, {"Id": "C2", "Name": "Commercial", "Active": True},
                        {"Id": "C3", "Name": "Re-roofs", "Active": True}]

    def __call__(self, method, url, headers=None, data=None, timeout=25):
        if method == "GET" and "/query" in url:
            sql = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
            if "from Class" in sql:
                m = re.search(r"(Name|FullyQualifiedName) = '((?:[^'\\]|\\.)*)'", sql)
                want = m.group(2) if m else None
                return reply(200, {"QueryResponse": {"Class": [r for r in self.classes if r["Name"] == want]}})
        return super().__call__(method, url, headers, data, timeout)


class ClassTests(QbInvoiceBase):
    def setUp(self):
        super().setUp()
        self.qb2 = QB2()
        self.qb2.customers, self.qb2.items = self.qb.customers, self.qb.items
        from unittest import mock
        p = mock.patch.object(self.api, "_http", self.qb2)
        p.start()
        self.addCleanup(p.stop)
        self.qb = self.qb2

    def lines(self):
        return self.qb.posts_to("invoice")[0][1]["Line"]

    def test_off_by_default_sends_no_class(self):
        qi.push(self.sent())
        self.assertTrue(all("ClassRef" not in ln["SalesItemLineItemDetail"] for ln in self.lines()))

    def test_customer_type_class_goes_on_every_line_including_tax(self):
        self.setting(class_source="customer_type")
        self.job.customer_type = "residential"
        self.job.save()
        r = qi.push(self.sent())
        self.assertTrue(r["ok"], r)
        self.assertEqual([ln["SalesItemLineItemDetail"]["ClassRef"]["value"] for ln in self.lines()], ["C1", "C1", "C1"])

    def test_a_different_class_name_can_be_mapped(self):
        self.setting(class_source="work_type", class_names={"reroof": "Re-roofs"})
        self.job.work_type = "reroof"
        self.job.save()
        qi.push(self.sent())
        self.assertEqual(self.lines()[0]["SalesItemLineItemDetail"]["ClassRef"]["value"], "C3")

    def test_job_without_a_type_is_sent_without_a_class(self):
        self.setting(class_source="customer_type")
        self.job.customer_type = ""
        self.job.save()
        r = qi.push(self.sent())
        self.assertTrue(r["ok"], r)
        self.assertTrue(all("ClassRef" not in ln["SalesItemLineItemDetail"] for ln in self.lines()))

    def test_missing_class_gives_a_clear_error_and_sends_no_invoice(self):
        self.setting(class_source="customer_type")
        self.job.customer_type = "commercial"
        self.job.save()
        self.qb.classes = []
        r = qi.push(self.sent())
        self.assertFalse(r["ok"])
        self.assertIn('no class named "Commercial"', self.fresh().qbo_error)
        self.assertEqual(self.qb.posts_to("invoice"), [])

    def test_changing_the_class_makes_the_fingerprint_change(self):
        self.job.customer_type = "residential"
        self.job.save()
        inv = self.sent()
        before = qi.fingerprint(inv)
        self.setting(class_source="customer_type")
        self.assertNotEqual(before, qi.fingerprint(self.fresh()))

    def test_settings_form_saves_source_and_names(self):
        from ..models import QboConnection
        self.client.force_login(self.owner) if hasattr(self, "owner") else None
        from django.contrib.auth import get_user_model
        boss = get_user_model().objects.create_superuser("qcboss", "q@x.com", "pw")
        self.client.force_login(boss)
        self.client.post(reverse("qbo_invoice_settings"), {"class_source": "customer_type", "class_residential": "Homes", "item_name": "Services", "tax_item_name": "Sales tax", "job_label": "Roofing"})
        c = QboConnection.current()
        self.assertEqual((c.class_source, c.class_names), ("customer_type", {"residential": "Homes"}))
        self.client.post(reverse("qbo_invoice_settings"), {"class_source": "bogus"})
        self.assertEqual(QboConnection.current().class_source, "")
