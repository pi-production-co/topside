"""Tests: ledger engine, chart import and pages (accounting C1)."""
# ruff: noqa
from datetime import date, timedelta

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from .. import books, chart, ledger
from ..models import Account, AccountMap, BrandSettings, ChangeLog, ExpenseAccount, JournalEntry, JournalLine
from .common import PhotoBase

CSV = """Account List,,,
,,,
Account,Type,Detail Type,Number
Checking,Bank,Checking,1000
Accounts Receivable (A/R),Accounts receivable,Accounts Receivable (A/R),1100
Accounts Payable (A/P),Accounts payable,Accounts Payable (A/P),2000
Sales,Income,Sales of Product Income,4000
Materials,Cost of Goods Sold,Supplies & Materials - COS,5000
Fuel,Expenses,Auto,6100
,,,
Total,,,
"""


class LedgerBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.owner = self.staffer("owner")
        self.bookie = self.staffer("bookkeeper")
        self.cash = Account.objects.create(name="Checking", kind="asset", code="1000")
        self.sales = Account.objects.create(name="Sales", kind="income", code="4000")
        self.fuel = Account.objects.create(name="Fuel", kind="expense", code="6100")

    def sale(self, cents=10000, **kw):
        return ledger.post(kw.pop("date", timezone.localdate()), [{"account": self.cash, "debit": cents}, {"account": self.sales, "credit": cents}], **kw)


class EngineTests(LedgerBase):
    def test_posts_balanced_entry(self):
        e = self.sale(user=self.owner, memo="Test")
        self.assertEqual(e.lines.count(), 2)
        self.assertEqual(e.number, f"JE-{e.pk:05d}")

    def test_refuses_unbalanced_and_bad_lines(self):
        d = timezone.localdate()
        for lines in (
            [{"account": self.cash, "debit": 100}, {"account": self.sales, "credit": 99}],
            [{"account": self.cash, "debit": 100}],
            [{"account": self.cash, "debit": 100, "credit": 100}, {"account": self.sales, "credit": 0}],
            [{"account": self.cash, "debit": 0}, {"account": self.sales, "credit": 0}],
            [{"account": self.cash, "debit": -5}, {"account": self.sales, "credit": 5}],
        ):
            with self.assertRaises(ValidationError):
                ledger.post(d, lines)
        self.assertEqual(JournalEntry.objects.count(), 0)

    def test_inactive_account_refused(self):
        self.fuel.active = False
        self.fuel.save()
        with self.assertRaises(ValidationError):
            ledger.post(timezone.localdate(), [{"account": self.fuel, "debit": 5}, {"account": self.cash, "credit": 5}])

    def test_source_key_posts_once(self):
        self.sale(source_key="bill:1")
        with self.assertRaises(ValidationError):
            self.sale(source_key="bill:1")
        self.assertEqual(JournalEntry.objects.count(), 1)

    def test_locked_month_refused(self):
        end = books.past_month_ends(1)[0]
        books.set_lock(end, self.owner)
        with self.assertRaises(ValidationError):
            self.sale(date=end)
        self.sale(date=end + timedelta(days=1))

    def test_reverse_once_and_not_a_reversal(self):
        e = self.sale()
        r = ledger.reverse(e, self.owner, reason="oops")
        self.assertEqual(r.reversal_of, e)
        self.assertEqual(r.source, "reversal")
        self.assertIn("oops", r.memo)
        with self.assertRaises(ValidationError):
            ledger.reverse(e, self.owner)
        with self.assertRaises(ValidationError):
            ledger.reverse(r, self.owner)
        tb = ledger.trial_balance()
        self.assertTrue(tb["balanced"])
        self.assertEqual(tb["debit_total"], 0)

    def test_reverse_source(self):
        self.assertIsNone(ledger.reverse_source("bill:9", self.owner))
        self.sale(source_key="bill:9")
        self.assertIsNotNone(ledger.reverse_source("bill:9", self.owner))
        self.assertIsNone(ledger.reverse_source("bill:9", self.owner))

    def test_trial_balance_and_as_of(self):
        today = timezone.localdate()
        self.sale(10000, date=today - timedelta(days=10))
        ledger.post(today, [{"account": self.fuel, "debit": 2500}, {"account": self.cash, "credit": 2500}])
        tb = ledger.trial_balance()
        self.assertTrue(tb["balanced"])
        by = {r["account"].name: r for r in tb["rows"]}
        self.assertEqual(by["Checking"]["debit_cents"], 7500)
        self.assertEqual(by["Sales"]["credit_cents"], 10000)
        self.assertEqual(ledger.trial_balance(today - timedelta(days=5))["debit_total"], 10000)
        self.assertEqual(ledger.account_balance(self.cash), 7500)
        self.assertEqual(ledger.account_balance(self.sales), 10000)

    def test_db_rejects_two_sided_line(self):
        from django.db import IntegrityError, transaction
        e = self.sale()
        with self.assertRaises(IntegrityError), transaction.atomic():
            JournalLine.objects.create(entry=e, account=self.cash, debit_cents=5, credit_cents=5)


class ChartImportTests(LedgerBase):
    def test_parse_skips_title_and_totals(self):
        rows = chart.parse(CSV)
        self.assertEqual([r["name"] for r in rows], ["Checking", "Accounts Receivable (A/R)", "Accounts Payable (A/P)", "Sales", "Materials", "Fuel"])

    def test_import_kinds_and_idempotent(self):
        Account.objects.all().delete()
        n = chart.import_accounts(CSV)
        self.assertEqual(n, {"added": 6, "updated": 0, "unchanged": 0})
        self.assertEqual(Account.objects.get(name="Materials").kind, "expense")
        self.assertEqual(Account.objects.get(name="Accounts Payable (A/P)").kind, "liability")
        self.assertEqual(chart.import_accounts(CSV), {"added": 0, "updated": 0, "unchanged": 6})

    def test_unknown_type_stops_everything(self):
        Account.objects.all().delete()
        with self.assertRaises(ValidationError):
            chart.import_accounts("Account,Type\nA,Bank\nB,Wizardry\n")
        self.assertEqual(Account.objects.count(), 0)

    def test_not_an_account_list(self):
        with self.assertRaises(ValidationError):
            chart.parse("Date,Amount\n2026-01-01,5\n")

    def test_kind_change_blocked_when_used(self):
        self.sale()
        with self.assertRaises(ValidationError):
            chart.import_accounts("Account,Type\nSales,Expenses\n")

    def test_match_expense_accounts(self):
        ExpenseAccount.objects.update(ledger_account=None)
        z = Account.objects.create(name="Zebra Supplies", kind="expense")
        ea = ExpenseAccount.objects.create(name="zebra supplies")
        chart.match_expense_accounts()
        ea.refresh_from_db()
        self.assertEqual(ea.ledger_account, z)


class PageTests(LedgerBase):
    def test_roles_and_permissions(self):
        for who in (self.owner, self.bookie, self.office):
            self.assertTrue(who.has_perm("core.view_journalentry"), who)
        self.assertTrue(self.owner.has_perm("core.delete_account"))
        self.assertTrue(self.bookie.has_perm("core.add_account"))
        self.assertFalse(self.bookie.has_perm("core.delete_account"))
        self.assertFalse(self.office.has_perm("core.change_account"))

    def test_pages_open_for_bookkeeper_and_close_for_crew(self):
        self.client.force_login(self.bookie)
        for name in ("chart_of_accounts", "trial_balance"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        self.client.force_login(self.staffer("crew"))
        for name in ("chart_of_accounts", "trial_balance"):
            self.assertNotEqual(self.client.get(reverse(name)).status_code, 200)

    def test_import_through_page_logs_and_matches(self):
        Account.objects.all().delete()
        ExpenseAccount.objects.get_or_create(name="Fuel")
        ExpenseAccount.objects.update(ledger_account=None)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("chart_of_accounts"), {"action": "import", "file": SimpleUploadedFile("a.csv", CSV.encode())}, follow=True)
        self.assertContains(r, "6 added")
        self.assertEqual(Account.objects.count(), 6)
        self.assertTrue(ChangeLog.objects.filter(label="Chart of accounts").exists())
        self.assertEqual(ExpenseAccount.objects.get(name="Fuel").ledger_account.name, "Fuel")

    def test_office_cannot_post_changes(self):
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("chart_of_accounts")).status_code, 200)
        r = self.client.post(reverse("chart_of_accounts"), {"action": "add", "name": "X", "kind": "asset"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Account.objects.filter(name="X").exists())

    def test_add_toggle_and_map(self):
        self.client.force_login(self.owner)
        url = reverse("chart_of_accounts")
        self.client.post(url, {"action": "add", "name": "Petty cash", "kind": "asset", "code": "1010"})
        self.assertTrue(Account.objects.filter(name="Petty cash").exists())
        self.client.post(url, {"action": "add", "name": "petty CASH", "kind": "asset"})
        self.assertEqual(Account.objects.filter(name__iexact="petty cash").count(), 1)
        self.client.post(url, {"action": "map", "role_bank": self.cash.pk, "role_income": self.sales.pk})
        self.assertEqual(AccountMap.objects.get(role="bank").account, self.cash)
        self.client.post(url, {"action": "map", "role_bank": self.fuel.pk})        # wrong kind is refused
        self.assertEqual(AccountMap.objects.get(role="bank").account, self.cash)
        self.client.post(url, {"action": "toggle", "account": self.cash.pk})        # in use for a role, so stays active
        self.cash.refresh_from_db()
        self.assertTrue(self.cash.active)
        self.client.post(url, {"action": "toggle", "account": self.fuel.pk})
        self.fuel.refresh_from_db()
        self.assertFalse(self.fuel.active)

    def test_map_locked_once_ledger_started(self):
        AccountMap.objects.create(role="bank", account=self.cash)
        other = Account.objects.create(name="Savings", kind="asset")
        b, _ = BrandSettings.objects.get_or_create(pk=1)
        b.ledger_start = date(2026, 1, 1)
        b.save()
        self.client.force_login(self.owner)
        self.client.post(reverse("chart_of_accounts"), {"action": "map", "role_bank": other.pk})
        self.assertEqual(AccountMap.objects.get(role="bank").account, self.cash)

    def test_trial_balance_page_shows_totals_and_bad_date(self):
        self.sale(12345)
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("trial_balance"))
        self.assertContains(r, "Balanced.")
        self.assertContains(r, "$123.45")
        self.assertEqual(self.client.get(reverse("trial_balance") + "?as_of=garbage").status_code, 200)
