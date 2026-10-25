"""Price book > Import from a spreadsheet (r197). Read a CSV, say what would be added / changed / skipped, then apply.

Columns (any order, extra columns ignored): name (required), category, unit, cost, price, active.
A row whose name matches an item already in the price book (ignoring capitals) updates that item, but only the columns present in the file.
Pure data layer; the page is core/pricebook_import_views.py."""
import csv
import io
import re
from decimal import Decimal, InvalidOperation

from django.db import transaction

from .models import PriceBookItem

MAX_ROWS = 5000
ALIASES = {
    "name": {"name", "item", "item name", "product", "product name", "description", "material"},
    "category": {"category", "type", "group", "department"},
    "unit": {"unit", "uom", "unit of measure", "sold by"},
    "cost": {"cost", "unit cost", "our cost", "cost price", "cost each", "wholesale"},
    "price": {"price", "sell", "sell price", "unit price", "selling price", "retail"},
    "active": {"active", "enabled", "in use"},
}
UNIT_WORDS = {
    "sq": {"sq", "square", "squares", "sqs"}, "lf": {"lf", "linear ft", "linear foot", "linear feet", "ft", "feet", "foot", "lin ft"},
    "ea": {"ea", "each", "piece", "pieces", "pc", "pcs", "roll", "rolls", "box", "boxes", "tube", "tubes", "can", "cans"},
    "hr": {"hr", "hrs", "hour", "hours"}, "bundle": {"bundle", "bundles", "bdl", "bdle", "bndl"},
}
CATEGORY_WORDS = {
    "shingle": {"shingle", "shingles"}, "underlayment": {"underlayment", "underlay", "felt"}, "flashing": {"flashing", "flashings", "drip edge"},
    "ventilation": {"ventilation", "vent", "vents"}, "decking": {"decking", "deck", "plywood", "osb"}, "accessory": {"accessory", "accessories", "nails", "fasteners"},
    "labor": {"labor", "labour"}, "other": {"other", "misc", "miscellaneous"},
}
SAMPLE = ("name,category,unit,cost,price\n"
          "GAF Timberline HDZ - Charcoal,Shingles,Bundle,38.50,52.00\n"
          "Synthetic underlayment 10 sq roll,Underlayment,Each,95.00,130.00\n"
          "Ridge vent 4 ft,Ventilation,Each,9.25,15.00\n"
          "Tear-off labor,Labor,Square,,\n")


class FileError(Exception):
    pass


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _lookup(word, table, default):
    w = _norm(word)
    if not w:
        return None
    for key, words in table.items():
        if w == key or w in words:
            return key
    return default


def _money(raw):
    raw = (raw or "").strip().replace("$", "").replace(",", "")
    if not raw:
        return 0
    try:
        v = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"'{raw}' is not a dollar amount")
    if v < 0:
        raise ValueError("a price can't be negative")
    return int((v * 100).quantize(Decimal(1)))


def parse(text_io):
    """-> list of row dicts: {line, name, category?, unit?, cost?, price?, active?, error, warn}. Raises FileError for a file we can't use."""
    reader = csv.reader(text_io)
    try:
        head = next(reader)
    except StopIteration:
        raise FileError("That file is empty.")
    cols = {}
    for i, h in enumerate(head):
        for field, names in ALIASES.items():
            if _norm(h) in names and field not in cols:
                cols[field] = i
    if "name" not in cols:
        raise FileError("I couldn't find a name column. The first row needs headings; one of them should be 'name' (or 'item' / 'product').")
    rows = []
    for n, rec in enumerate(reader, start=2):
        if not any((c or "").strip() for c in rec):
            continue
        if len(rows) >= MAX_ROWS:
            raise FileError(f"That is more than {MAX_ROWS:,} rows. Split the file and import it in parts.")
        get = lambda f: (rec[cols[f]].strip() if f in cols and cols[f] < len(rec) else None)
        row = {"line": n, "name": re.sub(r"\s+", " ", get("name") or ""), "error": "", "warn": []}
        if not row["name"]:
            row["error"] = "no name"
        if len(row["name"]) > 200:
            row["error"] = "name is over 200 characters"
        if "category" in cols:
            raw = get("category")
            cat = _lookup(raw, CATEGORY_WORDS, "other")
            if cat:
                row["category"] = cat
                if _lookup(raw, CATEGORY_WORDS, None) is None:
                    row["warn"].append(f"category '{raw}' filed as Other")
        if "unit" in cols:
            raw = get("unit")
            unit = _lookup(raw, UNIT_WORDS, "ea")
            if unit:
                row["unit"] = unit
                if _lookup(raw, UNIT_WORDS, None) is None:
                    row["warn"].append(f"unit '{raw}' set to Each")
        for f in ("cost", "price"):
            if f in cols:
                try:
                    row[f] = _money(get(f))
                except ValueError as exc:
                    row["error"] = row["error"] or f"{f}: {exc}"
        if "active" in cols:
            row["active"] = _norm(get("active")) not in {"no", "n", "false", "0", "inactive", "off"}
        rows.append(row)
    return rows


def make_plan(rows):
    """Adds action (new / update / same / error) and a note for each row. A name repeated in the file: the last one wins."""
    last = {}
    for r in rows:
        if not r["error"]:
            last[_norm(r["name"])] = r["line"]
    existing = {}
    for it in PriceBookItem.objects.all():
        existing.setdefault(_norm(it.name), it)
    fields = ("category", "unit", "cost", "price", "active")
    plan = []
    for r in rows:
        r = dict(r)
        if r["error"]:
            r["action"] = "error"
        elif last.get(_norm(r["name"])) != r["line"]:
            r["action"], r["error"] = "error", "repeated further down the file (the later row is used)"
        else:
            it = existing.get(_norm(r["name"]))
            if not it:
                r["action"] = "new"
            else:
                diff = []
                for f in fields:
                    if f not in r:
                        continue
                    cur = it.cost_cents if f == "cost" else it.price_cents if f == "price" else getattr(it, f)
                    if r[f] != cur:
                        diff.append(f)
                r["action"], r["changes"] = ("update" if diff else "same"), diff
        plan.append(r)
    return plan


def counts(plan):
    out = {"new": 0, "update": 0, "same": 0, "error": 0}
    for r in plan:
        out[r["action"]] += 1
    return out


@transaction.atomic
def apply(plan):
    """Create / update from a plan. Returns {'new': n, 'update': n}."""
    existing = {}
    for it in PriceBookItem.objects.all():
        existing.setdefault(_norm(it.name), it)
    made = {"new": 0, "update": 0}
    for r in plan:
        if r["action"] == "new":
            PriceBookItem.objects.create(name=r["name"], category=r.get("category") or "other", unit=r.get("unit") or "ea",
                                         cost_cents=r.get("cost", 0), price_cents=r.get("price", 0), active=r.get("active", True))
            made["new"] += 1
        elif r["action"] == "update":
            it = existing.get(_norm(r["name"]))
            if not it:
                continue
            for f in r.get("changes", []):
                setattr(it, {"cost": "cost_cents", "price": "price_cents"}.get(f, f), r[f])
            it.save()
            made["update"] += 1
    return made
