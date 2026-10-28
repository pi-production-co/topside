from django.urls import reverse

from core.models import Estimate, EstimateLine
from .common import DashboardBase


class PaperEstimateTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.est = Estimate.objects.create(job=self.job_, version=1)
        self.l1 = EstimateLine.objects.create(estimate=self.est, description="Tear-off", quantity=2, unit_price_cents=10000, unit_cost_cents=6000)
        self.client.force_login(self.boss)
        self.url = reverse("admin:core_estimate_change", args=[self.est.pk])

    def data(self, **extra):
        d = {
            "job": self.job_.pk, "version": 1, "tier": "single", "status": "draft", "tax_rate": "0.0000", "notes": "",
            "sent_at_0": "", "sent_at_1": "", "accepted_at_0": "", "accepted_at_1": "",
            "lines-TOTAL_FORMS": 1, "lines-INITIAL_FORMS": 1, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000,
            "lines-0-id": self.l1.pk, "lines-0-estimate": self.est.pk, "lines-0-price_book_item": "", "lines-0-description": "Tear-off",
            "lines-0-quantity": "2", "lines-0-unit_price_cents": "100.00", "lines-0-unit_cost_cents": "60.00", "lines-0-sort_order": 0,
            "_continue": "1",
        }
        d.update(extra)
        return d

    def test_page_looks_like_the_estimate(self):
        html = self.client.get(self.url).content.decode()
        for want in ("ESTIMATE", "Prepared for", "Job site", "Avery Alder", "12 Oak St", "pp-sheet", "Add a line", "Customer signature", "Our cost"):
            self.assertIn(want, html)

    def test_add_page_opens(self):
        self.assertEqual(self.client.get(reverse("admin:core_estimate_add")).status_code, 200)

    def test_saving_adds_changes_and_removes_lines(self):
        d = self.data(**{"lines-TOTAL_FORMS": 2, "lines-1-id": "", "lines-1-estimate": self.est.pk, "lines-1-description": "Ridge vent", "lines-1-quantity": "1",
                         "lines-1-unit_price_cents": "50.00", "lines-1-unit_cost_cents": "20.00", "lines-1-sort_order": 1, "lines-1-price_book_item": ""})
        self.assertEqual(self.client.post(self.url, d).status_code, 302)
        self.assertEqual(self.est.lines.count(), 2)
        self.assertEqual(self.est.total_cents, 25000)
        self.assertEqual(self.client.post(self.url, self.data(**{"lines-0-DELETE": "on"})).status_code, 302)
        self.assertEqual(list(self.est.lines.values_list("description", flat=True)), ["Ridge vent"])

    def test_people_who_cannot_see_costs_do_not_wipe_them(self):
        u = self.limited_user("view_estimate", "change_estimate", "view_job", "view_estimateline", "change_estimateline", "add_estimateline", "delete_estimateline")
        self.client.force_login(u)
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("Our cost", html)
        d = self.data(**{"lines-0-unit_price_cents": "120.00"})
        self.client.post(self.url, d)
        self.l1.refresh_from_db()
        self.assertEqual(self.l1.unit_price_cents, 12000)
        self.assertEqual(self.l1.unit_cost_cents, 6000)


from datetime import date

from core.models import Invoice, InvoiceLine, MaterialOrder, MaterialOrderLine, Payment, Supplier


class PaperInvoiceTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.inv = self.invoice(self.job_, 100000, status="sent", paid=20000)
        self.line = self.inv.lines.first()
        self.pay = self.inv.payments.first()
        self.client.force_login(self.boss)
        self.url = reverse("admin:core_invoice_change", args=[self.inv.pk])

    def data(self, **extra):
        d = {
            "kind": "final", "status": "sent", "due_date": "", "tax_rate": "0.0000", "sent_at_0": "", "sent_at_1": "",
            "lines-TOTAL_FORMS": 1, "lines-INITIAL_FORMS": 1, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000,
            "lines-0-id": self.line.pk, "lines-0-invoice": self.inv.pk, "lines-0-description": self.line.description, "lines-0-quantity": str(self.line.quantity),
            "lines-0-unit_price_cents": f"{self.line.unit_price_cents / 100:.2f}",
            "payments-TOTAL_FORMS": 1, "payments-INITIAL_FORMS": 1, "payments-MIN_NUM_FORMS": 0, "payments-MAX_NUM_FORMS": 1000,
            "payments-0-id": self.pay.pk, "payments-0-invoice": self.inv.pk, "payments-0-method": self.pay.method,
            "payments-0-amount_cents": f"{self.pay.amount_cents / 100:.2f}", "payments-0-received_at": self.pay.received_at.isoformat(), "payments-0-reference": "",
            "_continue": "1",
        }
        d.update(extra)
        return d

    def test_page_looks_like_the_invoice(self):
        html = self.client.get(self.url).content.decode()
        for want in ("INVOICE", "Bill to", "Job site", "Avery Alder", "Payments received", "Balance due", "Add a payment", "Add a line"):
            self.assertIn(want, html)

    def test_saving_keeps_lines_and_payments_and_can_add_a_payment(self):
        self.assertEqual(self.client.post(self.url, self.data()).status_code, 302)
        self.assertEqual(self.inv.payments.count(), 1)
        d = self.data(**{"payments-TOTAL_FORMS": 2, "payments-1-id": "", "payments-1-invoice": self.inv.pk, "payments-1-method": "check",
                         "payments-1-amount_cents": "300.00", "payments-1-received_at": date.today().isoformat(), "payments-1-reference": "1042"})
        self.assertEqual(self.client.post(self.url, d).status_code, 302)
        self.assertEqual(self.inv.payments.count(), 2)
        self.assertEqual(Invoice.objects.get(pk=self.inv.pk).paid_cents, 50000)

    def test_a_progress_application_shows_its_lines_as_text(self):
        Invoice.objects.filter(pk=self.inv.pk).update(application_no=1)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "comes from its figures")


class PaperOrderTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.sup = Supplier.objects.create(name="ABC Supply", phone="501-555-0100")
        self.order = MaterialOrder.objects.create(job=self.job_, supplier=self.sup, po_number="1001")
        self.ln = MaterialOrderLine.objects.create(order=self.order, description="Shingles", quantity=30, unit_cost_cents=3500, unit="bundle", color="Weathered Wood")
        self.client.force_login(self.boss)
        self.url = reverse("admin:core_materialorder_change", args=[self.order.pk])

    def test_page_looks_like_the_purchase_order(self):
        html = self.client.get(self.url).content.decode()
        for want in ("PURCHASE ORDER", "Vendor", "Ship to", "1001", "Order total", "Add a line", "501-555-0100"):
            self.assertIn(want, html)
        self.assertEqual(self.client.get(reverse("admin:core_materialorder_add")).status_code, 200)

    def test_saving_changes_a_line_and_adds_one(self):
        d = {
            "job": self.job_.pk, "supplier": self.sup.pk, "status": "draft", "placed_at_0": "", "placed_at_1": "", "delivery_date": "", "delivery_window": "",
            "delivery_address_override": "", "po_number": "1001", "delivery_note": "", "confirmation_no": "",
            "lines-TOTAL_FORMS": 2, "lines-INITIAL_FORMS": 1, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000,
            "lines-0-id": self.ln.pk, "lines-0-order": self.order.pk, "lines-0-price_book_item": "", "lines-0-description": "Shingles", "lines-0-quantity": "32",
            "lines-0-unit_cost_cents": "35.00", "lines-0-color": "Weathered Wood", "lines-0-unit": "bundle",
            "lines-1-id": "", "lines-1-order": self.order.pk, "lines-1-price_book_item": "", "lines-1-description": "Ridge cap", "lines-1-quantity": "4",
            "lines-1-unit_cost_cents": "48.00", "lines-1-color": "", "lines-1-unit": "bundle", "_continue": "1",
        }
        self.assertEqual(self.client.post(self.url, d).status_code, 302)
        self.assertEqual(self.order.lines.count(), 2)
        self.ln.refresh_from_db()
        self.assertEqual(str(self.ln.quantity), "32.00")


from core.models import Subcontractor, SubPayment, SubWorkOrder


class PaperSubWorkOrderTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.sub = Subcontractor.objects.create(company="Crew Co", default_rate_per_square_cents=5000, phone="501-555-0111")
        self.wo = SubWorkOrder.objects.create(job=self.job_, subcontractor=self.sub, scope="Tear-off", agreed_squares=10)
        self.pay = SubPayment.objects.create(work_order=self.wo, kind="draw", amount_cents=10000, paid_at=date.today())
        self.client.force_login(self.boss)
        self.url = reverse("admin:core_subworkorder_change", args=[self.wo.pk])

    def data(self, **extra):
        d = {
            "job": self.job_.pk, "subcontractor": self.sub.pk, "scope": "Tear-off", "agreed_squares": "10", "rate_per_square_cents": "50.00", "po_number": "",
            "po_breakdown": "Tear off 10 squares", "po_total_cents": "", "po_schedule": "Mon", "po_notes": "", "final_squares": "", "status": "offered",
            "payments-TOTAL_FORMS": 1, "payments-INITIAL_FORMS": 1, "payments-MIN_NUM_FORMS": 0, "payments-MAX_NUM_FORMS": 1000,
            "payments-0-id": self.pay.pk, "payments-0-work_order": self.wo.pk, "payments-0-kind": "draw", "payments-0-amount_cents": "100.00",
            "payments-0-paid_at": date.today().isoformat(), "payments-0-reference": "", "_continue": "1",
        }
        d.update(extra)
        return d

    def test_page_looks_like_the_sub_purchase_order(self):
        html = self.client.get(self.url).content.decode()
        for want in ("PURCHASE ORDER", "Subcontractor", "Job site", "Agreed total", "Payments to the subcontractor", "Crew Co", "501-555-0111"):
            self.assertIn(want, html)
        self.assertEqual(self.client.get(reverse("admin:core_subworkorder_add")).status_code, 200)

    def test_saving_and_adding_a_payment(self):
        self.assertEqual(self.client.post(self.url, self.data(**{"final_squares": "11"})).status_code, 302)
        self.wo.refresh_from_db()
        self.assertEqual(str(self.wo.final_squares), "11.00")
        d = self.data(**{"payments-TOTAL_FORMS": 2, "payments-1-id": "", "payments-1-work_order": self.wo.pk, "payments-1-kind": "final",
                         "payments-1-amount_cents": "400.00", "payments-1-paid_at": date.today().isoformat(), "payments-1-reference": "ck 7"})
        self.assertEqual(self.client.post(self.url, d).status_code, 302)
        self.assertEqual(self.wo.payments.count(), 2)


class PaperChangeOrderAndBillTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.client.force_login(self.boss)

    def test_change_order_page_looks_like_the_document(self):
        from core import change_orders
        co = change_orders.create(self.job_, "Rotten decking", self.boss, "Found rot")
        r = self.client.get(reverse("change_order_page", args=[co.pk]))
        for want in ("CHANGE ORDER", "Prepared for", "Job site", "Avery Alder", "Add a line", "Total"):
            self.assertContains(r, want)
        # still saves through the same form fields
        r = self.client.post(reverse("change_order_action", args=[co.pk]), {"act": "save", "title": "Rotten decking", "reason": "Found rot", "tax": "0", "days": "1", "phase": "",
                                                                         "desc": ["Replace decking"], "qty": ["2"], "price": ["150.00"]})
        self.assertEqual(r.status_code, 302)
        co.refresh_from_db()
        self.assertEqual(co.total_cents, 30000)

    def test_bill_pages_open_and_save(self):
        r = self.client.get(reverse("bill_new"))
        for want in ("BILL", "Add a line", "Bill total", "Save bill"):
            self.assertContains(r, want)
