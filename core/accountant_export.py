"""
Accountant package (accounting F3): one zip of CSV files an outside accountant can open in any spreadsheet. Everything is read straight from the
ledger and the records it came from; nothing is changed. Files: chart of accounts, trial balance, general ledger, journal entries, profit and loss,
balance sheet, cash flow, job profit, bills, customer invoices, customer payments, bank lines, reconciliations, and the accounting activity log.
"""
import csv
import io
import zipfile

from . import financials, ledger
from .models import Account, BankTransaction, Bill, BillPayment, ChangeLog, CreditMemo, Invoice, JournalEntry, Payment, Reconciliation

ACCOUNTING_MODELS = ("bill", "billpayment", "creditmemo", "account", "journalentry", "monthclose", "books", "bankaccount", "bankimport", "banktransaction", "reconciliation", "expenseaccount", "payment", "invoice")


def _csv(header, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(header)
    for r in rows:
        w.writerow([financials._safe(c) if isinstance(c, str) else c for c in r])
    return out.getvalue()


def _d(c):
    return f"{(c or 0) / 100:.2f}"


def build(first, last):
    """Returns the zip file's bytes for the period first..last (balances are as of `last`)."""
    files = {}
    files["chart_of_accounts.csv"] = _csv(["Number", "Name", "Type", "QuickBooks type", "Detail type", "Active"],
                                          [(a.code, a.name, a.get_kind_display(), a.qbo_type, a.detail, "yes" if a.active else "no") for a in Account.objects.all()])
    tb = ledger.trial_balance(last)
    files["trial_balance.csv"] = _csv(["Account", "Debit", "Credit"], [(str(r["account"]), _d(r["debit_cents"]), _d(r["credit_cents"])) for r in tb["rows"]] + [("Total", _d(tb["debit_total"]), _d(tb["credit_total"]))])
    files["general_ledger.csv"] = financials.general_ledger_csv(financials.general_ledger(first, last))
    files["journal_entries.csv"] = _csv(["Entry", "Date", "Kind", "Memo", "Source key", "Reverses", "Debits", "Credits", "Made by"],
                                        [(e.number, e.date.isoformat(), e.get_source_display(), e.memo, e.source_key, e.reversal_of.number if e.reversal_of else "",
                                          _d(sum(ln.debit_cents for ln in e.lines.all())), _d(sum(ln.credit_cents for ln in e.lines.all())), e.created_by.get_username() if e.created_by else "")
                                         for e in JournalEntry.objects.filter(date__gte=first, date__lte=last).select_related("reversal_of", "created_by").prefetch_related("lines").order_by("date", "id")])
    files["profit_and_loss.csv"] = financials.as_csv(financials.profit_and_loss(first, last, by_month=True))
    files["balance_sheet.csv"] = financials.as_csv(financials.balance_sheet(last))
    files["cash_flow.csv"] = financials.as_csv(financials.cash_flow(first, last, by_month=True))
    files["job_profit.csv"] = financials.job_csv(financials.job_profit(first, last))
    files["bills.csv"] = _csv(["Bill", "Vendor", "Vendor invoice #", "Bill date", "Due", "Status", "Total", "Paid", "Balance", "Void reason"],
                              [(b.pk, b.vendor_name, b.bill_number, b.bill_date.isoformat(), b.due_date.isoformat(), b.status, _d(b.total_cents), _d(b.paid_cents), _d(b.balance_cents), b.void_reason)
                               for b in Bill.objects.prefetch_related("lines", "payments").select_related("supplier", "subcontractor").order_by("bill_date", "id")])
    files["bill_payments.csv"] = _csv(["Bill", "Vendor", "Paid on", "Method", "Reference", "Amount", "Status"],
                                      [(p.bill_id, p.bill.vendor_name, p.paid_on.isoformat(), p.method, p.reference, _d(p.amount_cents), p.status) for p in BillPayment.objects.select_related("bill__supplier", "bill__subcontractor").order_by("paid_on", "id")])
    files["invoices.csv"] = _csv(["Invoice", "Job", "Customer", "Kind", "Status", "Sent", "Total", "Paid", "Credits", "Balance"],
                                 [(i.pk, i.job.job_number or "", i.job.primary_contact.name, i.kind, i.status, i.sent_at.date().isoformat() if i.sent_at else "", _d(i.total_cents), _d(i.paid_cents), _d(i.credit_cents), _d(i.balance_cents))
                                  for i in Invoice.objects.select_related("job__primary_contact").prefetch_related("lines", "payments", "credits").order_by("id")])
    files["customer_payments.csv"] = _csv(["Invoice", "Customer", "Received", "Method", "Reference", "Amount"],
                                          [(p.invoice_id, p.invoice.job.primary_contact.name, p.received_at.isoformat(), p.method, p.reference, _d(p.amount_cents)) for p in Payment.objects.select_related("invoice__job__primary_contact").order_by("received_at", "id")])
    files["credit_memos.csv"] = _csv(["Credit", "Invoice", "Issued", "Reason", "Status", "Amount"],
                                     [(c.number, c.invoice_id, c.issued_on.isoformat(), c.reason, c.status, _d(c.amount_cents)) for c in CreditMemo.objects.order_by("issued_on", "id")])
    files["bank_lines.csv"] = _csv(["Account", "Date", "Description", "Amount", "Status", "Entry", "Reconciled through"],
                                   [(t.bank_account.name, t.date.isoformat(), t.description, _d(t.amount_cents), t.status, t.entry.number if t.entry else "", t.reconciliation.statement_date.isoformat() if t.reconciliation else "")
                                    for t in BankTransaction.objects.select_related("bank_account", "entry", "reconciliation").order_by("date", "id")])
    files["reconciliations.csv"] = _csv(["Account", "Statement date", "Beginning", "Ending", "Status", "Finished by", "Finished at"],
                                        [(r.bank_account.name, r.statement_date.isoformat(), _d(r.beginning_cents), _d(r.ending_cents), r.status, r.completed_by.get_username() if r.completed_by else "",
                                          r.completed_at.isoformat() if r.completed_at else "") for r in Reconciliation.objects.select_related("bank_account", "completed_by").order_by("statement_date", "id")])
    files["activity_log.csv"] = _csv(["When", "Who", "Did", "What", "Detail"],
                                     [(c.at.isoformat(timespec="seconds"), c.who, c.get_action_display(), f"{c.label} {c.object_repr}", "; ".join(f"{x.get('field')}: {x.get('old')} -> {x.get('new')}" for x in c.changes)[:500])
                                      for c in ChangeLog.objects.filter(model__in=ACCOUNTING_MODELS, at__date__gte=first, at__date__lte=last).order_by("at", "id")])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", f"Accounting package from Topside\nPeriod: {first.isoformat()} to {last.isoformat()}\nBasis: accrual\n\n" + "\n".join(sorted(files)) + "\n")
        for name, text in sorted(files.items()):
            z.writestr(name, text)
    return buf.getvalue()
