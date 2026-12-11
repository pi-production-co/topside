"""Accounting > QuickBooks link: the Web Connector's door (/qbd/service/) and the owner's setup and status page. Rules in core/qbd.py."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import escape as escape_html
from django.views.decorators.csrf import csrf_exempt

from . import qbd, qbd_invoices, qbd_match, qbd_settings, qbd_start
from .models import QbdJob, QbdRecord


@csrf_exempt
def service(request):
    """Answers the Web Connector. No sign-in cookie here: it proves itself with its own username and password inside the conversation."""
    if request.method in ("GET", "HEAD"):
        # The Web Connector first does a plain GET of this address to check the site's certificate; refusing it (405) stops it adding the app.
        # Nothing about the setup is revealed here.
        return HttpResponse("Topside QuickBooks link. This address is for the QuickBooks Web Connector.", content_type="text/plain")
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        out = qbd.soap_call(request.body)
    except qbd.QbdError:
        return HttpResponse("Bad request.", status=400, content_type="text/plain")
    return HttpResponse(out, content_type="text/xml; charset=utf-8")


def _base(request):
    return "https://" + request.get_host()


def qwc_download(request):
    if not request.user.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    resp = HttpResponse(qbd.qwc_file(_base(request)), content_type="application/octet-stream")
    resp["Content-Disposition"] = 'attachment; filename="Topside.qwc"'
    return resp


def link_page(request):
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "password":
                pw = qbd.reset_password(u)
                messages.success(request, f"New Web Connector password (shown once, copy it now): {pw}")
            elif act == "settings":
                hours = request.POST.get("refresh_hours", "")
                qbd.save_settings(u, username=request.POST.get("username", ""), enabled=bool(request.POST.get("enabled")), read_only=bool(request.POST.get("read_only")),
                                  company_file=request.POST.get("company_file", ""), writes_allowed=bool(request.POST.get("writes_allowed")),
                                  refresh_hours=int(hours) if hours.isdigit() else -1)
                messages.success(request, "Saved.")
            elif act == "new_ids":
                qbd.new_ids(u)
                messages.success(request, "New IDs made. Download Topside.qwc again; the old file will no longer match.")
            elif act == "clear":
                n = qbd.clear_waiting(u)
                messages.success(request, f"Cleared {n} waiting request{'s' if n != 1 else ''}.") if n else messages.info(request, "Nothing was waiting.")
            elif act == "check":
                qbd.enqueue_reads(u)
                messages.success(request, "Queued. The Web Connector picks it up on its next run (or press Update Selected in the Web Connector).")
            else:
                raise ValidationError("Unknown action.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_link"))
    lk = qbd.link()
    counts = dict(QbdRecord.objects.values_list("kind").annotate(n=Count("id")))
    return render(request, "core/qbd_link.html", {
        **admin.site.each_context(request), "title": "QuickBooks link", "lk": lk, "manage": manage, "jobs": QbdJob.objects.order_by("-id")[:25],
        "counts": [(qbd.LABELS[k], counts.get(r, 0)) for k, r in (("accounts", "account"), ("customers", "customer"), ("vendors", "vendor"), ("items", "item"))],
        "base": _base(request), "waiting": qbd.pending(), "refresh_choices": qbd.REFRESH_CHOICES, "writes_open": qbd.writes_open(lk),
    })


def invoices_page(request):
    """Send deposit and final invoices to QuickBooks. Everyone who can see the link page may look; the owner sends."""


    from . import qbd_invoices
    from .models import Invoice, QbdPush
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")

    def since_from(raw):
        return qbd_start.page_since(raw, None, qbd_start.FALLBACK_DAYS)        # r371: the saved start date, else the old 14 days

    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        since = since_from(request.POST.get("since"))
        act = request.POST.get("action")
        if act == "reset":
            push = QbdPush.objects.filter(pk=int(request.POST.get("push") or 0)).first()
            try:
                if push is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked in QuickBooks and the invoice is not there.")
                qbd_invoices.reset(push, u)
                messages.success(request, "Reset. It can be sent again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        else:
            ids = [int(i) for i in request.POST.getlist("invoice") if i.isdigit()][:qbd_invoices.MAX_PER_SEND]
            sent, problems = 0, []
            for inv in Invoice.objects.filter(pk__in=ids).select_related("job", "job__primary_contact"):
                try:
                    qbd_invoices.send(inv, u, since)
                    sent += 1
                except ValidationError as e:
                    problems.append(f"{qbd.invoices_number(inv)}: {' '.join(e.messages)}")
            if sent:
                messages.success(request, f"{sent} invoice{'s' if sent != 1 else ''} queued. The Web Connector sends them the next time it runs.")
            for p in problems[:5]:
                messages.error(request, p)
        return HttpResponseRedirect(reverse("qbd_invoices") + f"?since={since.isoformat()}")
    since = since_from(request.GET.get("since"))
    lk = qbd.link()
    ready, waiting_reason = [], {}
    recent = []
    for inv in Invoice.objects.exclude(status=Invoice.Status.VOID).select_related("job", "job__primary_contact").prefetch_related("lines").order_by("-pk")[:8]:
        why = qbd_invoices.blocked(inv, since, lk) if inv.kind in qbd_invoices.KINDS else f"{inv.get_kind_display()} invoices are not sent yet."
        recent.append({"number": qbd.invoices_number(inv), "job": inv.job.job_number, "status": inv.get_status_display(), "kind": inv.get_kind_display(), "why": why or "Ready: tick it above."})
    waiting = _waiting("invoice", since, lk)
    for inv in qbd_start.kind("invoice").due(since).prefetch_related("lines")[:400]:
        why = qbd_invoices.blocked(inv, since, lk) if inv.kind in qbd_invoices.KINDS else f"{inv.get_kind_display()} invoices are not sent yet."
        if inv.kind not in qbd_invoices.KINDS:
            continue
        if not why:
            ready.append({"invoice": inv, "number": qbd.invoices_number(inv), "amount": f"{inv.total_cents / 100:,.2f}", "customer": qbd_invoices.matched_record(inv.job)})
        elif why not in ("Sent before the start date.", "Not sent to the customer yet.", "Already in QuickBooks.", "On its way to QuickBooks."):
            waiting_reason[why] = waiting_reason.get(why, 0) + 1
    pushes = list(QbdPush.objects.select_related("invoice", "invoice__job").order_by("-id")[:30])
    return render(request, "core/qbd_invoices.html", {**admin.site.each_context(request), "title": "Send invoices to QuickBooks", "manage": manage, "since": since, "ready": ready[:100], "ready_total": len(ready),
                                                    "skipped": sorted(waiting_reason.items(), key=lambda kv: -kv[1]), "recent": recent, "pushes": pushes, "writes_open": qbd.writes_open(lk), "max": qbd_invoices.MAX_PER_SEND,
                                                    **waiting, **qbd_start.page_note(since, lk)})


def payments_page(request):
    """Send customer payments to QuickBooks as Receive Payments. Everyone who can see the link page may look; the owner sends."""


    from . import qbd_payments
    from .models import Payment, QbdPaymentPush
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")

    def since_from(raw):
        return qbd_start.page_since(raw, None, qbd_start.FALLBACK_DAYS)        # r371: the saved start date, else the old 14 days

    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        since = since_from(request.POST.get("since"))
        if request.POST.get("action") == "reset":
            push = QbdPaymentPush.objects.filter(pk=int(request.POST.get("push") or 0)).first()
            try:
                if push is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked in QuickBooks and the payment is not there.")
                qbd_payments.reset(push, u)
                messages.success(request, "Reset. It can be sent again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        else:
            ids = [int(i) for i in request.POST.getlist("payment") if i.isdigit()][:qbd_payments.MAX_PER_SEND]
            sent, problems = 0, []
            for pay in Payment.objects.filter(pk__in=ids).select_related("invoice", "invoice__job"):
                try:
                    qbd_payments.send(pay, u, since)
                    sent += 1
                except ValidationError as e:
                    problems.append(f"{qbd.invoices_number(pay.invoice)} ${pay.amount_cents / 100:,.2f}: {' '.join(e.messages)}")
            if sent:
                messages.success(request, f"{sent} payment{'s' if sent != 1 else ''} queued. The Web Connector sends them the next time it runs.")
            for p in problems[:5]:
                messages.error(request, p)
        return HttpResponseRedirect(reverse("qbd_payments") + f"?since={since.isoformat()}")
    since = since_from(request.GET.get("since"))
    lk = qbd.link()
    ready, waiting_reason, recent = [], {}, []
    for pay in Payment.objects.select_related("invoice", "invoice__job", "invoice__job__primary_contact").order_by("-pk")[:8]:
        why = qbd_payments.blocked(pay, since, lk)
        recent.append({"payment": pay, "number": qbd.invoices_number(pay.invoice), "amount": f"{pay.amount_cents / 100:,.2f}", "why": why or "Ready: tick it above."})
    waiting = _waiting("payment", since, lk)
    for pay in qbd_start.kind("payment").due(since)[:400]:
        why = qbd_payments.blocked(pay, since, lk)
        row = {"payment": pay, "number": qbd.invoices_number(pay.invoice), "amount": f"{pay.amount_cents / 100:,.2f}", "customer": qbd_invoices.matched_record(pay.invoice.job),
               "lookup": not qbd_payments.sent_invoice_id(pay)}
        if not why:
            ready.append(row)
        elif why not in ("Received before the start date.", "Already in QuickBooks.", "On its way to QuickBooks."):
            waiting_reason[why] = waiting_reason.get(why, 0) + 1
    pushes = list(QbdPaymentPush.objects.select_related("payment", "payment__invoice", "job").order_by("-id")[:30])
    for q in pushes:
        q.number, q.amount, q.note = qbd.invoices_number(q.payment.invoice), f"{q.payment.amount_cents / 100:,.2f}", qbd_payments.note(q)
    return render(request, "core/qbd_payments.html", {**admin.site.each_context(request), "title": "Send payments to QuickBooks", "manage": manage, "since": since, "ready": ready[:100], "ready_total": len(ready),
                                                    "skipped": sorted(waiting_reason.items(), key=lambda kv: -kv[1]), "recent": recent, "pushes": pushes, "writes_open": qbd.writes_open(lk), "max": qbd_payments.MAX_PER_SEND,
                                                    "undeposited": lk.undeposited_account, **waiting, **qbd_start.page_note(since, lk)})


def payouts_page(request):
    """Send each Stripe payout to QuickBooks as one bank deposit. Everyone who can see the link page may look; the owner refreshes and sends."""


    from . import qbd_payouts, stripe_pay
    from .models import StripePayout
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")

    def since_from(raw):
        return qbd_start.page_since(raw, None, 30)                              # r371: the saved start date, else the old 30 days

    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        since = since_from(request.POST.get("since"))
        act = request.POST.get("action")
        try:
            if act == "refresh":
                made, changed = qbd_payouts.refresh(since)
                messages.success(request, f"Asked Stripe: {made} new payout{'s' if made != 1 else ''}, {changed} updated.")
            elif act == "reset":
                po = StripePayout.objects.filter(pk=int(request.POST.get("payout") or 0)).first()
                if po is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked in QuickBooks and the deposit is not there.")
                qbd_payouts.reset(po, u)
                messages.success(request, "Reset. It can be sent again.")
            else:
                ids = [int(i) for i in request.POST.getlist("payout") if i.isdigit()][:qbd_payouts.MAX_PER_SEND]
                sent = 0
                for po in StripePayout.objects.filter(pk__in=ids):
                    try:
                        qbd_payouts.send(po, u, since)
                        sent += 1
                    except ValidationError as e:
                        messages.error(request, f"{po.po_id}: {' '.join(e.messages)}")
                if sent:
                    messages.success(request, f"{sent} deposit{'s' if sent != 1 else ''} queued. The Web Connector sends them the next time it runs.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        except stripe_pay.StripeError as e:
            messages.error(request, f"Stripe: {e}")
        return HttpResponseRedirect(reverse("qbd_payouts") + f"?since={since.isoformat()}")
    since = since_from(request.GET.get("since"))
    lk = qbd.link()
    rows, ready = [], 0
    for po in StripePayout.objects.filter(arrived_on__gte=since)[:100]:
        why = qbd_payouts.blocked(po, since, lk)
        pays, fee, _w = qbd_payouts.analyse(po) if not why else ([], 0, "")
        rows.append({"payout": po, "why": why, "amount": f"{po.amount_cents / 100:,.2f}", "fee": f"{sum(ln['fee'] for ln in po.lines) / 100:,.2f}", "count": len(po.lines), "ready": not why})
        ready += 0 if why else 1
    waiting = _waiting("payout", since, lk)
    return render(request, "core/qbd_payouts.html", {**admin.site.each_context(request), "title": "Send Stripe payouts to QuickBooks", "manage": manage, "since": since, "rows": rows, "ready": ready,
                                                   **waiting, **qbd_start.page_note(since, lk),
                                                   "writes_open": qbd.writes_open(lk), "max": qbd_payouts.MAX_PER_SEND, "bank": lk.bank_account, "fee_account": lk.fee_account, "stripe_mode": stripe_pay.mode()})


def _waiting(key, since, lk):
    """The per-item "waiting for QuickBooks" list and the "entered by hand" list for one kind (r371), for the page's template."""
    rows, total = qbd_start.waiting_rows(key, since, lk)
    return {"waiting_rows": rows, "waiting_total": total, "by_hand": qbd_start.by_hand_rows(key)}


def by_hand(request):
    """POST only (r371): mark something as already entered by hand in QuickBooks, or undo that, then go back to its page. Owners only."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    u = request.user
    if not u.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    key = request.POST.get("kind", "")
    try:
        k = qbd_start.kind(key)
        rid = int(request.POST.get("id") or 0)
        if request.POST.get("action") == "undo":
            label = qbd_start.undo_by_hand(key, rid, u)
            messages.success(request, f"{label} is waiting to go to QuickBooks again.")
        else:
            label = qbd_start.mark_by_hand(key, rid, u, checked=bool(request.POST.get("confirm")))
            messages.success(request, f"{label} is marked as entered by hand in QuickBooks. It will not be sent.")
        back = reverse(k.page)
    except (ValidationError, ValueError) as e:
        messages.error(request, " ".join(getattr(e, "messages", None) or ["That request was not understood."]))
        back = reverse(qbd_start.KINDS[key].page) if key in qbd_start.KINDS else reverse("qbd_link")
    since = (request.POST.get("since") or "").strip()
    return HttpResponseRedirect(back + (f"?since={since}" if since[:4].isdigit() and len(since) == 10 else ""))


def settings_page(request):
    """Pick which QuickBooks items and accounts Topside will use. Everyone who can see the link page may look; the owner saves."""
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        try:
            if request.POST.get("action") == "start":           # r371: its own small form, so saving it never touches the item and account choices
                if qbd_start.save_start(u, request.POST.get("start_on")):
                    messages.success(request, "Start date saved.")
                else:
                    messages.info(request, "Nothing changed.")
                return HttpResponseRedirect(reverse("qbd_settings") + "#qs-start")
            n = qbd_settings.save(u, request.POST)
            messages.success(request, f"Saved ({n} change{'s' if n != 1 else ''}).") if n else messages.info(request, "Nothing changed.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_settings"))
    return render(request, "core/qbd_settings.html", {**admin.site.each_context(request), "title": "QuickBooks items and accounts", "manage": manage, "fields": qbd_settings.options(),
                                                     "missing": qbd_settings.missing(), "has_lists": QbdRecord.objects.filter(kind__in=("item", "account")).exists(), "job_label": qbd.link().job_label,
                                                     "start_on": qbd_start.start_on(), "suggested_start": qbd_start.suggested_start()})


def match_page(request):
    """Review which QuickBooks record each live Topside customer and job is. Owner decides; everyone who can see the link page may look."""
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "run":
                s = qbd_match.run(u)
                messages.success(request, f"Matched {s['customers']} customers, {s['jobs']} jobs and {s['vendors']} vendors by exact name; "
                                          f"{s['customers_suggested'] + s['jobs_suggested'] + s['vendors_suggested']} suggestions are waiting for you.")
            elif act in ("yes", "no"):
                qbd_match.decide(int(request.POST.get("match") or 0), act == "yes", u)
            elif act == "pick":
                kind = request.POST.get("kind") if request.POST.get("kind") in ("contact", "supplier", "subcontractor") else "job"
                target, rec = qbd_match.pick(kind, int(request.POST.get("id") or 0), request.POST.get("q"), u)
                messages.success(request, f"Matched to {rec.full_name or rec.name}.")
            elif act == "yes_close":
                n = 0
                for m in qbd_match.QbdMatch.objects.filter(confirmed=False, rejected=False, how="close"):
                    qbd_match.decide(m.pk, True, u)
                    n += 1
                messages.success(request, f"Confirmed {n} that only differ by punctuation or spacing.")
            else:
                raise ValidationError("Unknown action.")
        except (ValidationError, qbd_match.MatchError) as e:
            messages.error(request, " ".join(getattr(e, "messages", None) or [str(e)]))
        except (qbd_match.QbdMatch.DoesNotExist, qbd_match.Contact.DoesNotExist, qbd_match.Job.DoesNotExist, qbd_match.Supplier.DoesNotExist, qbd_match.Subcontractor.DoesNotExist):
            messages.error(request, "That one is gone.")
        return HttpResponseRedirect(reverse("qbd_match"))
    try:
        rv = qbd_match.review()
        ctx = {**admin.site.each_context(request), "title": "Match to QuickBooks", "manage": manage, **rv,
               "has_lists": QbdRecord.objects.filter(kind="customer").exists(), "no_match_shown": rv["customers_no_match"][:200],
               "jobs_no_match_shown": qbd_match.details_for(rv["jobs_no_match"][:200]), "qb_counts": qbd_match.counts()}
        return render(request, "core/qbd_match.html", ctx)
    except Exception:       # an owner sees what broke instead of a blank 500; everyone else gets the normal error page
        import logging
        import traceback

        logging.getLogger(__name__).exception("Match to QuickBooks page failed")
        if not manage:
            raise
        return HttpResponse("<h1>The Match page hit an error</h1><p>Copy everything below and send it to Claude.</p><pre style='white-space:pre-wrap'>" + escape_html(traceback.format_exc()[-3500:]) + "</pre>", status=500)


def orders_page(request):
    """Send Material orders to QuickBooks as purchase orders. Everyone who can see the link page may look; the owner sends."""


    from . import qbd_invoices, qbd_order_updates, qbd_orders, qbd_sub_order_updates, qbd_sub_orders
    from .models import MaterialOrder, QbdOrderPush, QbdOrderUpdate, QbdSubOrderPush, SubWorkOrder
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")

    def since_from(raw):
        return qbd_start.page_since(raw, None, qbd_start.FALLBACK_DAYS)        # r371: the saved start date, else the old 14 days

    def label(order):
        return order.po_number or f"order {order.pk}"

    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        since = since_from(request.POST.get("since"))
        if request.POST.get("action") == "auto":
            try:
                qbd_orders.set_auto_send(u, bool(request.POST.get("auto")))
                messages.success(request, "Placed orders are now sent to QuickBooks automatically." if request.POST.get("auto") else "Automatic sending is off. Orders are sent by hand.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        elif request.POST.get("action") == "units":
            try:
                qbd_orders.set_send_units(u, bool(request.POST.get("units")))
                messages.success(request, "Each line's unit now goes in QuickBooks' U/M column." if request.POST.get("units") else "Units are written at the end of each line's description again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        elif request.POST.get("action") == "update_reset":
            upd = QbdOrderUpdate.objects.filter(pk=int(request.POST.get("update") or 0)).first()
            try:
                if upd is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked at the purchase order in QuickBooks.")
                qbd_order_updates.reset(upd, u)
                messages.success(request, "Reset. An update can be tried again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        elif request.POST.get("action") == "sub_update_reset":
            upd = QbdOrderUpdate.objects.filter(pk=int(request.POST.get("update") or 0), sub_push__isnull=False).first()
            try:
                if upd is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked at the purchase order in QuickBooks.")
                qbd_sub_order_updates.reset(upd, u)
                messages.success(request, "Reset. An update can be tried again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        elif request.POST.get("action") == "sub_reset":
            push = QbdSubOrderPush.objects.filter(pk=int(request.POST.get("push") or 0)).first()
            try:
                if push is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked in QuickBooks and the purchase order is not there.")
                qbd_sub_orders.reset(push, u)
                messages.success(request, "Reset. It can be sent again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        elif request.POST.get("action") == "sub_send":
            ids = [int(i) for i in request.POST.getlist("sub") if i.isdigit()][:qbd_sub_orders.MAX_PER_SEND]
            sent, problems = 0, []
            for wo in SubWorkOrder.objects.filter(pk__in=ids).select_related("job", "subcontractor"):
                try:
                    qbd_sub_orders.send(wo, u, since)
                    sent += 1
                except ValidationError as e:
                    problems.append(f"{wo.po_number or 'work order ' + str(wo.pk)}: {' '.join(e.messages)}")
            if sent:
                messages.success(request, f"{sent} subcontractor purchase order{'s' if sent != 1 else ''} queued. The Web Connector sends them the next time it runs.")
            for pr in problems[:5]:
                messages.error(request, pr)
        elif request.POST.get("action") == "reset":
            push = QbdOrderPush.objects.filter(pk=int(request.POST.get("push") or 0)).first()
            try:
                if push is None or not request.POST.get("looked"):
                    raise ValidationError("Tick the box to say you looked in QuickBooks and the purchase order is not there.")
                qbd_orders.reset(push, u)
                messages.success(request, "Reset. It can be sent again.")
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
        else:
            ids = [int(i) for i in request.POST.getlist("order") if i.isdigit()][:qbd_orders.MAX_PER_SEND]
            sent, problems = 0, []
            for order in MaterialOrder.objects.filter(pk__in=ids).select_related("job", "supplier"):
                try:
                    qbd_orders.send(order, u, since)
                    sent += 1
                except ValidationError as e:
                    problems.append(f"{label(order)}: {' '.join(e.messages)}")
            if sent:
                messages.success(request, f"{sent} purchase order{'s' if sent != 1 else ''} queued. The Web Connector sends them the next time it runs.")
            for p in problems[:5]:
                messages.error(request, p)
        return HttpResponseRedirect(reverse("qbd_orders") + f"?since={since.isoformat()}")
    since = since_from(request.GET.get("since"))
    lk = qbd.link()
    ready, waiting_reason, recent = [], {}, []
    quiet = ("Placed before the start date.", "Not placed yet.", "Already in QuickBooks.", "On its way to QuickBooks.")
    for order in MaterialOrder.objects.select_related("job", "job__primary_contact", "supplier").prefetch_related("lines").order_by("-pk")[:10]:
        why = qbd_orders.blocked(order, since, lk)
        recent.append({"number": label(order), "supplier": order.supplier.name, "job": order.job.job_number, "status": order.get_status_display(), "why": why or "Ready to send."})
    waiting = _waiting("order", since, lk)
    sub_waiting_rows = _waiting("sub", since, lk)
    for order in qbd_start.kind("order").due(since).prefetch_related("lines")[:400]:
        why = qbd_orders.blocked(order, since, lk)
        if not why:
            priced = qbd_orders.priced_total_cents(order)
            ready.append({"order": order, "number": label(order), "lines": len(order.lines.all()), "priced": priced, "priced_text": f"{priced / 100:,.2f}",
                          "vendor": qbd_orders.matched_vendor(order.supplier), "customer": qbd_invoices.matched_record(order.job)})
        elif why not in quiet:
            waiting_reason[why] = waiting_reason.get(why, 0) + 1
    pushes = list(QbdOrderPush.objects.select_related("order", "order__supplier", "job").order_by("-id")[:30])
    from .qbd_settings import type_label
    wanted = {ln["item"] for p in pushes for ln in p.line_info() if ln.get("item")}
    known = {r.list_id: r for r in QbdRecord.objects.filter(kind="item", list_id__in=wanted)}
    for p in pushes:                                         # an order changed since it was sent can be updated (owner), with the state of the last attempt
        p.last_update = qbd_order_updates.latest(p)
        p.update_line = qbd_order_updates.status_line(p.last_update)
        p.changed = p.outcome == "posted" and bool(p.fingerprint) and p.fingerprint != qbd_orders.fingerprint(p.order, lk)
        p.update_why = qbd_order_updates.blocked(p.order, lk) if p.changed else ""
    for p in pushes:                                         # what QuickBooks made of each line, with the item's name and type instead of its raw id
        p.line_rows = [{**ln, "item_name": known[ln["item"]].full_name if ln.get("item") in known else "",
                        "item_type": type_label(known[ln["item"]].detail) if ln.get("item") in known else ""} for ln in p.line_info()]
    # subcontractor work orders (r336): the same lists, for the labor POs
    sub_ready, sub_waiting, sub_quiet = [], {}, ("Made before the start date.", "Not accepted yet.", "Already in QuickBooks.", "On its way to QuickBooks.")
    for wo in qbd_start.kind("sub").due(since)[:400]:
        why = qbd_sub_orders.blocked(wo, since, lk)
        if not why:
            sub_ready.append({"wo": wo, "number": wo.po_number or "assigned when sent", "amount": f"{qbd_sub_orders.total_cents(wo) / 100:,.2f}",
                              "vendor": qbd_sub_orders.matched_vendor(wo.subcontractor), "customer": qbd_invoices.matched_record(wo.job)})
        elif why not in sub_quiet:
            sub_waiting[why] = sub_waiting.get(why, 0) + 1
    sub_pushes = list(QbdSubOrderPush.objects.select_related("work_order", "work_order__subcontractor", "job").order_by("-id")[:30])
    for p in sub_pushes:                                     # a work order changed since it was sent can be updated (owner), with the state of the last attempt
        p.last_update = qbd_sub_order_updates.latest(p)
        p.update_line = qbd_sub_order_updates.status_line(p.last_update)
        p.changed = p.outcome == "posted" and bool(p.fingerprint) and p.fingerprint != qbd_sub_orders.fingerprint(p.work_order, lk)
        p.update_why = qbd_sub_order_updates.blocked(p.work_order, lk) if p.changed else ""
    return render(request, "core/qbd_orders.html", {
        "sub_ready": sub_ready[:100], "sub_ready_total": len(sub_ready), "sub_skipped": sorted(sub_waiting.items(), key=lambda kv: -kv[1]), "sub_pushes": sub_pushes,
        "sub_item": lk.po_sub_item, **waiting, "sub_waiting_rows": sub_waiting_rows["waiting_rows"], "sub_waiting_total": sub_waiting_rows["waiting_total"],
        "sub_by_hand": sub_waiting_rows["by_hand"], **qbd_start.page_note(since, lk),
        **admin.site.each_context(request), "title": "Send purchase orders to QuickBooks", "manage": manage, "since": since, "ready": ready[:100], "ready_total": len(ready),
        "skipped": sorted(waiting_reason.items(), key=lambda kv: -kv[1]), "recent": recent, "pushes": pushes, "writes_open": qbd.writes_open(lk), "max": qbd_orders.MAX_PER_SEND,
        "has_items": QbdRecord.objects.filter(kind="item").exists(), "auto_on": lk.auto_send_orders, "units_on": lk.send_units})


def order_update_page(request, pk):
    """Update a Material order that is already in QuickBooks: show what would change, and on a yes queue the read that starts it (core/qbd_order_updates.py). Owners only."""
    from django.shortcuts import get_object_or_404

    from . import qbd_order_updates
    from .models import MaterialOrder
    u = request.user
    if not u.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    order = get_object_or_404(MaterialOrder.objects.select_related("job", "supplier"), pk=pk)
    if request.method == "POST":
        try:
            qbd_order_updates.request_update(order, u)
            messages.success(request, "Update queued. The Web Connector first reads the purchase order from QuickBooks and only changes it if that looks safe; the result shows on this page.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_orders"))
    lk = qbd.link()
    try:
        push = order.qbd_push
    except Exception:                                              # noqa: BLE001 - never sent
        push = None
    why = qbd_order_updates.blocked(order, lk)
    detail = qbd_order_updates.describe(order, push, lk) if push is not None else {"header": [], "lines": [], "count": 0}
    return render(request, "core/qbd_order_update.html", {
        **admin.site.each_context(request), "title": "Update a purchase order in QuickBooks", "order": order, "why": why, "detail": detail, "ref": (push.ref_number if push else "") or order.po_number,
        "who": order.supplier.name, "job_number": order.job.job_number})


def sub_order_update_page(request, pk):
    """The same, for a subcontractor work order's purchase order (core/qbd_sub_order_updates.py). Owners only."""
    from django.shortcuts import get_object_or_404

    from . import qbd_sub_order_updates
    from .models import SubWorkOrder
    u = request.user
    if not u.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    wo = get_object_or_404(SubWorkOrder.objects.select_related("job", "subcontractor"), pk=pk)
    if request.method == "POST":
        try:
            qbd_sub_order_updates.request_update(wo, u)
            messages.success(request, "Update queued. The Web Connector first reads the purchase order from QuickBooks and only changes it if that looks safe; the result shows on the Purchase orders page.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_orders"))
    lk = qbd.link()
    try:
        push = wo.qbd_push
    except Exception:                                              # noqa: BLE001 - never sent
        push = None
    why = qbd_sub_order_updates.blocked(wo, lk)
    detail = qbd_sub_order_updates.describe(wo, push) if push is not None else {"header": [], "lines": [], "count": 0}
    return render(request, "core/qbd_order_update.html", {
        **admin.site.each_context(request), "title": "Update a purchase order in QuickBooks", "why": why, "detail": detail, "ref": (push.ref_number if push else "") or wo.po_number or wo.pk,
        "who": wo.subcontractor.company, "job_number": wo.job.job_number})


def items_page(request):
    """Match each price book material to the QuickBooks item it is bought as. Everyone who can see the link page may look; the owner matches."""
    from . import qbd_orders
    from .models import PriceBookItem
    from .qbd_settings import type_label
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    show = "all" if (request.POST.get("show") or request.GET.get("show")) == "all" else "todo"
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "set":
                _pb, rec = qbd_orders.set_item(u, int(request.POST.get("id") or 0), request.POST.get("record") or "")
                messages.success(request, f"Matched to {rec.full_name}." if rec else "Match removed.")
            elif act == "pick":
                _pb, rec = qbd_orders.pick_item(u, int(request.POST.get("id") or 0), request.POST.get("q"))
                messages.success(request, f"Matched to {rec.full_name}.")
            elif act == "itemset":
                from . import qbd_units
                qbd_units.queue_item_set(u, int(request.POST.get("item") or 0), int(request.POST.get("set") or 0))
                messages.success(request, "Queued. The Web Connector makes the change the next time it runs.")
            elif act == "itemsetall":
                from . import qbd_units
                n = qbd_units.queue_all(u, int(request.POST.get("set") or 0), request.POST.get("expect"))
                messages.success(request, f"{n} item{'s' if n != 1 else ''} queued. The Web Connector makes the changes the next time it runs.")
            elif act == "unitmap":
                from . import qbd_units
                qbd_units.set_map(u, request.POST.get("unit") or "", request.POST.get("qb_unit"))
                messages.success(request, "Saved.")
            elif act == "same":
                n = qbd_orders.accept_same_names(u)
                messages.success(request, f"Matched {n} material{'s' if n != 1 else ''} to the QuickBooks item with exactly the same name.")
            else:
                raise ValidationError("Unknown action.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        except PriceBookItem.DoesNotExist:
            messages.error(request, "That material is gone.")
        return HttpResponseRedirect(reverse("qbd_items") + ("?show=all" if show == "all" else ""))
    rows = qbd_orders.materials(show)
    lk = qbd.link()
    from . import qbd_units
    unit_rows, unit_names = qbd_units.used_units()
    unset = qbd_units.unset_items()
    return render(request, "core/qbd_items.html", {"unit_sets": qbd_units.unit_sets(), "unset_count": len(unset), "settable": list(qbd_units.MOD_TAGS), "can_change": qbd.writes_open(lk), "recent_sets": qbd_units.recent_changes(),"unit_rows": unit_rows, "unit_names": unit_names, "has_unit_sets": bool(unit_names), "units_on": lk.send_units,
        **admin.site.each_context(request), "title": "Match materials to QuickBooks items", "manage": manage, "show": show, "rows": rows[:300], "row_total": len(rows),
        "has_items": QbdRecord.objects.filter(kind="item").exists(), "typed": qbd_orders.typed_lines()[:25], "po_item": lk.po_item, "po_item_type": type_label(lk.po_item.detail) if lk.po_item else "",
        "same_count": sum(1 for r in rows if r["how"] == "Same name")})


def reps_page(request):
    """r395: tie QuickBooks' sales rep initials to Topside people, then fill in empty Estimators from each job's QuickBooks Rep (rules in core/qbd_reps.py)."""
    from . import qbd_reps
    from .models import Employee
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink") and u.has_perm("core.change_job")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        if act == "map":
            pairs = {}
            for initials in request.POST.getlist("initials"):
                raw = request.POST.get(f"emp_{initials}", "")
                pairs[initials] = int(raw) if raw.isdigit() else None
            qbd_reps.save_map(pairs)
            messages.success(request, "Saved who each set of initials is.")
        elif act == "fill":
            n = qbd_reps.fill_blanks()
            messages.success(request, f"Filled in the Estimator on {n} job{'s' if n != 1 else ''} from QuickBooks." if n else "No empty Estimators to fill.")
        elif act == "use_qb":
            raw = request.POST.get("job") or ""
            emp = qbd_reps.use_quickbooks(int(raw)) if raw.isdigit() else None
            if emp:
                messages.success(request, f"Estimator changed to {emp.name}, as in QuickBooks.")
            else:
                messages.info(request, "That job no longer differs from QuickBooks.")
        return HttpResponseRedirect(reverse("qbd_reps"))
    return render(request, "core/qbd_reps.html", {
        **admin.site.each_context(request), "title": "Estimators from QuickBooks", "manage": manage, "reps": qbd_reps.reps(), "jr": qbd_reps.job_reps(),
        "people": list(Employee.objects.order_by("-active", "name").values_list("pk", "name", "active")),
        "has_reps": QbdRecord.objects.filter(kind="salesrep").exists(), "has_rep_data": QbdRecord.objects.filter(kind="customer").exclude(rep="").exists(),
    })


def names_page(request):
    """r409: Topside customers whose name differs from the customer they are in QuickBooks; use QuickBooks' name (rules in core/qb_name_check.py)."""
    from . import qb_name_check as qnc
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_contact")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        P = request.POST
        if P.get("keep"):
            raw = P.get("keep") or ""
            if raw.isdigit() and qnc.keep(int(raw), P.get(f"qb_{raw}", "")):
                messages.success(request, "Kept Topside's name. It comes back only if the name in QuickBooks changes.")
        else:
            picks = []
            for raw in P.getlist("pick"):
                if raw.isdigit():
                    picks.append((int(raw), P.get(f"old_{raw}", ""), P.get(f"new_{raw}", "")))
            n = qnc.apply(u, picks)
            if n:
                messages.success(request, f"Renamed {n} customer{'s' if n != 1 else ''} to their QuickBooks name{'s' if n != 1 else ''}.")
            else:
                messages.info(request, "Nothing was renamed. Tick the customers to rename (the list may also have changed: look again).")
        return HttpResponseRedirect(reverse("qbd_names"))
    rows, counts = qnc.plan()
    return render(request, "core/qbd_names.html", {
        **admin.site.each_context(request), "title": "Customer names from QuickBooks", "manage": manage, "rows": rows[:qnc.SHOW], "more": max(0, len(rows) - qnc.SHOW),
        "counts": counts, "has_list": QbdRecord.objects.filter(kind="customer").exists(), "has_details": qnc.has_details(),
    })
