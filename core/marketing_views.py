"""Marketing > Posts: build a post from a job's photos, get it approved, copy or download it (rules in core/marketing.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import facebook, marketing, marketing_schedule
from .marketing import MarketingError
from .models import Job, MarketingPost, MarketingSettings


def _slot_text(d):
    """Tue Oct 7 at 3:05 PM (no %-d / %-I: those crash on Windows)."""
    return f"{d:%a %b} {d.day} at {d.hour % 12 or 12}:{d:%M} {d:%p}"



def can_see(request):
    return marketing.can_view(request.user)


def can_settings(request):
    return request.user.has_perm("core.change_marketingsettings")


def _need(request, check):
    if not check(request.user):
        raise PermissionDenied


def _back(pk):
    return HttpResponseRedirect(reverse("marketing_post", args=[pk]))


@never_cache
def marketing_home(request):
    _need(request, marketing.can_view)
    q = (request.GET.get("q") or "").strip()
    jobs = Job.objects.filter(files__kind="photo").select_related("site", "primary_contact")
    for word in q.split():
        jobs = jobs.filter(Q(name__icontains=word) | Q(site__address__icontains=word) | Q(site__city__icontains=word) | Q(primary_contact__name__icontains=word) | Q(job_number__icontains=word))
    jobs = list(jobs.annotate(n_photos=Count("files", filter=Q(files__kind="photo")), last=Max("files__created_at")).order_by("-last")[:20])
    posts = list(MarketingPost.objects.select_related("job", "job__site", "job__primary_contact"))
    ctx = {**admin.site.each_context(request), "title": "Marketing posts", "q": q, "jobs": jobs,
           "waiting": [p for p in posts if p.status == "waiting"], "mine": [p for p in posts if p.status in ("draft", "changes")],
           "approved": [p for p in posts if p.status == "approved"][:20], "ready": marketing.ready_jobs() if marketing.can_build(request.user) else [], "queue": marketing_schedule.queue(),
           "can_build": marketing.can_build(request.user), "can_approve": marketing.can_approve(request.user), "can_mark": marketing.can_mark_ok(request.user)}
    return render(request, "core/marketing_home.html", ctx)


@require_POST
def job_ok(request, pk):
    _need(request, marketing.can_mark_ok)
    job = get_object_or_404(Job, pk=pk)
    on = request.POST.get("ok") == "1"
    marketing.set_ok(job, on, request.user)
    messages.success(request, "Recorded: the homeowner said photos are OK to show." if on else "Removed the OK to show photos. Existing posts for this job can no longer be used.")
    return HttpResponseRedirect(request.POST.get("next") or reverse("marketing_home"))


@require_POST
def post_new(request):
    _need(request, marketing.can_build)
    job = get_object_or_404(Job, pk=request.POST.get("job") or 0)
    try:
        marketing.require_ok(job)
    except MarketingError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("marketing_home"))
    before, after = marketing.suggest_pair(job)
    ids = [i for i in (before, after) if i] or [p.pk for p in marketing.photos_of(job)[:1]]
    post = MarketingPost.objects.create(job=job, created_by=request.user, photo_ids=",".join(map(str, ids)),
                                        layout="before_after" if len(ids) == 2 else "single")
    return _back(post.pk)


def _floats(P, pid):
    try:
        vals = [float(P.get(f"blur_{pid}_{k}") or 0) for k in "xywh"]
    except ValueError:
        return None
    return vals if vals[2] > 0 and vals[3] > 0 else None


@never_cache
def post_page(request, pk):
    _need(request, marketing.can_view)
    post = get_object_or_404(MarketingPost.objects.select_related("job", "job__site", "job__primary_contact"), pk=pk)
    builder, approver = marketing.can_build(request.user), marketing.can_approve(request.user)
    if request.method == "POST":
        act = request.POST.get("action", "")
        P = request.POST
        try:
            if act in ("save", "suggest", "submit"):
                if not builder:
                    raise PermissionDenied
                marketing.require_ok(post.job)
                ids = [int(i) for i in P.getlist("photo") if i.isdigit()]
                order = {int(k[6:]): v for k, v in P.items() if k.startswith("order_") and k[6:].isdigit()}
                ids.sort(key=lambda i: (order.get(i) or "99").zfill(3))
                blurs = {i: b for i in ids if (b := _floats(P, i))}
                caps = {n: P.get(f"caption_{n}", "") for n, _ in marketing.NETWORKS}
                marketing.save_choices(post, photo_ids=ids, layout=P.get("layout", ""), shape=P.get("shape", ""), logo=P.get("logo") == "1", blurs=blurs, title=P.get("title", ""), captions=caps)
                if act == "suggest":
                    got, used_ai = marketing.suggest_captions(post)
                    marketing.save_choices(post, photo_ids=ids, layout=post.layout, shape=post.shape, logo=post.logo, blurs=blurs, title=post.title, captions=got)
                    messages.success(request, "Captions written" + (" with the writing helper." if used_ai else " from the standard wording (the writing helper is off).") + " Read and edit them before you send the post for approval.")
                elif act == "submit":
                    marketing.submit(post, request.user)
                    messages.success(request, "Sent for approval.")
                else:
                    messages.success(request, "Saved.")
            elif act in ("approve", "changes"):
                marketing.review(post, request.user, act == "approve", P.get("note", ""))
                messages.success(request, "Approved. It can now be copied or downloaded." if act == "approve" else "Sent back for changes.")
            elif act == "web_on":
                if not marketing.can_approve(request.user):
                    raise PermissionDenied
                marketing.publish_web(post, P.get("web_title", ""), P.get("web_text", ""))
                messages.success(request, "On the website portfolio.")
            elif act == "web_off":
                if not marketing.can_approve(request.user):
                    raise PermissionDenied
                marketing.unpublish_web(post)
                messages.success(request, "Taken off the website portfolio.")
            elif act == "schedule":
                nets = P.getlist("net")
                if P.get("when") == "next" or not P.get("when_at"):
                    when = marketing_schedule.schedule(post, request.user, None, networks=nets)
                else:
                    from datetime import datetime
                    try:
                        naive = datetime.strptime(P["when_at"], "%Y-%m-%dT%H:%M")
                    except ValueError:
                        raise MarketingError("That date and time was not understood.")
                    when = marketing_schedule.schedule(post, request.user, timezone.make_aware(naive), networks=nets)
                messages.success(request, "Scheduled for " + _slot_text(timezone.localtime(when)) + ". It goes out within the hour after that.")
            elif act == "unschedule":
                if not marketing.can_approve(request.user):
                    raise PermissionDenied
                marketing_schedule.unschedule(post)
                messages.success(request, "Taken off the schedule.")
            elif act == "post_now":
                done, problems = [], []
                for net in marketing_schedule.clean_networks(P.getlist("net")):
                    if getattr(post, f"{net}_post_id"):
                        continue
                    try:
                        marketing_schedule.post_to(post, request.user, net)
                        done.append(net.capitalize())
                    except facebook.FacebookError as exc:
                        problems.append(f"{net.capitalize()}: {exc}")
                if done:
                    messages.success(request, "Posted on " + " and ".join(done) + ".")
                for text in problems:
                    messages.error(request, text)
            elif act == "facebook":
                facebook.publish(post, request.user)
                messages.success(request, "Posted on Facebook.")
            elif act == "delete":
                if not (request.user.has_perm("core.delete_marketingpost") or post.created_by_id == request.user.pk):
                    raise PermissionDenied
                post.delete()
                messages.success(request, "Deleted.")
                return HttpResponseRedirect(reverse("marketing_home"))
        except (MarketingError, facebook.FacebookError) as exc:
            messages.error(request, str(exc))
        return _back(post.pk)
    photos = marketing.photos_of(post.job)
    chosen = marketing.ids_of(post)
    blurs = marketing.blurs_of(post)
    for p in photos:
        p.pos = chosen.index(p.pk) + 1 if p.pk in chosen else ""
        p.on = p.pk in chosen
        p.blur = blurs.get(str(p.pk)) or ["", "", "", ""]
        p.tag_list = ", ".join(sorted(marketing.tag_set(p)))
    editable = builder and post.status in ("draft", "changes", "waiting", "approved")
    ctx = {**admin.site.each_context(request), "title": "Marketing post", "post": post, "photos": photos, "builder": builder, "approver": approver,
           "editable": editable, "ok": post.job.photos_ok, "networks": [(n, label, getattr(post, f"caption_{n}"), marketing.CAPTION_LIMITS[n]) for n, label in marketing.NETWORKS],
           "layouts": MarketingPost.Layout.choices, "shapes": MarketingPost.Shape.choices, "can_mark": marketing.can_mark_ok(request.user),
           "can_delete": request.user.has_perm("core.delete_marketingpost") or post.created_by_id == request.user.pk,
           "can_download": post.status == "approved" or approver, "can_web": approver and post.status == "approved", "fb": facebook.connected(), "can_fb": approver and post.status == "approved" and (not post.facebook_post_id or (bool(facebook.instagram_ready()) and not post.instagram_post_id)), "ig": facebook.instagram_ready(),
           "next_slot": _next_slot_text(), "now_local": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "stamp": int(post.updated_at.timestamp())}
    return render(request, "core/marketing_post.html", ctx)


@never_cache
def post_image(request, pk):
    _need(request, marketing.can_view)
    post = get_object_or_404(MarketingPost, pk=pk)
    download = request.GET.get("download") == "1"
    if download and not (post.status == "approved" or marketing.can_approve(request.user)):
        raise PermissionDenied
    try:
        data = marketing.render(post)
    except MarketingError as exc:
        return HttpResponse(str(exc), status=409, content_type="text/plain")
    resp = HttpResponse(data, content_type="image/jpeg")
    if download:
        resp["Content-Disposition"] = f'attachment; filename="post-{post.pk}.jpg"'
    return resp


@never_cache
def marketing_settings(request):
    _need(request, lambda u: u.has_perm("core.change_marketingsettings"))
    ms = MarketingSettings.current()
    if request.method == "POST":
        P = request.POST
        ms.voice, ms.area, ms.hashtags = P.get("voice", "")[:1500], P.get("area", "")[:200], P.get("hashtags", "")[:300]
        ms.call_to_action, ms.logo_on = P.get("call_to_action", "")[:200], P.get("logo_on") == "1"
        try:
            ms.post_hour = max(0, min(23, int(P.get("post_hour") or ms.post_hour)))
        except ValueError:
            pass
        ms.weekdays_only = P.get("weekdays_only") == "1"
        ms.save()
        messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("marketing_settings"))
    page = request.build_absolute_uri(reverse("portfolio_page"))
    embed = request.build_absolute_uri(reverse("portfolio_embed"))
    return render(request, "core/marketing_settings.html", {**admin.site.each_context(request), "title": "Marketing settings", "ms": ms,
                                                           "fb_conn": facebook.FacebookConnection.current(), "ig_scopes": facebook.SCOPES, "fb_ready": facebook.configured(), "fb_redirect": facebook.redirect_uri(request), "page_url": page, "embed_code": marketing.embed_code(embed), "n_site": len(marketing.portfolio())})


# ---- connecting the Facebook Page (rules in core/facebook.py) ------------------------
def _fb_guard(request):
    _need(request, lambda u: u.has_perm("core.change_marketingsettings"))


@never_cache
def facebook_connect(request):
    _fb_guard(request)
    try:
        return HttpResponseRedirect(facebook.login_url(request))
    except facebook.FacebookError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("marketing_settings"))


@never_cache
def facebook_callback(request):
    _fb_guard(request)
    back = HttpResponseRedirect(reverse("marketing_settings"))
    if request.GET.get("error") or not request.GET.get("code"):
        messages.error(request, "Facebook sign-in was cancelled or refused.")
        return back
    try:
        token = facebook.exchange(request, request.GET.get("code"), request.GET.get("state"))
        pages = facebook.pages_for(token)
    except facebook.FacebookError as exc:
        messages.error(request, str(exc))
        return back
    if not pages:
        messages.error(request, facebook.why_no_pages(token))
        return back
    if len(pages) == 1:
        conn = facebook.save_page(pages[0], request.user)
        messages.success(request, f"Connected to {conn.page_name}.")
        return back
    ctx = {**admin.site.each_context(request), "title": "Pick the Facebook Page", "pages": [{"id": p["id"], "name": p.get("name", "")} for p in pages], "blob": facebook.pack(token)}
    return render(request, "core/facebook_choose.html", ctx)


@require_POST
def facebook_choose(request):
    _fb_guard(request)
    try:
        pages = facebook.pages_for(facebook.unpack(request.POST.get("blob", "")))
        page = next((p for p in pages if p["id"] == request.POST.get("page")), None)
        if page is None:
            raise facebook.FacebookError("That Page is not on the list. Start again.")
        conn = facebook.save_page(page, request.user)
        messages.success(request, f"Connected to {conn.page_name}.")
    except facebook.FacebookError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("marketing_settings"))


@require_POST
def facebook_disconnect(request):
    _fb_guard(request)
    facebook.disconnect()
    messages.success(request, "Disconnected from Facebook.")
    return HttpResponseRedirect(reverse("marketing_settings"))


def _next_slot_text():
    try:
        return _slot_text(timezone.localtime(marketing_schedule.next_slot()))
    except MarketingError:
        return ""


def instagram_image(request, token):
    """The picture for one Instagram post, for Instagram's servers to fetch. The link is signed and works for an hour, and only for an approved post
    whose job still carries the homeowner's OK."""
    post = facebook.image_post_for(token)
    if post is None:
        raise Http404
    try:
        data = marketing.render(post)
    except MarketingError:
        raise Http404
    resp = HttpResponse(data, content_type="image/jpeg")
    resp["Cache-Control"] = "no-store"
    return resp
