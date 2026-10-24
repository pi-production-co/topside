"""Tests: profit and loss, balance sheet, cash flow and job profit from the ledger (accounting E)."""
# ruff: noqa
from datetime import date, timedelta

from django.urls import reverse

from .. import bills, chart, financials, posting
from ..models import Account, BrandSettings
from .test_posting_customers import CustomerBase


class FinBase(CustomerBase):
    def setUp(self):
        super().setUp()
        for a, t in ((self.bank, "Bank"), (self.ap, "Accounts payable (A/P)"), (self.ar, "Accounts receivable (A/R)"), (self.inc, "Income"),
                     (self.cogs, "Cost of Goods Sold"), (self.auto, "Expenses")):
            a.qbo_type = t
            a.save()
        self.equity = Account.objects.create(name="Owner Draw", kind="equity", qbo_type="Equity")
        self.loan = Account.objects.create(name="Bank Loan", kind="liability", qbo_type="Long Term Liabilities")
        self.rebate = Account.objects.create(name="Rebates", kind="income", qbo_type="Other Income")
        i = self.inv(100000)
        self.pay(i, 40000)
        b = self.make(lines=[self.line(30000, job=self.job1)])
        bills.pay_bill(self.bookie, b, amount_cents=10000, method="check", paid_on=self.today)
        self.make(lines=[self.line(5000, self.fuel, desc="Gas")])
        self.first, self.last = self.today - timedelta(days=20), self.today

    def vals(self, rep):
        return {ln["label"]: ln["amounts"] for ln in rep["lines"] if ln["kind"] != "head"}


class ProfitLossTests(FinBase):
    def test_sections_and_totals(self):
        v = self.vals(financials.profit_and_loss(self.first, self.last))
        self.assertEqual(v["Total income"], [100000])
        self.assertEqual(v["Total cost of goods sold"], [30000])
        self.assertEqual(v["Gross profit"], [70000])
        self.assertEqual(v["Total expenses"], [5000])
        self.assertEqual(v["Net operating income"], [65000])
        self.assertEqual(v["Net income"], [65000])

    def test_other_income_and_other_expense_come_after_operating(self):
        from .. import ledger
        ledger.post(self.today, [{"account": self.bank, "debit": 2000}, {"account": self.rebate, "credit": 2000}])
        v = self.vals(financials.profit_and_loss(self.first, self.last))
        self.assertEqual(v["Net operating income"], [65000])
        self.assertEqual(v["Net income"], [67000])

    def test_by_month_columns_sum_to_total(self):
        rep = financials.profit_and_loss(self.today - timedelta(days=75), self.today, by_month=True)
        self.assertEqual(rep["columns"][-1], "Total")
        net = next(ln for ln in rep["lines"] if ln["label"] == "Net income")["amounts"]
        self.assertEqual(sum(net[:-1]), net[-1])
        self.assertGreaterEqual(len(rep["columns"]), 3)

    def test_parent_rolls_up_children(self):
        parent = Account.objects.create(name="Revenue", kind="income", qbo_type="Income")
        child = Account.objects.create(name="Revenue:Tennessee", kind="income", qbo_type="Income")
        from .. import ledger
        ledger.post(self.today, [{"account": self.bank, "debit": 700}, {"account": child, "credit": 700}])
        rep = financials.profit_and_loss(self.first, self.last)
        rows = {ln["label"]: ln for ln in rep["lines"]}
        self.assertEqual(rows["Revenue"]["amounts"], [700])            # parent shows its children
        self.assertEqual(rows["Tennessee"]["amounts"], [700])
        self.assertEqual(rep["lines"][[l["label"] for l in rep["lines"]].index("Total income")]["amounts"], [100700])      # counted once

    def test_job_filter_only_counts_tagged_lines(self):
        rep = financials.profit_and_loss(self.first, self.last, job=self.job1)
        v = self.vals(rep)
        self.assertEqual((v["Total income"], v["Total cost of goods sold"], v["Total expenses"]), ([100000], [30000], [0]))

    def test_period_outside_activity_is_empty(self):
        v = self.vals(financials.profit_and_loss(self.today - timedelta(days=400), self.today - timedelta(days=300)))
        self.assertEqual(v["Net income"], [0])


class BalanceSheetTests(FinBase):
    def test_balances_and_equity_carries_earnings(self):
        from .. import ledger
        ledger.post(self.today, [{"account": self.equity, "debit": 1000}, {"account": self.bank, "credit": 1000}])      # an owner draw
        rep = financials.balance_sheet(self.today)
        v = self.vals(rep)
        self.assertEqual(v["Total bank accounts"], [29000])
        self.assertEqual(v["Total assets"], [29000 + 60000])
        self.assertEqual(v["Total liabilities and equity"], v["Total assets"])
        self.assertTrue(rep["checks"][0]["ok"])
        self.assertEqual(v["Net income, this year to date"][0] + v["Net income, earlier years"][0], 65000)

    def test_as_of_earlier_date_excludes_later_activity(self):
        rep = financials.balance_sheet(self.today - timedelta(days=100))
        self.assertEqual(self.vals(rep)["Total assets"], [0])
        self.assertTrue(rep["checks"][0]["ok"])

    def test_long_term_liability_section(self):
        from .. import ledger
        ledger.post(self.today, [{"account": self.bank, "debit": 5000}, {"account": self.loan, "credit": 5000}])
        v = self.vals(financials.balance_sheet(self.today))
        self.assertEqual(v["Total long-term liabilities"], [5000])


class CashFlowTests(FinBase):
    def test_indirect_method_ties_to_bank(self):
        rep = financials.cash_flow(self.first, self.last)
        v = self.vals(rep)
        self.assertEqual(v["Net income"], [65000])
        self.assertEqual(v["Net cash from operating activities"], [-60000 + 25000])      # receivables up, payables up
        self.assertEqual(v["Net change in cash"], [30000])
        self.assertEqual(v["Cash at the end"], [30000])
        self.assertTrue(rep["checks"][0]["ok"])

    def test_financing_and_months(self):
        from .. import ledger
        ledger.post(self.today, [{"account": self.bank, "debit": 5000}, {"account": self.loan, "credit": 5000}])
        ledger.post(self.today, [{"account": self.equity, "debit": 700}, {"account": self.bank, "credit": 700}])
        rep = financials.cash_flow(self.today - timedelta(days=45), self.today, by_month=True)
        self.assertTrue(rep["checks"][0]["ok"])
        self.assertEqual(self.vals(rep)["Net cash from financing activities"][-1], 5000 - 700)
        net = self.vals(rep)["Net change in cash"]
        self.assertEqual(sum(net[:-1]), net[-1])


class JobProfitTests(FinBase):
    def test_job_rows(self):
        rep = financials.job_profit(self.first, self.last)
        self.assertEqual(len(rep["rows"]), 1)
        r = rep["rows"][0]
        self.assertEqual((r["income"], r["cost"], r["margin"], r["pct"]), (100000, 30000, 70000, 70.0))
        self.assertIn("TOTAL", financials.job_csv(rep))


class ImportTypeTests(CustomerBase):
    def test_reimport_fills_qbo_type(self):
        chart.import_accounts("Account,Type,Detail Type\nCOC - Lumber,Cost of Goods Sold,Supplies\nRebates Two,Other Income,Other\n")
        a = Account.objects.get(name="COC - Lumber")
        self.assertEqual(a.qbo_type, "Cost of Goods Sold")
        self.assertEqual(financials.section(a), "cogs")
        self.assertEqual(financials.section(Account.objects.get(name="Rebates Two")), "other_income")
        a.qbo_type = ""
        a.save()
        chart.import_accounts("Account,Type,Detail Type\nCOC - Lumber,Cost of Goods Sold,Supplies\n")
        a.refresh_from_db()
        self.assertEqual(a.qbo_type, "Cost of Goods Sold")


class PageTests(FinBase):
    def test_pages_and_csv(self):
        self.client.force_login(self.bookie)
        for name in ("profit_loss", "balance_sheet", "cash_flow", "job_profit"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
        r = self.client.get(reverse("profit_loss") + "?preset=ytd&view=months")
        self.assertContains(r, "Net income")
        r = self.client.get(reverse("profit_loss") + "?csv=1")
        self.assertEqual(r["Content-Type"], "text/csv")
        self.assertIn("Net income", r.content.decode())
        r = self.client.get(reverse("job_profit") + "?csv=1")
        self.assertIn("TOTAL", r.content.decode())
        r = self.client.get(reverse("profit_loss") + f"?job={self.job1.pk}&preset=all")
        self.assertContains(r, "tagged to job")
        self.assertEqual(self.client.get(reverse("balance_sheet") + "?to=garbage").status_code, 200)
        self.assertEqual(self.client.get(reverse("profit_loss") + "?from=2026-05-01&to=2026-01-01").status_code, 200)

    def test_crew_cannot_see_and_off_ledger_says_so(self):
        self.client.force_login(self.staffer("crew"))
        self.assertNotEqual(self.client.get(reverse("profit_loss")).status_code, 200)
        b = BrandSettings.objects.get(pk=1)
        b.ledger_start = None
        b.save()
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("profit_loss")), "not switched on")
