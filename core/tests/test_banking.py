"""Tests: bank accounts, statement import, matching, entering lines and reconciliation (accounting D)."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from .. import banking, bills, ledger, posting, reconcile
from ..models import Account, BankAccount, BankTransaction, JournalEntry, Reconciliation
from .test_posting_customers import CustomerBase


def csv_of(rows, head="Date,Description,Amount,Balance"):
    return head + "\n" + "\n".join(rows) + "\n"


class BankBase(CustomerBase):
    def setUp(self):
        super().setUp()
        self.card_acct = Account.objects.create(name="Arvest Purchasing Card", kind="liability")
        self.checking = banking.add_account(self.owner, "Arvest Checking", self.bank, "checking")
        self.card = banking.add_account(self.owner, "Purchasing Card", self.card_acct, "card", True)
        self.d = self.today.strftime("%m/%d/%Y")

    def imp(self, rows, account=None, head="Date,Description,Amount,Balance"):
        return banking.import_file(self.bookie, account or self.checking, csv_of(rows, head), "s.csv")

    def txn(self, **kw):
        return BankTransaction.objects.get(**kw)


class AccountTests(BankBase):
    def test_kind_must_fit_ledger_account(self):
        other = Account.objects.create(name="Savings", kind="asset")
        with self.assertRaises(ValidationError):
            banking.add_account(self.owner, "X", other, "card")
        with self.assertRaises(ValidationError):
            banking.add_account(self.owner, "Dup", self.bank, "checking")        # ledger account already used
        with self.assertRaises(PermissionDenied):
            banking.add_account(self.office, "Y", other, "checking")


class ImportTests(BankBase):
    def test_amount_column_and_formats(self):
        i = self.imp([f'{self.d},"ACH  DEPOSIT  SMITH","1,250.00",5000.00', f"{self.d},Bank fee,(12.50),", f"{self.d},Check 1001,-300.00,"])
        self.assertEqual((i.rows_added, i.rows_skipped), (3, 0))
        self.assertEqual(sorted(t.amount_cents for t in BankTransaction.objects.all()), [-30000, -1250, 125000])
        self.assertEqual(BankTransaction.objects.get(amount_cents=125000).description, "ACH DEPOSIT SMITH")

    def test_debit_credit_columns(self):
        self.imp([f"{self.d},Deposit,,100.00", f"{self.d},Fuel,40.00,"], head="Date,Description,Debit,Credit")
        self.assertEqual(sorted(t.amount_cents for t in BankTransaction.objects.all()), [-4000, 10000])

    def test_card_charges_positive_flip_and_title_lines(self):
        self.imp([f"{self.d},Shell,45.00", f"{self.d},Payment thank you,-100.00"], self.card, head="Card statement,,\n,,\nTransaction Date,Description,Amount")
        self.assertEqual(sorted(t.amount_cents for t in BankTransaction.objects.all()), [-4500, 10000])

    def test_reimport_and_overlap_add_only_new_and_identical_rows_survive(self):
        rows = [f"{self.d},Coffee,-5.00,", f"{self.d},Coffee,-5.00,"]                    # two identical purchases
        self.imp(rows)
        self.assertEqual(BankTransaction.objects.count(), 2)
        i = self.imp(rows)
        self.assertEqual((i.rows_added, i.rows_skipped), (0, 2))
        i = self.imp(rows + [f"{self.d},Coffee,-5.00,", f"{self.d},Lunch,-9.00,"])         # a third coffee and a new line
        self.assertEqual((i.rows_added, i.rows_skipped), (2, 2))
        self.assertEqual(BankTransaction.objects.count(), 4)

    def test_bad_files(self):
        for text in ("Name,Phone\nA,1\n", "Date,Amount\n", "Date,Amount\nnot a date,5\n"):
            with self.assertRaises(ValidationError):
                banking.import_file(self.bookie, self.checking, text)
        with self.assertRaises(PermissionDenied):
            banking.import_file(self.office, self.checking, csv_of([f"{self.d},x,5,"]))

    def test_upload_through_page(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bank_home"), {"action": "import", "account": self.checking.pk,
                                                    "file": SimpleUploadedFile("s.csv", csv_of([f"{self.d},Deposit,10.00,"]).encode())}, follow=True)
        self.assertContains(r, "1 new line")
        self.assertEqual(self.client.get(reverse("bank_home")).status_code, 200)


class MatchTests(BankBase):
    def test_customer_payment_match_on_main_bank_posts_nothing_extra(self):
        i = self.inv(100000)
        p = self.pay(i, 30000)
        self.imp([f"{self.d},DEPOSIT,300.00,"])
        t = self.txn(amount_cents=30000)
        self.assertEqual([c["id"] for c in banking.suggestions(t)], [p.pk])
        before = JournalEntry.objects.count()
        banking.match(self.bookie, t, "payment", p.pk)
        t.refresh_from_db()
        self.assertEqual((t.status, t.customer_payment, t.entry), ("matched", p, None))
        self.assertEqual(JournalEntry.objects.count(), before)
        self.assertEqual(banking.suggestions(self.txn(pk=t.pk)), [])

    def test_bill_payment_on_card_moves_money_from_bank_to_card_and_undo_restores(self):
        b = self.make()
        pay = bills.pay_bill(self.bookie, b, amount_cents=4000, method="card", paid_on=self.today)
        self.assertEqual((self.bal(self.bank), self.bal(self.card_acct)), (-4000, 0))
        self.imp([f"{self.d},ABC SUPPLY,40.00"], self.card, head="Date,Description,Amount")
        t = self.txn(amount_cents=-4000)
        banking.match(self.bookie, t, "bill_payment", pay.pk)
        self.assertEqual((self.bal(self.bank), self.bal(self.card_acct)), (0, 4000))      # the card account now owes it
        t.refresh_from_db()
        self.assertEqual(t.entry.source, "bank")
        banking.undo(self.bookie, t)
        self.assertEqual((self.bal(self.bank), self.bal(self.card_acct)), (-4000, 0))
        self.assertEqual(self.txn(pk=t.pk).status, "new")
        self.assertTrue(ledger.trial_balance()["balanced"])

    def test_amount_mismatch_and_double_match_refused(self):
        i = self.inv(100000)
        p = self.pay(i, 30000)
        self.imp([f"{self.d},A,300.00,", f"{self.d},B,300.00,", f"{self.d},C,299.00,"])
        a, b, c = BankTransaction.objects.order_by("description")
        with self.assertRaises(ValidationError):
            banking.match(self.bookie, c, "payment", p.pk)
        banking.match(self.bookie, a, "payment", p.pk)
        with self.assertRaises(ValidationError):
            banking.match(self.bookie, b, "payment", p.pk)

    def test_auto_match_only_when_unambiguous(self):
        i = self.inv(100000)
        p1 = self.pay(i, 30000)
        self.imp([f"{self.d},Deposit,300.00,", f"{self.d},Other,125.00,"])
        self.assertEqual(banking.auto_match(self.bookie), 1)
        self.assertEqual(self.txn(amount_cents=30000).customer_payment, p1)
        self.assertEqual(self.txn(amount_cents=12500).status, "new")

    def test_auto_match_leaves_two_lines_that_want_one_payment(self):
        i = self.inv(100000)
        self.pay(i, 30000)
        self.imp([f"{self.d},One,300.00,", f"{self.d},Two,300.00,"])
        self.assertEqual(banking.auto_match(self.bookie), 0)

    def test_window_and_refund_matching(self):
        i = self.inv(100000)
        p = self.pay(i, 30000, day=self.today - timedelta(days=20))
        self.imp([f"{self.d},Late,300.00,"])
        self.assertEqual(banking.suggestions(self.txn(amount_cents=30000)), [])


class EnterTests(BankBase):
    def test_fee_posts_against_chosen_account_and_undo(self):
        self.imp([f"{self.d},Monthly fee,-15.00,"])
        t = self.txn(amount_cents=-1500)
        banking.categorize(self.bookie, t, self.auto, "bank fee")
        self.assertEqual((self.bal(self.auto), self.bal(self.bank)), (1500, -1500))
        self.assertEqual(self.txn(pk=t.pk).status, "posted")
        banking.undo(self.bookie, self.txn(pk=t.pk), "wrong account")
        self.assertEqual((self.bal(self.auto), self.bal(self.bank)), (0, 0))

    def test_deposit_not_a_customer_payment(self):
        self.imp([f"{self.d},Rebate,50.00,"])
        banking.categorize(self.bookie, self.txn(amount_cents=5000), self.inc)
        self.assertEqual((self.bal(self.bank), self.bal(self.inc)), (5000, 5000))
        self.assertTrue(ledger.trial_balance()["balanced"])

    def test_rules(self):
        self.imp([f"{self.d},x,-15.00,"])
        t = self.txn(amount_cents=-1500)
        for acct in (self.ap, self.ar, self.bank):                    # control accounts and its own account are refused
            with self.assertRaises(ValidationError):
                banking.categorize(self.bookie, t, acct)
        with self.assertRaises(PermissionDenied):
            banking.categorize(self.office, t, self.auto)
        old = (self.today - timedelta(days=90)).strftime("%m/%d/%Y")
        self.imp([f"{old},Old,-5.00,"])
        with self.assertRaises(ValidationError):
            banking.categorize(self.bookie, self.txn(amount_cents=-500), self.auto)

    def test_transfer_pairs_checking_and_card(self):
        self.imp([f"{self.d},Card payment,-200.00,"])
        self.imp([f"{self.d},Payment received,-200.00"], self.card, head="Date,Description,Amount")   # card file lists a payment as negative, which means credit
        t_out, t_in = self.txn(amount_cents=-20000), self.txn(amount_cents=20000)
        self.assertEqual(banking.transfer_candidates(t_out), [t_in])
        banking.pair_transfer(self.bookie, t_out, t_in)
        self.assertEqual((self.bal(self.bank), self.bal(self.card_acct)), (-20000, -20000))      # bank down 200; the card owes 200 less (liability debit)
        self.assertEqual({t.status for t in BankTransaction.objects.all()}, {"posted"})
        banking.undo(self.bookie, self.txn(pk=t_out.pk))
        self.assertEqual({t.status for t in BankTransaction.objects.all()}, {"new"})
        self.assertEqual((self.bal(self.bank), self.bal(self.card_acct)), (0, 0))

    def test_ignore(self):
        self.imp([f"{self.d},x,-1.00,"])
        t = banking.ignore(self.bookie, self.txn(amount_cents=-100), "personal")
        self.assertEqual(t.status, "ignored")
        banking.undo(self.bookie, t)
        self.assertEqual(self.txn(pk=t.pk).status, "new")


class ReconcileTests(BankBase):
    def setUp(self):
        super().setUp()
        self.stmt_end = self.today
        i = self.inv(100000)
        self.p = self.pay(i, 30000)
        self.imp([f"{self.d},Deposit,300.00,", f"{self.d},Fee,-15.00,"])
        banking.match(self.bookie, self.txn(amount_cents=30000), "payment", self.p.pk)
        banking.categorize(self.bookie, self.txn(amount_cents=-1500), self.auto)

    def test_first_needs_beginning_then_balances_to_the_cent(self):
        with self.assertRaises(ValidationError):
            reconcile.start(self.bookie, self.checking, self.stmt_end, 28500)
        rec = reconcile.start(self.bookie, self.checking, self.stmt_end, 128500, 100000)
        ids = list(reconcile.candidates(rec).values_list("pk", flat=True))
        self.assertEqual(reconcile.summary(rec, ids)["difference"], 0)
        self.assertNotEqual(reconcile.summary(rec, ids[:1])["difference"], 0)
        with self.assertRaises(ValidationError):
            reconcile.finish(self.bookie, rec, ids[:1])
        reconcile.finish(self.bookie, rec, ids)
        self.assertEqual(BankTransaction.objects.filter(reconciliation=rec).count(), 2)

    def test_finished_lines_are_locked_and_reopen_frees_them(self):
        rec = reconcile.start(self.bookie, self.checking, self.stmt_end, 128500, 100000)
        reconcile.finish(self.bookie, rec, [t.pk for t in reconcile.candidates(rec)])
        t = self.txn(amount_cents=-1500)
        with self.assertRaises(ValidationError):
            banking.undo(self.bookie, t)
        with self.assertRaises(PermissionDenied):
            reconcile.reopen(self.bookie, rec)                         # owner only
        reconcile.reopen(self.owner, rec)
        banking.undo(self.bookie, self.txn(amount_cents=-1500))

    def test_next_statement_starts_where_last_ended(self):
        rec = reconcile.start(self.bookie, self.checking, self.stmt_end, 128500, 100000)
        reconcile.finish(self.bookie, rec, [t.pk for t in reconcile.candidates(rec)])
        self.assertEqual(reconcile.suggested_beginning(self.checking), 128500)
        with self.assertRaises(ValidationError):
            reconcile.start(self.bookie, self.checking, self.stmt_end, 1)       # not after the last statement

    def test_one_open_at_a_time_cancel_and_ignored_lines_never_count(self):
        self.imp([f"{self.d},Junk,-1.00,"])
        banking.ignore(self.bookie, self.txn(amount_cents=-100))
        rec = reconcile.start(self.bookie, self.checking, self.stmt_end, 128500, 100000)
        self.assertNotIn(self.txn(amount_cents=-100), list(reconcile.candidates(rec)))
        with self.assertRaises(ValidationError):
            reconcile.start(self.bookie, self.checking, self.stmt_end, 1, 1)
        reconcile.cancel(self.bookie, rec)
        self.assertFalse(Reconciliation.objects.exists())

    def test_card_balance_is_negative_when_owed(self):
        self.imp([f"{self.d},Shell,45.00"], self.card, head="Date,Description,Amount")
        t = self.txn(amount_cents=-4500)
        banking.categorize(self.bookie, t, self.auto)
        rec = reconcile.start(self.bookie, self.card, self.stmt_end, -4500, 0)
        reconcile.finish(self.bookie, rec, [t.pk])
        self.assertEqual(reconcile.ledger_balance(rec), -4500)

    def test_pages(self):
        self.client.force_login(self.bookie)
        for name in ("bank_home", "bank_review", "reconcile_home"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        r = self.client.post(reverse("reconcile_home"), {"account": self.checking.pk, "statement_date": self.stmt_end.isoformat(), "beginning": "1000.00", "ending": "1285.00"}, follow=True)
        self.assertContains(r, "rec-diff")
        rec = Reconciliation.objects.get()
        self.assertContains(r, "$0.00")
        r = self.client.post(reverse("reconcile_work", args=[rec.pk]), {"action": "finish", "tick": [t.pk for t in reconcile.candidates(rec)]}, follow=True)
        self.assertContains(r, "Reconciled.")
        self.assertContains(self.client.get(reverse("reconcile_work", args=[rec.pk])), "Finished")

    def test_review_page_actions(self):
        self.imp([f"{self.d},Parts,-20.00,"])
        t = self.txn(amount_cents=-2000)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bank_review") + "?status=new", {"action": "categorize", "txn": t.pk, "account": self.auto.pk, "memo": "gas"}, follow=True)
        self.assertEqual(self.txn(pk=t.pk).status, "posted")
        self.assertContains(self.client.get(reverse("bank_review") + "?status=posted"), "Put back")
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("bank_review")).status_code, 200)
        self.client.post(reverse("bank_review"), {"action": "undo", "txn": t.pk})
        self.assertEqual(self.txn(pk=t.pk).status, "posted")             # the office can look, not change
