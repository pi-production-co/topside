"""
Sending Topside invoices to QuickBooks (the invoice is made in QuickBooks by Topside, so nobody keys it in twice).

What happens when an invoice goes over:
1. The customer is found in QuickBooks (or made) with the accountant's naming: "Hayes, Pat and Sam".
2. The job is found (or made) as a sub-customer under them: "Roofing 2026.07.16". The invoice is filed there.
3. The invoice is created with one QuickBooks item on every line (each line keeps its own words and price) and the sales tax
   as its own last line, so the totals match what the customer sees.
4. If online paying is on, QuickBooks' payment page address is fetched and saved; the customer's page then shows Pay.

Rules:
- Off until an owner turns it on (QboConnection.push_invoices). Never runs on the demo site.
- It never blocks the customer: a failure is saved on the invoice ("Not in QuickBooks yet") and the retry button tries again.
- Sending the same thing twice is safe: QuickBooks gets a request id, and an unchanged invoice is not sent again.
- Items must already exist in QuickBooks (Topside will not invent accounts); the error says which name to add.
All network calls go through core/qbo_api.py (tests replace its single `_http`).
"""
import hashlib
import json
import logging
import re
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from . import changelog, invoices, qbo_api
from .models import Invoice, QboConnection

log = logging.getLogger(__name__)

_BUSINESS = {"llc", "inc", "co", "corp", "company", "ltd", "church", "school", "properties", "group", "partners", "homes", "construction",
             "ministries", "apartments", "association", "associates", "holdings", "enterprises", "trust", "lp", "pllc", "services", "realty", "bank"}


class PushError(Exception):
    """A reason the invoice did not reach QuickBooks, in words the office can read."""


# --------------------------------------------------------------------------
# Switches
# --------------------------------------------------------------------------
def ready():
    """True when this site may send invoices: connected, turned on, and not the demo."""
    if getattr(settings, "DEMO_MODE", False):
        return False
    conn = QboConnection.current()
    return bool(conn.push_invoices and conn.status == QboConnection.Status.CONNECTED and conn.realm_id)


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------
def customer_name(contact):
    """'Pat and Sam Hayes' -> 'Hayes, Pat and Sam'. Names with a comma, a business word or digits are left as typed."""
    name = " ".join((contact.name or "").split())
    if not name or "," in name:
        return name or "Customer"
    words = name.split(" ")
    if len(words) < 2 or any(w.strip(".").lower() in _BUSINESS for w in words) or re.search(r"\d", name):
        return name
    return f"{words[-1]}, {' '.join(words[:-1])}"[:100]


def _name_options(contact):
    typed = " ".join((contact.name or "").split()) or "Customer"
    return list(dict.fromkeys([customer_name(contact), typed]))


def job_name(job, label):
    if (job.name or "").strip():
        return " ".join(job.name.split())[:100]            # the job's own name ("Re-roof 2026.10.02"), the same one people see in Topside
    day = job.sold_at or timezone.localdate(job.created_at)
    return f"{(label or 'Roofing').strip()} {day:%Y.%m.%d}"[:100]


def _q(text):
    """Make a value safe inside a QuickBooks query string."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def _clean(name):
    """QuickBooks names may not contain a colon or a double quote."""
    return name.replace(":", " -").replace('"', "'").strip()


# --------------------------------------------------------------------------
# Finding and making the customer, the job and the items
# --------------------------------------------------------------------------
def _find(entity, where):
    got = (qbo_api.get("query", {"query": f"select * from {entity} where {where} maxresults 20"}).get("QueryResponse") or {}).get(entity) or []
    return got


def _customer_id(contact):
    names = [_clean(n) for n in _name_options(contact)]
    for n in names:
        for row in _find("Customer", f"DisplayName = '{_q(n)}'"):
            if not row.get("ParentRef"):
                return str(row["Id"])
    body = {"DisplayName": names[0]}
    if contact.email:
        body["PrimaryEmailAddr"] = {"Address": contact.email[:100]}
    if contact.phone:
        body["PrimaryPhone"] = {"FreeFormNumber": contact.phone[:20]}
    made = qbo_api.post("customer", body, request_id=f"cust{contact.pk}-{hashlib.sha1(names[0].encode()).hexdigest()[:20]}")
    return str(made["Customer"]["Id"])


def _job_customer_id(job, parent_id, label):
    name = _clean(job_name(job, label))
    for row in _find("Customer", f"DisplayName = '{_q(name)}'"):
        if str((row.get("ParentRef") or {}).get("value", "")) == parent_id:
            return str(row["Id"])
    body = {"DisplayName": name, "Job": True, "ParentRef": {"value": parent_id}, "BillWithParent": True}
    made = qbo_api.post("customer", body, request_id=f"job{job.pk}-{parent_id}-{hashlib.sha1(name.encode()).hexdigest()[:12]}")
    return str(made["Customer"]["Id"])


def _item_id(name):
    for row in _find("Item", f"Name = '{_q(name)}'"):
        if row.get("Active", True):
            return str(row["Id"])
    raise PushError(f"QuickBooks has no item named \"{name}\". Add one with that name in QuickBooks (Sales > Products and services), or change the name in Topside's QuickBooks settings.")


def class_for(job, conn):
    """The QuickBooks class name for this job, or "" when classes are off or the job has no customer/work type yet."""
    from .models import Job
    if conn.class_source == "customer_type":
        value, labels = job.customer_type, dict(Job.CustomerType.choices)
    elif conn.class_source == "work_type":
        value, labels = job.work_type, dict(Job.WorkType.choices)
    else:
        return ""
    if not value:
        return ""
    name = (conn.class_names or {}).get(value) or labels.get(value, value)
    return _clean(name)[:100]


def _class_id(name):
    for row in _find("Class", f"Name = '{_q(name)}'"):
        if row.get("Active", True):
            return str(row["Id"])
    for row in _find("Class", f"FullyQualifiedName = '{_q(name)}'"):
        if row.get("Active", True):
            return str(row["Id"])
    raise PushError(f"QuickBooks has no class named \"{name}\". Add it in QuickBooks (Settings > All lists > Classes), or change the name in Topside's QuickBooks settings. Class tracking must also be turned on in QuickBooks.")


# --------------------------------------------------------------------------
# What is sent
# --------------------------------------------------------------------------
def _dollars(cents):
    return round(cents / 100, 2)


def _lines(invoice):
    """The invoice lines as plain data (no QuickBooks ids), tax last. Used for the fingerprint and for building the payload."""
    out = []
    for ln in invoice.lines.all().order_by("pk"):
        qty = Decimal(ln.quantity)
        exact = (qty * ln.unit_price_cents).quantize(Decimal(1)) == ln.total_cents and qty > 0
        out.append({"description": (ln.description or "Work")[:4000], "amount": ln.total_cents,
                    "qty": float(qty) if exact else 1, "unit": ln.unit_price_cents if exact else ln.total_cents, "tax": False})
    tax = invoice.total_cents - invoice.subtotal_cents
    if tax:
        pct = (Decimal(invoice.tax_rate) * 100).normalize()
        out.append({"description": f"Sales tax ({pct:f}%)", "amount": tax, "qty": 1, "unit": tax, "tax": True})
    return out


def _facts(invoice, conn):
    job = invoice.job
    return {"number": invoices.number(invoice), "kind": invoice.get_kind_display(), "due": invoice.due_date.isoformat() if invoice.due_date else "",
            "customer": customer_name(job.primary_contact), "job": job_name(job, conn.job_label), "email": job.primary_contact.email,
            "items": [conn.item_name, conn.tax_item_name], "class": class_for(job, conn), "pay": bool(conn.online_pay), "lines": _lines(invoice)}


def fingerprint(invoice, conn=None):
    """A short code for everything that would be sent. Changes whenever the invoice or the settings change."""
    conn = conn or QboConnection.current()
    return hashlib.sha256(json.dumps(_facts(invoice, conn), sort_keys=True, default=str).encode()).hexdigest()


def _payload(invoice, conn, customer_id, item_id, tax_item_id, with_pay=True, class_id=""):
    lines = []
    for ln in _lines(invoice):
        detail = {"ItemRef": {"value": tax_item_id if ln["tax"] else item_id}, "Qty": ln["qty"], "UnitPrice": _dollars(ln["unit"]), "TaxCodeRef": {"value": "NON"}}
        if class_id:
            detail["ClassRef"] = {"value": class_id}
        lines.append({"DetailType": "SalesItemLineItemDetail", "Description": ln["description"], "Amount": _dollars(ln["amount"]), "SalesItemLineItemDetail": detail})
    when = timezone.localdate(invoice.sent_at) if invoice.sent_at else timezone.localdate()
    body = {"DocNumber": invoices.number(invoice), "CustomerRef": {"value": customer_id}, "TxnDate": when.isoformat(), "Line": lines,
            "PrivateNote": f"Made by Topside: {invoice.get_kind_display()} invoice {invoices.number(invoice)}", "EmailStatus": "NotSet"}
    if invoice.due_date:
        body["DueDate"] = invoice.due_date.isoformat()
    email = (invoice.job.primary_contact.email or "").strip()
    if email:
        body["BillEmail"] = {"Address": email[:100]}
    if with_pay and conn.online_pay:
        body["AllowOnlineCreditCardPayment"] = True
        body["AllowOnlineACHPayment"] = True
    return body


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------
def _ids(invoice, conn, fresh=False):
    contact, job = invoice.job.primary_contact, invoice.job
    if fresh:
        contact.qbo_id = job.qbo_id = ""
    if not contact.qbo_id:
        contact.qbo_id = _customer_id(contact)
        contact.save(update_fields=["qbo_id"])
        job.qbo_id = ""
    if not job.qbo_id:
        job.qbo_id = _job_customer_id(job, contact.qbo_id, conn.job_label)
        job.save(update_fields=["qbo_id"])
    return job.qbo_id, _item_id(conn.item_name), _item_id(conn.tax_item_name)


def _send(invoice, conn, fresh=False):
    """One attempt. Returns 'created' or 'updated'."""
    cust, item, tax_item = _ids(invoice, conn, fresh)
    cls = class_for(invoice.job, conn)
    class_id = _class_id(cls) if cls else ""
    digest = fingerprint(invoice, conn)
    for with_pay in (True, False):
        body = _payload(invoice, conn, cust, item, tax_item, with_pay, class_id)
        try:
            if invoice.qbo_id:
                body.update({"Id": invoice.qbo_id, "SyncToken": invoice.qbo_sync_token or "0", "sparse": True})
                reply = qbo_api.post("invoice", body, request_id=f"inv{invoice.pk}u{invoice.qbo_sync_token or 0}-{digest[:16]}")
                action = "updated"
            else:
                reply = qbo_api.post("invoice", body, request_id=f"inv{invoice.pk}c-{digest[:20]}")
                action = "created"
            break
        except qbo_api.QboError as exc:
            # Some companies refuse the online-payment switches; send the invoice without them rather than not at all.
            if with_pay and conn.online_pay and exc.status == 400 and "online" in str(exc).lower():
                continue
            raise
    doc = reply.get("Invoice") or {}
    if not doc.get("Id"):
        raise PushError("QuickBooks answered but did not say which invoice it made.")
    invoice.qbo_id = str(doc["Id"])[:30]
    invoice.qbo_sync_token = str(doc.get("SyncToken", ""))[:20]
    invoice.source_ref = invoices.number(invoice)
    invoice.qbo_hash = digest
    invoice.qbo_synced_at = timezone.now()
    invoice.qbo_error = ""
    link = doc.get("InvoiceLink") or ""
    if not link and conn.online_pay:
        link = _pay_link(invoice.qbo_id)
    invoice.qbo_pay_url = link[:600] if link.startswith("https://") else ""
    invoice.save(update_fields=["qbo_id", "qbo_sync_token", "source_ref", "qbo_hash", "qbo_synced_at", "qbo_error", "qbo_pay_url", "updated_at"])
    return action


def _pay_link(qbo_id):
    """QuickBooks' payment page for the invoice, or '' (the invoice is still in QuickBooks; the customer just sees no Pay button)."""
    try:
        doc = qbo_api.get(f"invoice/{qbo_id}", {"include": "invoiceLink"}).get("Invoice") or {}
    except qbo_api.QboError:
        return ""
    return doc.get("InvoiceLink") or ""


def push(invoice, force=False):
    """
    Create or update the invoice in QuickBooks. Returns a dict: ok, action (created / updated / unchanged / skipped / failed), message.
    Never raises; a failure is saved on the invoice.
    """
    invoice = Invoice.objects.select_related("job__primary_contact").get(pk=invoice.pk)
    if not ready():
        return {"ok": False, "action": "skipped", "message": "Sending invoices to QuickBooks is turned off."}
    if invoice.status == Invoice.Status.DRAFT:
        return {"ok": False, "action": "skipped", "message": "Send the invoice to the customer first; it goes to QuickBooks then."}
    if invoice.status == Invoice.Status.VOID:
        return void(invoice)
    conn = QboConnection.current()
    if invoice.qbo_id and not force and invoice.qbo_hash == fingerprint(invoice, conn):
        return {"ok": True, "action": "unchanged", "message": "QuickBooks already has this invoice as it is now."}
    try:
        with changelog.actor("QuickBooks"):
            try:
                action = _send(invoice, conn)
            except qbo_api.QboError as exc:
                if exc.status == 400 and invoice.qbo_id and "stale" in str(exc).lower():
                    invoice.qbo_sync_token = _current_token(invoice.qbo_id)        # edited in QuickBooks since: take its latest version
                    invoice.save(update_fields=["qbo_sync_token"])
                    action = _send(invoice, conn)
                elif exc.status in (400, 404) and (invoice.job.primary_contact.qbo_id or invoice.job.qbo_id):
                    action = _send(invoice, conn, fresh=True)        # a saved id may point at something deleted in QuickBooks
                else:
                    raise
    except (qbo_api.QboError, PushError) as exc:
        return _failed(invoice, str(exc))
    except Exception as exc:                                       # the customer must never see a crash because of QuickBooks
        log.exception("Invoice push failed")
        return _failed(invoice, f"Unexpected problem ({type(exc).__name__}).")
    try:
        from . import qbo_notes
        qbo_notes.auto(invoice.job_id)               # the job now exists in QuickBooks: send its notes too, if that is turned on
    except Exception:
        log.exception("Could not start the QuickBooks notes send")
    return {"ok": True, "action": action, "message": f"Invoice {invoices.number(invoice)} {action} in QuickBooks."}


def _current_token(qbo_id):
    doc = qbo_api.get(f"invoice/{qbo_id}").get("Invoice") or {}
    return str(doc.get("SyncToken", "0"))[:20]


def _failed(invoice, message):
    message = message[:300]
    Invoice.objects.filter(pk=invoice.pk).update(qbo_error=message)
    return {"ok": False, "action": "failed", "message": message}


def void(invoice):
    """Void the invoice in QuickBooks too (it keeps the number and stays on the books at $0)."""
    invoice = Invoice.objects.get(pk=invoice.pk)
    if not ready():
        return {"ok": False, "action": "skipped", "message": "Sending invoices to QuickBooks is turned off."}
    if not invoice.qbo_id:
        return {"ok": True, "action": "skipped", "message": "This invoice was never sent to QuickBooks."}
    if invoice.qbo_hash == "void":
        return {"ok": True, "action": "unchanged", "message": "Already void in QuickBooks."}
    try:
        token = invoice.qbo_sync_token or _current_token(invoice.qbo_id)
        try:
            qbo_api.post("invoice", {"Id": invoice.qbo_id, "SyncToken": token}, {"operation": "void"}, request_id=f"void{invoice.pk}-{token}")
        except qbo_api.QboError as exc:
            if exc.status == 400 and "stale" in str(exc).lower():
                token = _current_token(invoice.qbo_id)
                qbo_api.post("invoice", {"Id": invoice.qbo_id, "SyncToken": token}, {"operation": "void"}, request_id=f"void{invoice.pk}-{token}")
            else:
                raise
    except (qbo_api.QboError, PushError) as exc:
        return _failed(invoice, str(exc))
    Invoice.objects.filter(pk=invoice.pk).update(qbo_hash="void", qbo_pay_url="", qbo_error="", qbo_synced_at=timezone.now())
    return {"ok": True, "action": "voided", "message": f"Invoice {invoices.number(invoice)} voided in QuickBooks."}


def auto(invoice):
    """Called when an invoice goes to the customer. Sends it the first time; never raises and never slows the customer's link by more than the call."""
    try:
        if ready() and not Invoice.objects.filter(pk=invoice.pk).exclude(qbo_id="").exists():
            return push(invoice)
    except Exception:
        log.exception("Automatic QuickBooks send failed")
    return None


# --------------------------------------------------------------------------
# What the office sees on the invoice page
# --------------------------------------------------------------------------
def status(invoice):
    """{show, state, text, can_send, can_void}. Nothing is shown when invoices are not going to QuickBooks at all."""
    conn = QboConnection.current()
    if getattr(settings, "DEMO_MODE", False) or conn.status == QboConnection.Status.DISCONNECTED or not conn.push_invoices:
        return {"show": False}
    base = {"show": True, "can_send": False, "can_void": False}
    if conn.status != QboConnection.Status.CONNECTED:
        return {**base, "state": "off", "text": "QuickBooks needs to be reconnected before invoices can go over."}
    if invoice.status == Invoice.Status.DRAFT:
        return {**base, "state": "draft", "text": "This goes to QuickBooks when you send it to the customer."}
    if invoice.status == Invoice.Status.VOID:
        if invoice.qbo_id and invoice.qbo_hash != "void":
            return {**base, "state": "stale", "text": "Void here, but still open in QuickBooks.", "can_void": True}
        return {**base, "state": "void", "text": "Void in QuickBooks too." if invoice.qbo_id else "Not in QuickBooks."}
    if not invoice.qbo_id:
        return {**base, "state": "error" if invoice.qbo_error else "missing", "can_send": True,
                "text": "Not in QuickBooks yet." + (f" {invoice.qbo_error}" if invoice.qbo_error else "")}
    if invoice.qbo_error:
        return {**base, "state": "error", "can_send": True, "text": f"The last update to QuickBooks failed. {invoice.qbo_error}"}
    if invoice.qbo_hash != fingerprint(invoice, conn):
        return {**base, "state": "stale", "can_send": True, "text": "Changed since it was sent to QuickBooks. Update it there."}
    pay = " Customers can pay online." if invoice.qbo_pay_url else (" No online payment page yet." if conn.online_pay else "")
    return {**base, "state": "ok", "text": "In QuickBooks, up to date." + pay, "can_send": True}
