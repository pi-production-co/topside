"""Tests: switching the ledger on and posting bills and bill payments (accounting C2)."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import bills, books, chart, ledger, posting
from ..models import Account, AccountMap, BrandSettings, ExpenseAccount, JournalEntry, JournalLine
from .test_bills import BillBase


class PostingBase(BillBase):
    def setUp(self):
        super().setUp()
        mk = lambda n, k: Account.objects.create(name=n, kind=k)       # noqa: E731
        self.bank, self.ap, self.ar, self.inc = mk("Arvest Checking", "asset"), mk("Accounts Payable", "liability"), mk("Accounts Receivable", "asset"), mk("Sales", "income")
        self.cogs, self.auto = mk("COC - Materials", "expense"), mk("Auto & Truck", "expense")
        for role, a in (("bank", self.bank), ("payable", self.ap), ("receivable", self.ar), ("income", self.inc)):
            AccountMap.objects.create(role=role, account=a)
        ExpenseAccount.objects.update(ledger_account=None)
        self.mat.ledger_account, self.fuel.ledger_account = self.cogs, self.auto
        self.mat.save()
        self.fuel.save()
        for ea in ExpenseAccount.objects.filter(ledger_account__isnull=True):       # the rest of the seeded list
            ea.ledger_account = self.auto
            ea.save()

    def on(self, day=None):
        return posting.enable(day or self.today - timedelta(days=30), self.owner)

    def bal(self, acct):
        return ledger.account_balance(acct)


class EnableTests(PostingBase):
    def test_blocked_until_roles_and_expense_links_done(self):
        AccountMap.objects.filter(role="bank").delete()
        self.assertTrue(any("Bank" in p for p in posting.problems()))
        with self.assertRaises(ValidationError):
            self.on()
        AccountMap.objects.create(role="bank", account=self.bank)
        ea = ExpenseAccount.objects.get(name="Rent")
        ea.ledger_account = None
        ea.save()
        self.assertTrue(any("Rent" in p for p in posting.problems()))
        with self.assertRaises(ValidationError):
            self.on()
        self.assertFalse(posting.is_on())

    def test_owner_only_once_not_future_not_in_locked_month(self):
        with self.assertRaises(PermissionDenied):
            posting.enable(self.today, self.bookie)
        with self.assertRaises(ValidationError):
            posting.enable(self.today + timedelta(days=1), self.owner)
        end = books.past_month_ends(1)[0]
        books.set_lock(end, self.owner)
        with self.assertRaises(ValidationError):
            posting.enable(end, self.owner)
        self.on(end + timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.on()

    def test_backfills_bills_and_payments_from_start_only(self):
        old = self.make(bill_date=self.today - timedelta(days=60))
        new = self.make(bill_date=self.today - timedelta(days=10), lines=[self.line(5000, job=self.job1)])
        bills.pay_bill(self.bookie, new, amount_cents=2000, method="check", paid_on=self.today - timedelta(days=5))
        voided = self.make(bill_date=self.today - timedelta(days=9))
        bills.void_bill(voided, self.owner, "dup")
        n = self.on(self.today - timedelta(days=30))
        self.assertEqual((n["bills"], n["payments"]), (1, 1))
        self.assertFalse(JournalEntry.objects.filter(source_key=f"bill:{old.pk}").exists())
        self.assertFalse(JournalEntry.objects.filter(source_key=f"bill:{voided.pk}").exists())
        self.assertEqual(self.bal(self.ap), 3000)
        self.assertEqual(self.bal(self.bank), -2000)
        self.assertTrue(ledger.trial_balance()["balanced"])

    def test_page_switch_on(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("chart_of_accounts"), {"action": "enable", "start": (self.today - timedelta(days=3)).isoformat()}, follow=True)
        self.assertContains(r, "The ledger is on from")
        self.assertTrue(posting.is_on())
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.post(reverse("chart_of_accounts"), {"action": "enable", "start": self.today.isoformat()}).status_code, 403)


class LiveTests(PostingBase):
    def setUp(self):
        super().setUp()
        self.on(self.today - timedelta(days=30))

    def test_bill_posts_expense_lines_with_job_and_payable(self):
        b = self.make(lines=[self.line(12550, job=self.job1), self.line(4500, self.fuel, desc="Gas")])
        e = JournalEntry.objects.get(source_key=f"bill:{b.pk}")
        self.assertEqual(e.source, "bill")
        self.assertEqual(self.bal(self.cogs), 12550)
        self.assertEqual(self.bal(self.auto), 4500)
        self.assertEqual(self.bal(self.ap), 17050)
        self.assertEqual(JournalLine.objects.get(entry=e, account=self.cogs).job, self.job1)
        self.assertEqual(e.created_by, self.bookie)

    def test_payment_moves_payable_to_bank_and_void_restores(self):
        b = self.make()
        p = bills.pay_bill(self.bookie, b, amount_cents=4000, method="card", paid_on=self.today)
        self.assertEqual((self.bal(self.ap), self.bal(self.bank)), (6000, -4000))
        bills.void_payment(p, self.owner, "wrong card")
        self.assertEqual((self.bal(self.ap), self.bal(self.bank)), (10000, 0))
        self.assertTrue(JournalEntry.objects.filter(reversal_of__source_key=f"billpay:{p.pk}").exists())

    def test_void_bill_reverses(self):
        b = self.make()
        bills.void_bill(b, self.owner, "entered twice")
        self.assertEqual((self.bal(self.cogs), self.bal(self.ap)), (0, 0))
        self.assertTrue(ledger.trial_balance()["balanced"])

    def test_quick_expense_posts_both(self):
        bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=2500, account=self.fuel, method="card")
        self.assertEqual((self.bal(self.auto), self.bal(self.ap), self.bal(self.bank)), (2500, 0, -2500))

    def test_bill_before_start_not_posted(self):
        b = self.make(bill_date=self.today - timedelta(days=45))
        self.assertFalse(JournalEntry.objects.filter(source_key=f"bill:{b.pk}").exists())
        bills.void_bill(b, self.owner, "x")                                   # nothing to reverse, still fine

    def test_unlinked_expense_account_refuses_the_bill_whole(self):
        ea = ExpenseAccount.objects.create(name="Brand new")
        before = (JournalEntry.objects.count(), self.supplier.bills.count())
        with self.assertRaises(ValidationError):
            self.make(lines=[self.line(500, ea)])
        self.assertEqual((JournalEntry.objects.count(), self.supplier.bills.count()), before)

    def test_inactive_ledger_account_refuses_the_bill(self):
        self.cogs.active = False
        self.cogs.save()
        with self.assertRaises(ValidationError):
            self.make()
        self.assertEqual(self.supplier.bills.count(), 0)

    def test_sub_bill_and_payment_post(self):
        b = self.make(subcontractor=self.sub, lines=[self.line(20000, wo=self.wo)])
        bills.pay_bill(self.bookie, b, amount_cents=20000, method="check", paid_on=self.today)
        self.assertEqual((self.bal(self.ap), self.bal(self.bank)), (0, -20000))


class LedgerOffTests(PostingBase):
    def test_nothing_posts_while_off(self):
        b = self.make()
        bills.pay_bill(self.bookie, b, amount_cents=100, method="cash", paid_on=self.today)
        self.assertEqual(JournalEntry.objects.count(), 0)
        bills.void_bill(self.make(), self.owner, "x")
        self.assertEqual(JournalEntry.objects.count(), 0)


class ExpenseLinkPageTests(PostingBase):
    def test_suggestions_and_save(self):
        ExpenseAccount.objects.update(ledger_account=None)
        Account.objects.create(name="Rent", kind="expense")
        Account.objects.create(name="Insurance Expense", kind="expense")
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("chart_of_accounts"))
        rent = ExpenseAccount.objects.get(name="Rent")
        self.assertContains(r, f'name="ea_{rent.pk}"')
        ins = ExpenseAccount.objects.get(name="Insurance")
        pick = Account.objects.get(name="Insurance Expense")
        self.assertEqual(chart.suggest(ins, list(Account.objects.filter(kind="expense"))), pick)
        self.client.post(reverse("chart_of_accounts"), {"action": "map_expense", f"ea_{ins.pk}": pick.pk})
        ins.refresh_from_db()
        self.assertEqual(ins.ledger_account, pick)
        self.client.post(reverse("chart_of_accounts"), {"action": "map_expense", f"ea_{ins.pk}": self.bank.pk})      # not an expense account
        ins.refresh_from_db()
        self.assertEqual(ins.ledger_account, pick)
