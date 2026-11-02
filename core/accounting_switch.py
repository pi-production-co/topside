"""One master switch for the whole accounting suite (bills, credits, statements, ledger, bank, reports, QuickBooks link).

OFF is the default: set the environment variable CRM_ACCOUNTING=on (Render > Environment) and redeploy to turn it back on. While it is off:
  * the Accounting menu is gone and every accounting address answers "not found" for everyone, including owners,
  * the buttons that led into it (Statement, Issue a credit, Refund, Void credit) are hidden,
  * nothing posts to the ledger.
Nothing is deleted. Every record already stored stays exactly as it is, and turning the switch on brings it all back.
"""
import re

from django.conf import settings
from django.http import Http404

PREFIXES = (
    "/app/bills/", "/app/bill-payments/", "/app/credits/", "/app/books/", "/app/bank/", "/app/quickbooks-desktop/", "/qbd/",
    "/app/reports/general-ledger/", "/app/reports/profit-loss/", "/app/reports/balance-sheet/", "/app/reports/cash-flow/", "/app/reports/job-profit/",
)
PATTERNS = (re.compile(r"^/app/invoice/\d+/(credit|refund)/"), re.compile(r"^/app/customers/\d+/statement/"))


def on():
    return bool(getattr(settings, "ACCOUNTING_SUITE", False))


def is_accounting_path(path):
    return path.startswith(PREFIXES) or any(p.match(path) for p in PATTERNS)


def context(request):
    """Lets templates ask {% if accounting_suite %}."""
    return {"accounting_suite": on()}


class AccountingSwitch:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not on() and is_accounting_path(request.path_info):
            from django.views.defaults import page_not_found
            return page_not_found(request, Http404())
        return self.get_response(request)
