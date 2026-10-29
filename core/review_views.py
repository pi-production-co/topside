"""The Review requests page for the office, and the customer's thank-you page (see core/reviews.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import branding, estimates, moves, reviews, sms
from .estimate_views import _public
from .models import Job
from .roles import may_reviews
from .views import _fail, _json_body


def review_requests(request):
    if not may_reviews(request.user):
        raise PermissionDenied
    p = reviews.plan(request)
    context = {
        **admin.site.each_context(request),
        "title": "Review requests", "p": p,
        "act_url": reverse("review_act"),
        "texting": sms.configured(), "mailing": estimates.email_ready(),
        "branding_url": reverse("admin:core_brandsettings_changelist"),
        "can_branding": request.user.has_perm("core.change_brandsettings"),
        "reask_days": reviews.REASK_DAYS,
    }
    return render(request, "core/review_requests.html", context)


def review_act(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not may_reviews(request.user):
        return _fail("You don't have permission to send review requests.", 403)
    try:
        data = _json_body(request)
        job_id, action = data.get("job"), data.get("action")
        if isinstance(job_id, bool) or not isinstance(job_id, int):
            return _fail("The request was not understood. Refresh the page and try again.")
        job = Job.objects.select_related("primary_contact").filter(pk=job_id).first()
        if job is None:
            return _fail("That job no longer exists. Refresh the page.", 404)
        who = job.primary_contact.name
        if action == "send_text":
            reviews.text(job_id, request.user, send=True, request=request)
            summary = f"Text sent to {who}."
        elif action == "mark_text":
            reviews.text(job_id, request.user, send=False, request=request)
            summary = f"Marked as asked by text: {who}."
        elif action == "send_email":
            reviews.email(job_id, request.user, send=True, request=request)
            summary = f"Email sent to {who}."
        elif action == "mark_email":
            reviews.email(job_id, request.user, send=False, request=request)
            summary = f"Marked as asked by email: {who}."
        elif action == "skip":
            reviews.skip(job_id, request.user)
            summary = f"Won't ask {who}."
        elif action == "unskip":
            reviews.unskip(job_id)
            summary = f"{who} can be asked again."
        else:
            return _fail("The request was not understood. Refresh the page and try again.")
    except (moves.MoveError, reviews.ReviewError) as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "summary": summary})


# --------------------------------------------------------------------------
# The customer's page: /r/<token>/
# --------------------------------------------------------------------------
def _brand_context(request):
    brand = branding.current(request)
    logo = brand.logo or brand.icon
    try:
        logo_url = logo.url if logo else ""
    except ValueError:
        logo_url = ""
    return brand, {
        "company": "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip(),
        "color": brand.primary_color or branding.STOCK_COLOR, "phone": brand.company_phone, "logo_url": logo_url,
    }


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def review_public(request, token):
    brand, ctx = _brand_context(request)
    req = reviews.find(token)
    if req is None:
        return _public(request, render(request, "core/review_public.html", {**ctx, "gone": True}, status=404))
    if request.method == "POST":
        try:
            reviews.send_feedback(req, request.POST.get("message"), request.POST.get("name"))
            messages.success(request, "Thank you for telling us. Someone will look into it and get back to you.")
        except reviews.ReviewError as exc:
            messages.error(request, str(exc))
        return _public(request, HttpResponseRedirect(reverse("review_public", args=[token])))
    if request.method == "GET":
        reviews.record_view(req, request)
    context = {**ctx, "pics": [p.pk for p in reviews.photos(req.job)], "first": reviews._first(req.job), "has_review_link": bool(brand.review_url), "token": token,
               "flash": list(messages.get_messages(request)), "sent_feedback": bool(req.feedback_at)}
    return _public(request, render(request, "core/review_public.html", context))


@never_cache
def review_go(request, token):
    """The big button: remember that they pressed it, then go to the Google review page."""
    brand = branding.current(request)
    req = reviews.find(token)
    if req is None or not brand.review_url:
        raise Http404
    reviews.record_click(req, request)
    response = HttpResponseRedirect(brand.review_url)
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    return response


@never_cache
def review_photo(request, token, pk):
    """One of this customer's own job photos, for their thank-you page only."""
    import mimetypes

    from django.http import FileResponse
    from . import cloud
    req = reviews.find(token)
    photo = next((p for p in reviews.photos(req.job) if p.pk == pk), None) if req else None
    if photo is None:
        raise Http404
    f = photo.thumb if photo.thumb and "thumb" in request.GET else photo.file
    if cloud.active():
        store = cloud.storage()
        if store.exists(f.name):
            return _public(request, HttpResponseRedirect(store.signed_url(f.name, expire=900, content_type="image/jpeg")))
    try:
        fh = f.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404
    ctype = mimetypes.guess_type(f.name)[0] or "image/jpeg"
    if not ctype.startswith("image/") or ctype == "image/svg+xml":
        raise Http404
    return _public(request, FileResponse(fh, content_type=ctype))
