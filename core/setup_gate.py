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
