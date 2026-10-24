"""Tests: bills, the A/P list and voiding (accounting A2)."""
# ruff: noqa
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from .. import books, bills, payables
from ..models import Bill, BillLine, ChangeLog, ExpenseAccount, MaterialOrder, SubPayment, SubWorkOrder, Subcontractor, Supplier
from .common import PhotoBase


class BillBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.owner = self.staffer("owner")
        self.bookie = self.staffer("bookkeeper")
        self.supplier = Supplier.objects.create(name="ABC Supply")
        self.sub = Subcontractor.objects.create(company="Roof Pros")
        self.wo = SubWorkOrder.objects.create(job=self.job1, subcontractor=self.sub, scope="Install", agreed_squares=Decimal("10"), rate_per_square_cents=20000)
        self.mat = ExpenseAccount.objects.get(name="Materials")
        self.fuel = ExpenseAccount.objects.get(name="Fuel")
        self.today = timezone.localdate()

    def line(self, cents=10000, account=None, job=None, desc="Shingles", wo=None):
        return {"description": desc, "account": account or self.mat, "job": job, "work_order": wo, "amount_cents": cents}

    def make(self, user=None, **kw):
        kw.setdefault("supplier", None if kw.get("subcontractor") else self.supplier)
        kw.setdefault("bill_date", self.today)
        kw.setdefault("lines", [self.line(wo=self.wo)] if kw.get("subcontractor") else [self.line()])
        return bills.create_bill(user or self.bookie, **kw)


class CreateRuleTests(BillBase):
    def test_creates_bill_with_lines_total_and_due_date_from_terms(self):
        b = self.make(terms="net30", lines=[self.line(12550, job=self.job1), self.line(4500, self.fuel, desc="Gas")])
        self.assertEqual(b.total_cents, 17050)
        self.assertEqual(b.balance_cents, 17050)
        self.assertEqual(b.due_date, self.today + timedelta(days=30))
        self.assertEqual(b.lines.count(), 2)
        self.assertEqual(b.created_by, self.bookie)

    def test_explicit_due_date_wins_and_cannot_precede_bill_date(self):
        b = self.make(due_date=self.today + timedelta(days=3))
        self.assertEqual(b.due_date, self.today + timedelta(days=3))
        with self.assertRaises(ValidationError):
            self.make(due_date=self.today - timedelta(days=1))

    def test_exactly_one_vendor(self):
        with self.assertRaises(ValidationError):
            bills.create_bill(self.bookie, bill_date=self.today, lines=[self.line()])
        with self.assertRaises(ValidationError):
            bills.create_bill(self.bookie, supplier=self.supplier, subcontractor=self.sub, bill_date=self.today, lines=[self.line()])
        b = self.make(subcontractor=self.sub)
        self.assertEqual(b.vendor_name, "Roof Pros")

    def test_database_refuses_a_bill_with_two_vendors(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Bill.objects.create(supplier=self.supplier, subcontractor=self.sub, bill_date=self.today, due_date=self.today)

    def test_needs_lines_with_account_and_positive_amount(self):
        with self.assertRaises(ValidationError):
            self.make(lines=[])
        with self.assertRaises(ValidationError):
            self.make(lines=[self.line(0)])
        self.fuel.active = False
        self.fuel.save()
        with self.assertRaises(ValidationError):
            self.make(lines=[self.line(500, self.fuel)])

    def test_locked_month_is_refused(self):
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        with self.assertRaises(ValidationError):
            self.make(bill_date=books.past_month_ends(1)[0])
        self.assertEqual(Bill.objects.count(), 0)
        self.make(bill_date=self.today)

    def test_same_vendor_cannot_enter_the_same_invoice_number_twice(self):
        self.make(bill_number="INV-77")
        with self.assertRaises(ValidationError):
            self.make(bill_number="inv-77")
        self.make(bill_number="INV-77", subcontractor=self.sub)      # a different vendor may reuse the number
        self.make(bill_number="")
        self.make(bill_number="")                                     # blank numbers never clash

    def test_voided_bill_does_not_block_re_entry(self):
        b = self.make(bill_number="INV-9")
        bills.void_bill(b, self.bookie, "typo")
        self.make(bill_number="INV-9")

    def test_po_must_belong_to_the_supplier(self):
        other = Supplier.objects.create(name="Other Co")
        po = MaterialOrder.objects.create(job=self.job1, supplier=other, status="placed")
        with self.assertRaises(ValidationError):
            self.make(purchase_order=po)
        mine = MaterialOrder.objects.create(job=self.job1, supplier=self.supplier, status="placed")
        self.assertEqual(self.make(purchase_order=mine).purchase_order, mine)
        self.make(purchase_order=mine)                                # a second bill on the same order is allowed
        with self.assertRaises(ValidationError):
            self.make(purchase_order=mine, subcontractor=self.sub, supplier=None)

    def test_permission_required(self):
        with self.assertRaises(PermissionDenied):
            self.make(user=self.dispatch)
        with self.assertRaises(PermissionDenied):
            self.make(user=self.office)                               # office can view bills, not add them

    def test_entry_is_logged_and_shows_on_the_single_job(self):
        b = self.make(lines=[self.line(500, job=self.job1)])
        row = ChangeLog.objects.get(model="bill", object_id=b.pk)
        self.assertEqual(row.job, self.job1)
        self.assertIn("$5.00", row.changes[0]["new"])


class VoidTests(BillBase):
    def test_void_keeps_the_bill_and_zeroes_what_is_owed(self):
        b = self.make()
        bills.void_bill(b, self.bookie, "Entered twice")
        b.refresh_from_db()
        self.assertEqual(b.status, "void")
        self.assertEqual(b.void_reason, "Entered twice")
        self.assertEqual(b.voided_by, self.bookie)
        self.assertEqual(b.balance_cents, 0)
        self.assertEqual(b.total_cents, 10000)
        self.assertEqual(BillLine.objects.filter(bill=b).count(), 1)

    def test_needs_a_reason_and_cannot_void_twice(self):
        b = self.make()
        with self.assertRaises(ValidationError):
            bills.void_bill(b, self.bookie, "  ")
        bills.void_bill(b, self.bookie, "dup")
        with self.assertRaises(ValidationError):
            bills.void_bill(b, self.bookie, "again")

    def test_locked_month_blocks_void(self):
        b = self.make(bill_date=books.past_month_ends(2)[1])
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        with self.assertRaises(ValidationError):
            bills.void_bill(b, self.owner, "late")
        b.refresh_from_db()
        self.assertEqual(b.status, "open")

    def test_void_needs_change_permission(self):
        b = self.make()
        with self.assertRaises(PermissionDenied):
            bills.void_bill(b, self.office, "no")


class PayablesTests(BillBase):
    def test_buckets_and_totals(self):
        t = self.today
        self.make(bill_date=t - timedelta(days=40), terms="net30", lines=[self.line(10000)], bill_number="a")      # 10 days late
        self.make(bill_date=t - timedelta(days=100), terms="net30", lines=[self.line(20000)], bill_number="b")     # 70 days late
        self.make(bill_date=t, terms="receipt", lines=[self.line(5000)], bill_number="c")                          # due today: upcoming
        self.make(bill_date=t, terms="net60", lines=[self.line(7000)], bill_number="d")                            # later
        gone = self.make(bill_date=t - timedelta(days=50), lines=[self.line(99999)], bill_number="e")
        bills.void_bill(gone, self.bookie, "dup")
        p = payables.build(t)
        self.assertEqual(p["owed_cents"], 42000)
        self.assertEqual(p["overdue_cents"], 30000)
        by = {a["label"]: a["cents"] for a in p["aging"]}
        self.assertEqual(by["1-30 days late"], 10000)
        self.assertEqual(by["61-90 days late"], 20000)
        self.assertEqual([r["number"] for r in p["overdue"]], ["b", "a"])
        self.assertEqual([r["number"] for r in p["upcoming"]], ["c"])
        self.assertEqual([r["number"] for r in p["later"]], ["d"])
        self.assertEqual(p["by_vendor"][0]["cents"], 42000)

    def test_sub_bills_are_marked_as_subcontractors(self):
        self.make(subcontractor=self.sub, bill_date=self.today - timedelta(days=45))
        self.assertEqual(payables.build()["overdue"][0]["kind"], "Subcontractor")


class ScreenTests(BillBase):
    def post_data(self, **over):
        d = {"vendor": f"s:{self.supplier.pk}", "bill_number": "X1", "bill_date": self.today.isoformat(), "terms": "net30", "due_date": "", "memo": "",
             "purchase_order": "", "line_desc": ["Shingles", "", ""], "line_account": [str(self.mat.pk), "", ""], "line_job": [self.job1.job_number, "", ""],
             "line_amount": ["1,250.00", "", ""]}
        d.update(over)
        return d

    def test_entering_a_bill_from_the_screen(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bill_new"), self.post_data(), follow=True)
        self.assertContains(r, "Bill entered")
        b = Bill.objects.get()
        self.assertEqual(b.total_cents, 125000)
        self.assertEqual(b.lines.get().job, self.job1)

    def test_errors_keep_what_was_typed(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bill_new"), self.post_data(line_account=["", "", ""]))
        self.assertContains(r, "bill-error")
        self.assertContains(r, "choose an expense account")
        self.assertContains(r, 'value="X1"')
        self.assertEqual(Bill.objects.count(), 0)

    def test_unknown_job_number_is_explained(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bill_new"), self.post_data(line_job=["NOPE-1", "", ""]))
        self.assertContains(r, "no job has the number NOPE-1")

    def test_office_can_see_but_not_enter(self):
        self.make()
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("payables")), "Bills owed")
        self.assertNotContains(self.client.get(reverse("payables")), "bill-add")
        self.assertEqual(self.client.get(reverse("bill_new")).status_code, 403)

    def test_dispatcher_sees_nothing(self):
        self.client.force_login(self.dispatch)
        self.assertEqual(self.client.get(reverse("payables")).status_code, 403)

    def test_list_and_detail_pages_render(self):
        b = self.make(bill_date=self.today - timedelta(days=45), lines=[self.line(2500, job=self.job1)])
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("payables")), "ABC Supply")
        r = self.client.get(reverse("bill_detail", args=[b.pk]))
        self.assertContains(r, "$25.00")
        self.assertContains(r, "bill-void-form")

    def test_void_from_the_screen(self):
        b = self.make()
        self.client.force_login(self.bookie)
        self.client.post(reverse("bill_void", args=[b.pk]), {"reason": ""}, follow=True)
        b.refresh_from_db()
        self.assertEqual(b.status, "open")
        r = self.client.post(reverse("bill_void", args=[b.pk]), {"reason": "wrong vendor"}, follow=True)
        self.assertContains(r, "bill-void-note")
        b.refresh_from_db()
        self.assertEqual(b.status, "void")

    def test_void_form_hidden_when_month_locked(self):
        b = self.make(bill_date=books.past_month_ends(2)[1])
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("bill_detail", args=[b.pk])), "locked month")


from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from ..models import BillPayment  # noqa: E402
from .common import upload_of  # noqa: E402


class PayTests(BillBase):
    def pay(self, bill, cents, user=None, **kw):
        kw.setdefault("method", "check")
        kw.setdefault("paid_on", self.today)
        return bills.pay_bill(user or self.bookie, bill, amount_cents=cents, **kw)

    def test_partial_then_full_payment_clears_the_balance(self):
        b = self.make(lines=[self.line(10000)])
        self.pay(b, 4000, reference="1001")
        b = Bill.objects.get(pk=b.pk)
        self.assertEqual((b.paid_cents, b.balance_cents), (4000, 6000))
        self.pay(b, 6000)
        b = Bill.objects.get(pk=b.pk)
        self.assertEqual(b.balance_cents, 0)
        self.assertEqual(payables.build()["owed_cents"], 0)

    def test_cannot_overpay_or_pay_nothing_or_bad_method(self):
        b = self.make(lines=[self.line(10000)])
        for cents, method in ((10001, "check"), (0, "check"), (500, "bitcoin")):
            with self.assertRaises(ValidationError):
                self.pay(b, cents, method=method)
        self.assertEqual(BillPayment.objects.count(), 0)

    def test_cannot_pay_before_the_bill_date_or_in_a_locked_month(self):
        b = self.make(bill_date=books.past_month_ends(3)[2] + timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.pay(b, 100, paid_on=b.bill_date - timedelta(days=1))
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        with self.assertRaises(ValidationError):
            self.pay(b, 100, paid_on=books.past_month_ends(1)[0])
        self.pay(b, 100, paid_on=self.today)

    def test_void_bill_refused_while_payments_stand(self):
        b = self.make()
        p = self.pay(b, 2500)
        with self.assertRaises(ValidationError):
            bills.void_bill(Bill.objects.get(pk=b.pk), self.bookie, "x")
        bills.void_payment(p, self.bookie, "bounced")
        bills.void_bill(Bill.objects.get(pk=b.pk), self.bookie, "x")

    def test_void_payment_brings_the_balance_back(self):
        b = self.make(lines=[self.line(10000)])
        p = self.pay(b, 10000)
        bills.void_payment(p, self.bookie, "wrong check")
        b = Bill.objects.get(pk=b.pk)
        self.assertEqual(b.balance_cents, 10000)
        p.refresh_from_db()
        self.assertEqual((p.status, p.void_reason, p.voided_by), ("void", "wrong check", self.bookie))
        with self.assertRaises(ValidationError):
            bills.void_payment(p, self.bookie, "again")
        with self.assertRaises(ValidationError):
            bills.void_payment(self.pay(b, 100), self.bookie, "")

    def test_void_payment_blocked_in_locked_month(self):
        b = self.make(bill_date=books.past_month_ends(2)[1])
        p = self.pay(b, 100, paid_on=books.past_month_ends(2)[1])
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        with self.assertRaises(ValidationError):
            bills.void_payment(p, self.owner, "late")

    def test_permissions(self):
        b = self.make()
        with self.assertRaises(PermissionDenied):
            self.pay(b, 100, user=self.office)
        p = self.pay(b, 100)
        with self.assertRaises(PermissionDenied):
            bills.void_payment(p, self.office, "no")

    def test_voided_bill_takes_no_payment(self):
        b = self.make()
        bills.void_bill(b, self.bookie, "dup")
        with self.assertRaises(ValidationError):
            self.pay(Bill.objects.get(pk=b.pk), 100)

    def test_payments_are_logged(self):
        b = self.make(lines=[self.line(10000, job=self.job1)])
        self.pay(b, 2500, reference="CK 12")
        notes = [r.changes[0]["new"] for r in ChangeLog.objects.filter(model="bill", object_id=b.pk)]
        self.assertTrue(any("Paid $25.00 by check (CK 12)" in n for n in notes))


class QuickExpenseTests(BillBase):
    def test_makes_a_paid_bill_in_one_step(self):
        b = bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=4210, account=self.fuel, method="card", description="Gas", reference="4242")
        b = Bill.objects.get(pk=b.pk)
        self.assertEqual((b.total_cents, b.balance_cents, b.terms, b.due_date), (4210, 0, "receipt", self.today))
        self.assertEqual(b.payments.get().reference, "4242")
        self.assertEqual(payables.build()["owed_cents"], 0)

    def test_new_vendor_name_creates_or_reuses_a_supplier(self):
        b = bills.quick_expense(self.bookie, new_vendor="Home Depot", on=self.today, amount_cents=1000, account=self.mat, method="card")
        self.assertEqual(b.supplier.name, "Home Depot")
        b2 = bills.quick_expense(self.bookie, new_vendor="home depot", on=self.today, amount_cents=500, account=self.mat, method="cash")
        self.assertEqual(b2.supplier, b.supplier)
        self.assertEqual(Supplier.objects.filter(name__iexact="home depot").count(), 1)

    def test_needs_a_vendor_and_a_positive_amount(self):
        with self.assertRaises(ValidationError):
            bills.quick_expense(self.bookie, on=self.today, amount_cents=100, account=self.mat, method="card")
        with self.assertRaises(ValidationError):
            bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=0, account=self.mat, method="card")

    def test_receipt_photo_is_kept_and_bad_files_refused(self):
        b = bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=900, account=self.mat, method="card", receipt=upload_of())
        self.assertTrue(b.receipt.name.startswith("receipts/"))
        with self.assertRaises(ValidationError):
            bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=900, account=self.mat, method="card",
                                receipt=SimpleUploadedFile("x.jpg", b"not a picture", content_type="image/jpeg"))
        self.assertEqual(Bill.objects.count(), 1)

    def test_locked_month_leaves_nothing_behind(self):
        books.set_lock(books.past_month_ends(1)[0], self.owner)
        with self.assertRaises(ValidationError):
            bills.quick_expense(self.bookie, new_vendor="Brand New Co", on=books.past_month_ends(1)[0], amount_cents=900, account=self.mat, method="card")
        self.assertEqual(Bill.objects.count(), 0)
        self.assertFalse(Supplier.objects.filter(name="Brand New Co").exists())

    def test_office_cannot(self):
        with self.assertRaises(PermissionDenied):
            bills.quick_expense(self.office, supplier=self.supplier, on=self.today, amount_cents=100, account=self.mat, method="card")


class PayScreenTests(BillBase):
    def test_pay_screen_records_a_payment(self):
        b = self.make(lines=[self.line(10000)])
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("bill_pay", args=[b.pk]))
        self.assertContains(r, 'value="100.00"')
        r = self.client.post(reverse("bill_pay", args=[b.pk]), {"method": "ach", "amount": "40.00", "date": self.today.isoformat(), "reference": "R1"}, follow=True)
        self.assertContains(r, "Payment of 40.00 recorded")
        self.assertEqual(Bill.objects.get(pk=b.pk).balance_cents, 6000)

    def test_overpay_shows_the_message(self):
        b = self.make(lines=[self.line(10000)])
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("bill_pay", args=[b.pk]), {"method": "ach", "amount": "500", "date": self.today.isoformat()})
        self.assertContains(r, "more than the $100.00 still owed")

    def test_void_payment_from_the_screen(self):
        b = self.make(lines=[self.line(10000)])
        p = bills.pay_bill(self.bookie, b, amount_cents=10000, method="check", paid_on=self.today)
        self.client.force_login(self.bookie)
        self.client.post(reverse("bill_payment_void", args=[p.pk]), {"reason": "typo"}, follow=True)
        p.refresh_from_db()
        self.assertEqual(p.status, "void")
        self.assertContains(self.client.get(reverse("bill_detail", args=[b.pk])), "bill-pay-btn")

    def test_quick_expense_screen_with_receipt(self):
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("quick_expense")), "Receipt photo")
        r = self.client.post(reverse("quick_expense"), {"vendor": "", "new_vendor": "Shell", "date": self.today.isoformat(), "amount": "38.50", "account": self.fuel.pk,
                                                        "job": "", "description": "Truck 3", "method": "card", "reference": "", "receipt": upload_of()}, follow=True)
        self.assertContains(r, "Expense saved")
        b = Bill.objects.get()
        self.assertEqual((b.total_cents, b.balance_cents), (3850, 0))
        self.assertContains(r, "bill-receipt")
        self.assertEqual(self.client.get(b.receipt.url).status_code, 200)

    def test_receipt_files_are_not_served_to_logins_without_bill_access(self):
        b = bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=900, account=self.mat, method="card", receipt=upload_of())
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(b.receipt.url).status_code, 404)
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.get(b.receipt.url).status_code, 200)

    def test_office_sees_no_pay_buttons(self):
        b = self.make()
        self.client.force_login(self.office)
        self.assertNotContains(self.client.get(reverse("bill_detail", args=[b.pk])), "bill-pay-btn")
        self.assertEqual(self.client.get(reverse("bill_pay", args=[b.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("quick_expense")).status_code, 403)


class SubBillTests(BillBase):
    def sub_bill(self, cents=100000, wo=None, **kw):
        return self.make(subcontractor=self.sub, lines=[self.line(cents, desc="Install", wo=wo or self.wo)], **kw)

    def test_sub_bill_lines_must_name_that_subs_work_order(self):
        with self.assertRaises(ValidationError):
            self.make(subcontractor=self.sub, lines=[self.line(500)])
        other = Subcontractor.objects.create(company="Other Roofers")
        wo2 = SubWorkOrder.objects.create(job=self.job1, subcontractor=other, scope="Tearoff", agreed_squares=Decimal("5"), rate_per_square_cents=10000)
        with self.assertRaises(ValidationError):
            self.make(subcontractor=self.sub, lines=[self.line(500, wo=wo2)])
        with self.assertRaises(ValidationError):
            self.make(lines=[self.line(500, wo=self.wo)])             # a supplier bill cannot name a work order

    def test_sub_bill_line_takes_the_work_orders_job(self):
        b = self.sub_bill()
        self.assertEqual(b.lines.get().job, self.job1)

    def test_sub_cost_counts_when_billed_and_never_twice_when_paid(self):
        b = self.sub_bill(100000)
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 100000)    # accrual: owed as soon as the sub bills us
        bills.pay_bill(self.bookie, b, amount_cents=60000, method="check", paid_on=self.today, reference="2001")
        sp = SubPayment.objects.get()
        self.assertEqual((sp.work_order, sp.amount_cents, sp.kind, sp.reference), (self.wo, 60000, "draw", "2001"))
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 100000)    # paying does not add the same money again
        bills.pay_bill(self.bookie, Bill.objects.get(pk=b.pk), amount_cents=40000, method="check", paid_on=self.today)
        s = self.job1.cost_summary()
        self.assertEqual((s["sub_labor_cents"], s["other_costs_cents"]), (100000, 0))

    def test_voiding_a_sub_bill_takes_its_cost_off_the_job(self):
        b = self.sub_bill(100000)
        bills.void_bill(b, self.bookie, "dup")
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 0)

    def test_money_paid_to_subs_outside_bills_still_counts_as_paid(self):
        SubPayment.objects.create(work_order=self.wo, kind="draw", amount_cents=50000, paid_at=self.today)
        SubPayment.objects.create(work_order=self.wo, kind="chargeback", amount_cents=5000, paid_at=self.today)
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 45000)
        self.sub_bill(20000)
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 65000)

    def test_profit_report_uses_the_same_bill_rules(self):
        from .. import profit
        from ..models import MaterialOrderLine
        self.job1.sold_at = self.today
        self.job1.save()
        o = MaterialOrder.objects.create(job=self.job1, supplier=self.supplier, status="placed")
        MaterialOrderLine.objects.create(order=o, description="Shingles", quantity=Decimal("10"), unit_cost_cents=10000)
        self.make(purchase_order=o, lines=[self.line(95000)], bill_number="m1")
        self.make(lines=[self.line(2500, self.fuel, job=self.job1)], bill_number="f1")
        self.sub_bill(40000)
        rows = profit.build({"basis": "sold", "period": "all"})["rows"]
        row = next(r for r in rows if r["id"] == self.job1.pk)
        s = self.job1.cost_summary()
        self.assertEqual(s["total_cost_cents"], 95000 + 2500 + 40000)
        self.assertEqual(row["cost"], s["total_cost_cents"])
        self.assertEqual((row["materials"], row["subs"]), (95000, 40000))

    def test_voiding_the_payment_removes_the_sub_payments(self):
        b = self.sub_bill(100000)
        p = bills.pay_bill(self.bookie, b, amount_cents=100000, method="check", paid_on=self.today)
        bills.void_payment(p, self.bookie, "wrong sub")
        self.assertEqual(SubPayment.objects.count(), 0)
        self.assertEqual(self.job1.cost_summary()["sub_labor_cents"], 100000)     # the bill is still owed, so the cost stays

    def test_unbilled_completed_work_shows_until_billed(self):
        self.wo.status = "complete"
        self.wo.save()
        rows = payables.unbilled_subs()
        self.assertEqual([r["owed_cents"] for r in rows], [200000])
        SubPayment.objects.create(work_order=self.wo, kind="draw", amount_cents=50000, paid_at=self.today)       # paid the old way
        self.assertEqual(payables.unbilled_subs()[0]["owed_cents"], 150000)
        self.sub_bill(150000)
        self.assertEqual(payables.unbilled_subs(), [])
        self.wo.status = "accepted"
        self.wo.save()
        self.assertEqual(payables.unbilled_subs(), [])

    def test_voiding_a_bill_puts_the_work_back_on_the_unbilled_list(self):
        self.wo.status = "complete"
        self.wo.save()
        b = self.sub_bill(200000)
        self.assertEqual(payables.unbilled_subs(), [])
        bills.void_bill(b, self.bookie, "dup")
        self.assertEqual(len(payables.unbilled_subs()), 1)

    def test_screen_prefills_from_the_unbilled_list(self):
        self.wo.status = "complete"
        self.wo.save()
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("payables"))
        self.assertContains(r, "Subs finished, no bill yet")
        r = self.client.get(reverse("bill_new") + f"?wo={self.wo.pk}")
        self.assertContains(r, 'value="2000.00"')
        self.assertContains(r, f'<option value="c:{self.sub.pk}" selected>')

    def test_entering_a_sub_bill_on_the_screen(self):
        self.client.force_login(self.bookie)
        acct = ExpenseAccount.objects.get(name="Subcontractor labor")
        r = self.client.post(reverse("bill_new"), {"vendor": f"c:{self.sub.pk}", "bill_number": "S1", "bill_date": self.today.isoformat(), "terms": "net15", "due_date": "",
                                                  "memo": "", "purchase_order": "", "line_desc": ["Install", ""], "line_account": [str(acct.pk), ""], "line_job": ["", ""],
                                                  "line_wo": [str(self.wo.pk), ""], "line_amount": ["2,000.00", ""]}, follow=True)
        self.assertContains(r, "Bill entered")
        self.assertEqual(Bill.objects.get().lines.get().work_order, self.wo)


class JobCostTests(BillBase):
    def order(self, cost=100000, status="placed", job=None):
        o = MaterialOrder.objects.create(job=job or self.job1, supplier=self.supplier, status=status, po_number="P1")
        from ..models import MaterialOrderLine
        MaterialOrderLine.objects.create(order=o, description="Shingles", quantity=Decimal("10"), unit_cost_cents=cost // 10)
        return o

    def mats(self, job=None):
        return (job or self.job1).cost_summary()["materials_cents"]

    def test_unbilled_order_counts_as_ordered(self):
        self.order(100000)
        self.assertEqual(self.mats(), 100000)

    def test_bill_replaces_the_order_amount(self):
        o = self.order(100000)
        self.make(purchase_order=o, lines=[self.line(95000, job=self.job1)])
        self.assertEqual(self.mats(), 95000)
        self.make(purchase_order=o, lines=[self.line(3000)], bill_number="2")       # a second bill on the same order: both count, still replacing
        self.assertEqual(self.mats(), 98000)

    def test_voiding_the_bill_puts_the_order_back(self):
        o = self.order(100000)
        b = self.make(purchase_order=o, lines=[self.line(95000)])
        bills.void_bill(b, self.bookie, "dup")
        self.assertEqual(self.mats(), 100000)

    def test_bill_lines_coded_elsewhere_do_not_replace_this_jobs_order(self):
        o = self.order(100000)
        self.make(purchase_order=o, lines=[self.line(60000, job=self.job1), self.line(40000, job=self.job2)])
        self.assertEqual(self.mats(self.job1), 60000)
        self.assertEqual(self.job2.cost_summary()["other_costs_cents"], 40000)

    def test_unlinked_job_coded_lines_add_on_top(self):
        self.order(100000)
        self.make(lines=[self.line(2500, self.fuel, job=self.job1), self.line(999)], bill_number="x")
        s = self.job1.cost_summary()
        self.assertEqual((s["materials_cents"], s["other_costs_cents"], s["total_cost_cents"]), (100000, 2500, 102500))

    def test_draft_orders_and_other_jobs_are_left_alone(self):
        self.order(100000, status="draft")
        self.make(lines=[self.line(700, job=self.job2)])
        self.assertEqual(self.job1.cost_summary()["total_cost_cents"], 0)

    def test_quick_expense_coded_to_a_job_counts(self):
        bills.quick_expense(self.bookie, supplier=self.supplier, on=self.today, amount_cents=4500, account=self.fuel, method="card", job=self.job1)
        self.assertEqual(self.job1.cost_summary()["other_costs_cents"], 4500)

    def test_po_rows_show_ordered_vs_billed(self):
        from .. import job_bill_cost
        o = self.order(100000)
        o2 = self.order(50000)
        self.make(purchase_order=o, lines=[self.line(95000)])
        rows = {r["order"].pk: r for r in job_bill_cost.po_rows(self.job1)}
        self.assertEqual((rows[o.pk]["ordered_cents"], rows[o.pk]["billed_cents"], rows[o.pk]["billed"]), (100000, 95000, True))
        self.assertFalse(rows[o2.pk]["billed"])

    def test_job_page_shows_the_billed_vs_ordered_box_to_cost_viewers_only(self):
        o = self.order(100000)
        self.make(purchase_order=o, lines=[self.line(95000)])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job1.pk])), "jo-bill-cost")
        self.client.force_login(self.dispatch)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertNotContains(r, "jo-bill-cost")
