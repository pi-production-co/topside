"""Two switches for the accounting side of the app.

1. The accounting suite (bills, credits, statements, ledger, bank, reports): OFF is the default. Set CRM_ACCOUNTING=on (Render > Environment) and
   redeploy to turn it on. While it is off:
     * the Accounting menu is gone and every ledger address answers "not found" for everyone, including owners,
     * the buttons that led into it (Statement, Issue a credit, Refund, Void credit) are hidden,
     * nothing posts to the ledger.
2. The QuickBooks Desktop link (/app/quickbooks-desktop/ and the Web Connector address /qbd/): ON when EITHER switch says so. CRM_QUICKBOOKS=on
   turns on just the link and leaves the ledger suite off (the setup for a company whose books live in QuickBooks), and CRM_ACCOUNTING=on
   still turns on everything, as it always did.
Nothing is deleted by either switch. Every record already stored stays exactly as it is, and turning a switch on brings its pages back.
"""
import re

from django.conf import settings
from django.http import Http404

LEDGER_PREFIXES = (
    "/app/bills/", "/app/bill-payments/", "/app/credits/", "/app/books/", "/app/bank/",
    "/app/reports/general-ledger/", "/app/reports/profit-loss/", "/app/reports/balance-sheet/", "/app/reports/cash-flow/", "/app/reports/job-profit/",
)
QUICKBOOKS_PREFIXES = ("/app/quickbooks-desktop/", "/qbd/")
PREFIXES = LEDGER_PREFIXES + QUICKBOOKS_PREFIXES          # everything either switch controls
PATTERNS = (re.compile(r"^/app/invoice/\d+/(credit|refund)/"), re.compile(r"^/app/customers/\d+/statement/"))


def on():
    """The accounting suite (the ledger side) is switched on."""
    return bool(getattr(settings, "ACCOUNTING_SUITE", False))


def quickbooks_on():
    """The QuickBooks Desktop link is switched on: by its own switch, or because the whole accounting suite is on."""
    return bool(getattr(settings, "QUICKBOOKS_LINK", False)) or on()


def is_ledger_path(path):
    return path.startswith(LEDGER_PREFIXES) or any(p.match(path) for p in PATTERNS)


def is_quickbooks_path(path):
    return path.startswith(QUICKBOOKS_PREFIXES)


def is_accounting_path(path):
    """Any address either switch controls."""
    return is_ledger_path(path) or is_quickbooks_path(path)


def context(request):
    """Lets templates ask {% if accounting_suite %} and {% if quickbooks_link %}."""
    return {"accounting_suite": on(), "quickbooks_link": quickbooks_on()}


class AccountingSwitch:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        if (not on() and is_ledger_path(path)) or (not quickbooks_on() and is_quickbooks_path(path)):
            from django.views.defaults import page_not_found
            return page_not_found(request, Http404())
        return self.get_response(request)
