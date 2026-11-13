"""Menu checks that hide setup, import and cleanup entries from executives.

Unfold takes a dotted path for each menu entry's visibility check. wrap_navigation() points each entry in the Setup and
Imports & cleanup groups (plus the import entries that sit under Sales and Materials, and Marketing settings) at a twin
function in this module that runs the original check and then refuses executives. Pages enforce the same rule themselves
(core/roles.py), so hiding a link is only the first layer.
"""
import sys

from django.utils.module_loading import import_string

GROUPS = {"Setup", "Imports & cleanup"}
ORIGINAL = {}          # twin path -> the check it wraps (the menu tests read this)
TITLES = {"Import leads", "Import price book", "Marketing settings", "Sort employees and subs"}


def _make(path):
    def check(request):
        from .roles import is_executive
        return import_string(path)(request) and not is_executive(request.user)
    return check


def wrap_navigation(navigation):
    module = sys.modules[__name__]
    for group in navigation:
        for item in group.get("items", []):
            path = item.get("permission")
            if not path or not (group.get("title") in GROUPS or item.get("title") in TITLES):
                continue
            name = "gate_" + "".join(c if c.isalnum() else "_" for c in path)
            if not hasattr(module, name):
                setattr(module, name, _make(path))
            item["permission"] = f"core.setup_gate.{name}"
            ORIGINAL[item["permission"]] = path


def trim_accounting(navigation, ledger_on, quickbooks_link):
    """The menu groups to show, given the two accounting switches (core/accounting_switch.py).
    Ledger suite on: everything. Off but the QuickBooks link on: the Accounting group shrinks to the one QuickBooks link. Both off: no Accounting group."""
    if ledger_on:
        return navigation
    out = []
    for group in navigation:
        if group.get("title") != "Accounting":
            out.append(group)
        elif quickbooks_link:
            out.append({**group, "title": "QuickBooks", "items": [i for i in group["items"] if i.get("title") == "QuickBooks link"]})
    return out
