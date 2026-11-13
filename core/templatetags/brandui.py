"""Template helper for the sign-in pages: the company logo (or icon), welcome line and note."""
from django import template

from .. import branding

register = template.Library()


@register.simple_tag(takes_context=True)
def login_brand(context):
    """What the sign-in pages show above the form: the company's logo (or icon), welcome line and note."""
    brand = branding.current(context.get("request"))
    return {
        "company": brand.company_name,
        "stock": branding.is_stock_name(brand.company_name),
        "logo_light": branding._url(brand.logo) or "",
        "logo_dark": (branding._url(brand.logo_dark) or "") if brand.logo else "",
        "icon": (branding._url(brand.icon) or "") if not brand.logo else "",
        "headline": (brand.login_headline or "").strip(),
        "note": (brand.login_note or "").strip(),
    }
