"""Tests: month close, opening balances, accountant role, general ledger, accountant package (accounting F1 to F4)."""
# ruff: noqa
import io
import zipfile
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import accountant_export, books, close, financials, opening, posting
from ..models import BankImport, Account, BankAccount, BankTransaction, BrandSettings, ChangeLog, JournalEntry, MonthClose
from .test_posting_customers import CustomerBase


def prev_month_end(today):
    return today.replace(day=1) - timedelta(days=1)


class CloseBase(CustomerBase):
    def setUp(self):
        super().setUp()
        self.prev = prev_month_end(self.today)
        b = BrandSettings.objects.get(pk=1)
        b.ledger_start = self.prev.replace(day=1)                      # start of last month, so last month is finished and in range
        b.save()
        self.acct = self.staffer("accountant")


class CloseTests(CloseBase):
    def test_close_locks_logs_and_signs_off(self):
        self.assertEqual(close.next_to_close(), self.prev)
        rec = close.close(self.bookie, self.prev)
        self.assertEqual(books.locked_through(), self.prev)
        self.assertEqual(rec.closed_by, self.bookie)
        self.assertTrue(ChangeLog.objects.filter(model="monthclose").exists())
        self.assertIsNone(close.next_to_close())
        close.sign_off(self.acct, self.prev, "looks right")
        rec.refresh_from_db()
        self.assertEqual(rec.signed_off_by, self.acct)
        with self.assertRaises(ValidationError):
            close.sign_off(self.acct, self.prev)

    def test_permissions(self):
        with self.assertRaises(PermissionDenied):
            close.close(self.office, self.prev)
        with self.assertRaises(PermissionDenied):
            close.close(self.acct, self.prev)                          # accountant signs off, never closes
        close.close(self.bookie, self.prev)
        with self.assertRaises(PermissionDenied):
            close.sign_off(self.bookie, self.prev)
        with self.assertRaises(PermissionDenied):
            close.reopen(self.bookie, self.prev)
        with self.assertRaises(PermissionDenied):
            close.reopen(self.acct, self.prev)

    def test_reopen_removes_lock_and_signoff(self):
        close.close(self.bookie, self.prev)
        close.sign_off(self.acct, self.prev)
        close.reopen(self.owner, self.prev)
        self.assertEqual(books.locked_through(), self.prev.replace(day=1) - timedelta(days=1))
        self.assertFalse(MonthClose.objects.filter(month_end=self.prev).exists())
        with self.assertRaises(ValidationError):
            close.reopen(self.owner, self.prev)                        # not the latest lock any more

    def test_only_next_month_and_hard_checks(self):
        with self.assertRaises(ValidationError):
            close.close(self.bookie, self.prev - timedelta(days=40))   # out of order
        ba = BankAccount.objects.create(name="Arvest", account=self.bank)
        imp = BankImport.objects.create(bank_account=ba)
        BankTransaction.objects.create(bank_account=ba, imported=imp, fingerprint="x", date=self.prev, description="Deposit", amount_cents=500)
        with self.assertRaises(ValidationError):                       # unreviewed bank line is a hard stop
            close.close(self.bookie, self.prev)
        BankTransaction.objects.update(status=BankTransaction.Status.IGNORED)
        with self.assertRaises(ValidationError):                       # never reconciled: a warning, needs the tick
            close.close(self.bookie, self.prev)
        close.close(self.bookie, self.prev, acknowledged=True)
        self.assertIn("Acknowledged", MonthClose.objects.get(month_end=self.prev).note)

    def test_locked_month_blocks_manual_entries_in_it(self):
        close.close(self.bookie, self.prev)
        with self.assertRaises(ValidationError):
            posting.post_manual(self.bookie, self.prev, "late", [{"account": self.auto, "debit": 100}, {"account": self.bank, "credit": 100}])

    def test_two_step_for_accountant_and_page(self):
        self.assertTrue(books.needs_two_step(self.acct))
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("month_close"))
        self.assertContains(r, "Ready to close")
        r = self.client.post(reverse("month_close"), {"action": "close", "month": self.prev.isoformat()}, follow=True)
        self.assertContains(r, "is closed")
        self.client.force_login(self.acct)
        r = self.client.post(reverse("month_close"), {"action": "signoff", "month": self.prev.isoformat(), "note": "ok"}, follow=True)
        self.assertContains(r, "signed off")
        r = self.client.post(reverse("month_close"), {"action": "reopen", "month": self.prev.isoformat()}, follow=True)
        self.assertEqual(books.locked_through(), self.prev)            # accountant cannot reopen
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("month_close")).status_code, 200)


CSV = "Account,Debit,Credit\nArvest Checking,\"1,000.00\",\nAccounts Payable,,400.00\nSales,,600.00\nTotal,\"1,000.00\",\"1,000.00\"\n"


class OpeningTests(CloseBase):
    def test_parse_preview_post(self):
        p = opening.preview(CSV)
        self.assertTrue(p["balanced"])
        self.assertEqual((p["debit_total"], p["credit_total"]), (100000, 100000))
        e = opening.post(self.owner, self.prev.replace(day=1) - timedelta(days=1), CSV)
        self.assertEqual(e.source, "opening")
        self.assertEqual(self.bal(self.bank), 100000)
        self.assertEqual(len(opening.standing()), 1)
        with self.assertRaises(ValidationError):
            opening.post(self.owner, self.prev.replace(day=1) - timedelta(days=1), CSV)    # only one at a time
        self.assertTrue(ledger_ok())

    def test_rules(self):
        day = self.prev.replace(day=1) - timedelta(days=1)
        with self.assertRaises(PermissionDenied):
            opening.post(self.bookie, day, CSV)
        with self.assertRaises(ValidationError):
            opening.post(self.owner, self.prev.replace(day=1), CSV)                        # not before the start
        with self.assertRaises(ValidationError):
            opening.post(self.owner, day, CSV.replace("400.00", "300.00"))                 # unbalanced
        with self.assertRaises(ValidationError):
            opening.post(self.owner, day, CSV.replace("Sales", "Nonexistent"))             # unknown account
        self.assertEqual(JournalEntry.objects.filter(source="opening").count(), 0)

    def test_page(self):
        self.client.force_login(self.owner)
        day = (self.prev.replace(day=1) - timedelta(days=1)).isoformat()
        r = self.client.post(reverse("opening_balances"), {"action": "preview", "day": day, "text": CSV})
        self.assertContains(r, "Balanced")
        r = self.client.post(reverse("opening_balances"), {"action": "post", "day": day, "text": CSV}, follow=True)
        self.assertContains(r, "Posted JE-")
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.get(reverse("opening_balances")).status_code, 200)


def ledger_ok():
    from .. import ledger
    return ledger.trial_balance()["balanced"]


class AccountantRoleTests(CloseBase):
    def test_read_only_everywhere(self):
        a = self.acct
        for m in ("journalentry", "account", "bill", "invoice", "bankaccount", "reconciliation", "job"):
            self.assertTrue(a.has_perm(f"core.view_{m}"), m)
            self.assertFalse(a.has_perm(f"core.add_{m}"), m)
            self.assertFalse(a.has_perm(f"core.change_{m}"), m)
            self.assertFalse(a.has_perm(f"core.delete_{m}"), m)
        self.assertTrue(a.has_perm("core.change_monthclose"))
        self.assertFalse(a.has_perm("core.add_monthclose"))

    def test_pages(self):
        self.client.force_login(self.acct)
        for n in ("month_close", "general_ledger", "trial_balance", "profit_loss", "accountant_export", "journal_list"):
            self.assertEqual(self.client.get(reverse(n)).status_code, 200, n)
        self.assertEqual(self.client.get(reverse("journal_new")).status_code, 403)
        self.assertEqual(self.client.post(reverse("opening_balances"), {"action": "post"}).status_code, 403)


class GeneralLedgerAndExportTests(CloseBase):
    def test_general_ledger_running_balance(self):
        self.inv(100000)
        posting.post_manual(self.bookie, self.today, "fuel", [{"account": self.auto, "debit": 2500}, {"account": self.bank, "credit": 2500}])
        rep = financials.general_ledger(self.today, self.today)
        blk = {b["account"].name: b for b in rep["accounts"]}
        ar = blk["Accounts Receivable"]
        self.assertEqual((ar["opening"], ar["closing"]), (0, 100000))
        bank = blk["Arvest Checking"]
        self.assertEqual(bank["closing"], -2500)
        rep2 = financials.general_ledger(self.today + timedelta(days=1), self.today + timedelta(days=2), self.bank)
        self.assertEqual(rep2["accounts"][0]["opening"], -2500)
        self.assertIn("Closing balance", financials.general_ledger_csv(rep))

    def test_general_ledger_page_and_csv(self):
        self.inv(100000)
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("general_ledger"), {"preset": "this_month"})
        self.assertEqual(r.status_code, 200)
        r = self.client.get(reverse("general_ledger"), {"preset": "all", "csv": 1})
        self.assertEqual(r["Content-Type"], "text/csv")

    def test_export_zip(self):
        self.inv(100000)
        self.client.force_login(self.acct)
        r = self.client.get(reverse("accountant_export"), {"download": 1, "preset": "all"})
        self.assertEqual(r["Content-Type"], "application/zip")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        names = set(z.namelist())
        for n in ("README.txt", "chart_of_accounts.csv", "trial_balance.csv", "general_ledger.csv", "journal_entries.csv", "profit_and_loss.csv", "balance_sheet.csv",
                  "cash_flow.csv", "job_profit.csv", "bills.csv", "invoices.csv", "customer_payments.csv", "bank_lines.csv", "reconciliations.csv", "activity_log.csv"):
            self.assertIn(n, names)
        self.assertIn("Accounts Receivable", z.read("trial_balance.csv").decode())
        self.assertTrue(ChangeLog.objects.filter(model="books", label="Accounting package").exists())
        self.client.force_login(self.staffer("laborer"))
        self.assertEqual(self.client.get(reverse("accountant_export"), {"download": 1}).status_code, 403)


class MatcherTests(CloseBase):
    def test_quickbooks_style_names(self):
        a1 = Account.objects.create(name="Equipment", code="1250", kind="asset")
        a2 = Account.objects.create(name="Fuel", kind="expense")
        a3 = Account.objects.create(name="6115 Auto & Truck", kind="expense")
        a4 = Account.objects.create(name="COC - Auto & Truck", code="5370", kind="expense")
        m = opening.Matcher()
        self.assertEqual(m.find("1200-A All Assets:1250 Equipment"), a1)       # path, number matched to the chart's number
        self.assertEqual(m.find("6000 Stuff:6050 Fuel"), a2)                   # number unknown, name matches
        self.assertEqual(m.find("6115 Auto & Truck"), a3)
        self.assertEqual(m.find("5370 COC - Auto & Truck"), a4)
        self.assertIsNone(m.find("9999 Nothing Here"))
        self.assertEqual(m.find("Arvest Checking"), self.bank)                 # plain exact names still work
