"""The accounting suite master switch (core/accounting_switch.py): off hides and blocks everything, on leaves it all as it was."""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from core import accounting_switch, posting
from core.models import BrandSettings

HIDDEN = [
    "/app/bills/", "/app/bills/new/", "/app/bills/1/", "/app/bills/quick/", "/app/bill-payments/1/void/", "/app/credits/1/void/",
    "/app/invoice/1/credit/", "/app/invoice/1/refund/", "/app/customers/1/statement/", "/app/books/", "/app/books/chart/", "/app/books/journal/",
    "/app/books/check/", "/app/books/close/", "/app/books/opening/", "/app/books/export/", "/app/books/trial-balance/", "/app/reports/general-ledger/",
    "/app/reports/profit-loss/", "/app/reports/balance-sheet/", "/app/reports/cash-flow/", "/app/reports/job-profit/", "/app/bank/", "/app/bank/review/",
    "/app/bank/reconcile/", "/app/quickbooks-desktop/", "/app/quickbooks-desktop/Topside.qwc", "/qbd/service/",
]


class AccountingSwitchTests(TestCase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)

    @override_settings(ACCOUNTING_SUITE=False)
    def test_off_everything_is_not_found_even_for_the_owner(self):
        for path in HIDDEN:
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.post("/qbd/service/", "<x/>", content_type="text/xml").status_code, 404)

    @override_settings(ACCOUNTING_SUITE=False)
    def test_off_the_rest_of_the_app_still_works(self):
        self.assertEqual(self.client.get("/app/unpaid/").status_code, 200)
        self.assertNotContains(self.client.get("/app/unpaid/"), "/statement/")

    @override_settings(ACCOUNTING_SUITE=True)
    def test_on_nothing_is_blocked(self):
        for path in ("/app/bills/", "/app/books/chart/", "/app/bank/", "/app/quickbooks-desktop/", "/app/reports/profit-loss/"):
            self.assertNotEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get("/qbd/service/").status_code, 200)          # reachable again (GET is the Web Connector's certificate check)
        self.assertEqual(self.client.put("/qbd/service/").status_code, 405)

    def test_paths(self):
        for p in HIDDEN:
            self.assertTrue(accounting_switch.is_accounting_path(p), p)
        for p in ("/app/unpaid/", "/app/reports/sales/", "/app/invoice/1/print/", "/app/customers/1/", "/admin/"):
            self.assertFalse(accounting_switch.is_accounting_path(p), p)

    def test_off_ledger_stops_posting_and_on_resumes(self):
        BrandSettings.objects.get_or_create(pk=1)
        BrandSettings.objects.filter(pk=1).update(ledger_start=date(2026, 1, 1))
        with override_settings(ACCOUNTING_SUITE=True):
            self.assertTrue(posting.is_on())
        with override_settings(ACCOUNTING_SUITE=False):
            self.assertFalse(posting.is_on())
            self.assertFalse(posting.active_for(date(2026, 6, 1)))
        with override_settings(ACCOUNTING_SUITE=True):
            self.assertTrue(posting.active_for(date(2026, 6, 1)))
