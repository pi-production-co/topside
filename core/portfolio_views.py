"""The public portfolio: approved marketing posts switched on for the website (no sign-in). Safe by construction: only posts that are approved,
switched on and still carry the homeowner's OK appear, and only the city is shown (core/marketing.py)."""
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_GET

from . import branding, marketing
from .models import MarketingPost


def _ctx(request):
    brand = branding.current(request)
    return {"items": marketing.portfolio(), "company": "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip(),
            "color": brand.primary_color or branding.STOCK_COLOR, "phone": brand.company_phone}


@require_GET
def portfolio_page(request):
    return render(request, "core/portfolio.html", {**_ctx(request), "embed": False})


@xframe_options_exempt
@require_GET
def portfolio_embed(request):
    return render(request, "core/portfolio.html", {**_ctx(request), "embed": True})


@require_GET
def portfolio_image(request, token):
    post = MarketingPost.objects.filter(web_token=token, on_website=True, status=MarketingPost.Status.APPROVED, job__photos_ok=True).select_related("job").first()
    if post is None:
        raise Http404
    try:
        data = marketing.render(post)
    except marketing.MarketingError:
        raise Http404
    resp = HttpResponse(data, content_type="image/jpeg")
    resp["Cache-Control"] = "public, max-age=300"
    return resp
