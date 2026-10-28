"""The 'paper' look for the estimate, invoice and purchase-order edit pages (r236): the page you type into looks like the document the customer gets.

This module only gathers the letterhead facts; the layout lives in templates/core/_paper_*.html and static/core/paper.css.
"""
from django.utils import timezone

from . import branding


def letterhead(request=None):
    """Company name, address, contact, logo and accent colour, as the printed documents show them."""
    brand = branding.current(request)
    logo = brand.logo or brand.icon
    try:
        logo_url = logo.url if logo else ""
    except ValueError:
        logo_url = ""
    return {
        "company": "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip(),
        "color": brand.primary_color or branding.STOCK_COLOR,
        "phone": brand.company_phone, "email": brand.company_email, "address": brand.company_address,
        "license": brand.license_number, "logo_url": logo_url, "brand": brand,
    }


def long_date(day):
    day = day or timezone.localdate()
    return f"{day:%B} {day.day}, {day.year}"


def job_blocks(job):
    """Who it is for and where the work is, as plain text for the two blocks under the letterhead."""
    if job is None:
        return {"customer": "", "customer_phone": "", "customer_email": "", "site": ""}
    c, s = job.primary_contact, job.site
    return {
        "customer": c.name, "customer_phone": c.phone, "customer_email": c.email,
        "site": ", ".join(x for x in [s.address, s.city, s.state, s.zip_code] if x),
    }
