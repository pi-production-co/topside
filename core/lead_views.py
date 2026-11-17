"""Phase A views: the public Request an estimate page, Log a call on a prospect, and Reports > Lead sources (rules in core/leads.py)."""
from datetime import date
from urllib.parse import quote

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import branding, call_queue, call_views, estimate_share, intake, lead_lists, leads, text_consent
from .models import Prospect
from .roles import sees_sales_report


def request_estimate_page(request):
    """Public. Shows nothing private; the answer is the same whether or not the person is already in the system."""
    b = branding.current(request)
    company = branding.site_title(request)
    ctx = {"name": company, "color": b.primary_color or branding.STOCK_COLOR, "logo": branding._url(b.logo), "demo": getattr(settings, "DEMO_MODE", False),
           "wording": text_consent.wording(company, b.text_sender_name), "email": b.company_email, "phone": b.company_phone, "needs": leads.NEEDS,
           "form": {}, "error": "", "done": False, "texts": False, "questions": intake.questions(), "max_photos": intake.MAX_PHOTOS, "photo_note": ""}
    if request.method == "POST":
        p = request.POST
        ctx["form"] = {k: p.get(k, "") for k in ("name", "phone", "email", "address", "city", "zip_code", "need", "message")}
        ctx["form"]["consent"] = bool(p.get("consent"))
        try:
            answers, values = intake.collect(p, ctx["questions"])
        except intake.IntakeError as exc:
            answers, values = [], {}
            ctx["error"] = str(exc)
        ctx["form"].update(values or {f"q_{q.pk}": (p.get(f"q_{q.pk}") or "") for q in ctx["questions"]})
        if p.get("website"):                                   # a hidden box only robots fill in
            ctx["done"] = True
        elif ctx["error"]:
            pass
        else:
            try:
                res = leads.request_estimate(p.get("name"), p.get("phone"), p.get("email"), p.get("address"), p.get("city"), p.get("zip_code"), p.get("need"),
                                             p.get("message"), bool(p.get("consent")), estimate_share.client_ip(request), company, sender=b.text_sender_name, answers=answers)
                ctx["done"], ctx["texts"] = True, res["texts"]
                pr = res["prospect"]
                intake.save_answers(pr, answers)
                saved, skipped = intake.save_photos(pr, request.FILES.getlist("photos"))
                from . import after_hours
                after_hours.web_request(pr, res["repeat"])                       # after hours: tell whoever is on call (never raises)
                if skipped:
                    ctx["photo_note"] = f"{skipped} file{'s' if skipped != 1 else ''} could not be used (only pictures, up to {intake.MAX_PHOTOS})."
                link = request.build_absolute_uri(reverse("admin:core_prospect_change", args=[pr.pk]))
                estimate_share.notify_staff(
                    f"New website request: {pr.name[:80]}" + (" (asked again)" if res["repeat"] else ""),
                    f"{pr.name} asked for an estimate on the website.\nPhone: {pr.phone or '(none)'}\nEmail: {pr.email or '(none)'}\n"
                    f"{'They are already a customer. ' if res['customer'] else ''}{'They were already on the Prospects list; their request was added. ' if res['repeat'] else ''}\n"
                    f"Open it: {link}")
            except leads.LeadError as exc:
                ctx["error"] = str(exc)
    for q in ctx["questions"]:
        q.value = ctx["form"].get(f"q_{q.pk}", "")
        q.field = f"q_{q.pk}"
    return render(request, "core/request_estimate.html", ctx)


def prospect_log_call(request, pk):
    if request.method != "POST":
        raise Http404
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    prospect = Prospect.objects.filter(pk=pk).first()
    if not prospect:
        raise Http404
    if request.POST.get("next") == "timeline":
        back = reverse("prospect_timeline", args=[pk])
    else:
        back = reverse("call_queue") + (("?list=" + quote(request.POST.get("list", "")[:1000])) if request.POST.get("list") else "") if request.POST.get("next") == "queue" else reverse("admin:core_prospect_change", args=[pk])
        if request.POST.get("next") == "queue" and request.POST.get("auto"):
            back += ("&" if "?" in back else "?") + "auto=1&go=1"             # power dial: the next person is called after a short countdown
    try:
        follow = (request.POST.get("follow_up") or "").strip()
        try:
            follow_up = date.fromisoformat(follow) if follow else None
        except ValueError:
            raise leads.LeadError("That follow-up date doesn't look right.")
        leads.log_call(prospect, request.user, request.POST.get("outcome"), request.POST.get("text", ""), follow_up)
        messages.success(request, "Call logged.")
    except leads.LeadError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(back)


@never_cache
def call_queue_page(request):
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    from . import lead_inbox
    lead_inbox.poll_if_stale()
    scope = "all" if request.GET.get("scope") == "all" else "mine"
    order = "wait" if request.GET.get("order") == "wait" else "score"
    listq = (request.GET.get("list") or "")[:1000]
    q = call_queue.build(request.user, scope, order=order)
    if listq:                                                # work only the people a saved list shows
        keep = lead_lists.ids(request.user, listq)
        q["items"] = [i for i in q["items"] if i["prospect"].pk in keep]
        q["total"] = len(q["items"])
    items = q["items"]
    pick = request.GET.get("p", "")
    current = next((i for i in items if str(i["prospect"].pk) == pick), items[0] if items else None)
    others = [i for i in items if i is not current][:call_queue.SHOWN]
    auto = bool(request.GET.get("auto"))
    can_call = call_views.can_call(request)
    ctx = {**admin.site.each_context(request), "title": "Call queue", "auto": auto, "go": auto and can_call and bool(request.GET.get("go")) and not request.GET.get("p"),
           "call_scripts": _scripts_for(current["prospect"], request.user) if current else [], "mine_today": call_queue.today_counts(request.user), "listq": listq, "listq_enc": quote(listq), "q": q, "current": current, "scope": scope, "order": order,
           "others": others, "outcomes": leads.OUTCOMES,
           "more": max(0, q["total"] - 1 - len(others)), "can_call": can_call, "today": timezone.localdate()}
    return render(request, "core/call_queue.html", ctx)


@never_cache
def lead_sources_page(request):
    if not sees_sales_report(request):
        raise PermissionDenied
    today = timezone.localdate()
    options = leads.periods(today)
    key = request.GET.get("period") if request.GET.get("period") in {o[0] for o in options} else "90"
    _k, label, start, end = next(o for o in options if o[0] == key)
    rows, total = leads.source_report(start, end)
    funnel, not_a_fit = leads.funnel(start, end)
    ctx = {**admin.site.each_context(request), "title": "Lead sources", "funnel": funnel, "not_a_fit": not_a_fit, "rows": rows, "total": total, "periods": [(o[0], o[1]) for o in options], "period": key,
           "label": label, "start": start, "end": end, "form_url": request.build_absolute_uri(reverse("request_estimate"))}
    return render(request, "core/lead_sources.html", ctx)


@never_cache
def prospect_timeline(request, pk):
    if not request.user.has_perm("core.view_prospect"):
        raise PermissionDenied
    prospect = get_object_or_404(Prospect.objects.select_related("assigned_to"), pk=pk)
    from . import lead_inbox, lead_score, lead_timeline
    lead_inbox.poll_if_stale()
    events = lead_timeline.build(prospect)
    unseen = prospect.emails.filter(seen=False).exists()
    if unseen and request.user.has_perm("core.change_prospect"):
        prospect.emails.filter(seen=False).update(seen=True)
    last_reply = prospect.emails.first()
    from . import ai_assist, sms
    from .models import CallSettings
    draft = request.session.pop(f"ai_draft_{pk}", None)
    from . import lead_stall
    quiet = lead_stall.quiet_days(prospect) if lead_stall.queryset().filter(pk=prospect.pk).exists() else 0
    ctx = {**admin.site.each_context(request), "title": prospect.name, "p": prospect, "events": events, "unseen": unseen, "can_email": bool(prospect.email) and not prospect.email_opt_out,
           "reply_subject": ("Re: " + last_reply.subject.removeprefix("Re: ")) if last_reply and last_reply.subject else "", "score": lead_score.score(prospect),
           "outcomes": leads.OUTCOMES, "snippets": _snippets_for(prospect, request.user), "can_edit": request.user.has_perm("core.change_prospect"), "can_hear": request.user.has_perm("core.view_callrecord"),
           "quiet": quiet, "ai_on": ai_assist.enabled(), "draft": draft, "can_text": CallSettings.current().texting and sms.configured() and bool(sms.normalize(prospect.phone)) and not prospect.sms_opt_out}
    if draft and draft.get("kind") == "email" and draft.get("subject"):
        ctx["reply_subject"] = draft["subject"]
    return render(request, "core/lead_timeline.html", ctx)


def _snippets_for(prospect, user):
    from . import snippets
    from .models import Snippet
    brand = branding.current()
    out = []
    from . import sms
    from .models import CallSettings
    texting_on = CallSettings.current().texting and sms.configured()
    for s in Snippet.objects.filter(active=True):
        subject, body = snippets.render(s, prospect, brand, user)
        out.append({"id": s.pk, "name": s.name, "kind": s.kind, "kind_label": s.get_kind_display(), "subject": subject, "body": body,
                    "can_send": s.kind == "email" and bool(prospect.email) and not prospect.email_opt_out,
                    "can_text": s.kind == "text" and texting_on and bool(sms.normalize(prospect.phone)) and not prospect.sms_opt_out})
    return out


def _scripts_for(prospect, user):
    from . import snippets
    from .models import Snippet
    brand = branding.current()
    return [{"name": s.name, "body": snippets.render(s, prospect, brand, user)[1]} for s in Snippet.objects.filter(active=True, kind=Snippet.Kind.SCRIPT)]


def prospect_reply(request, pk):
    from . import lead_inbox
    if request.method != "POST":
        raise Http404
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    prospect = get_object_or_404(Prospect, pk=pk)
    try:
        subject = lead_inbox.reply(prospect, request.user, request.POST.get("subject", ""), request.POST.get("body", ""))
        messages.success(request, f"Emailed {prospect.name}: {subject}")
    except lead_inbox.InboxError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]))
