"""
Tap-to-call, text, email and open-in-Maps links, built in one place so every page does it the same way.
A phone with no usable digits gets no link, and nothing here ever raises.
"""
from urllib.parse import quote, urlencode

from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .directory import digits


def tel(phone):
    d = digits(phone)
    if len(d) < 7:
        return ""
    return "tel:" + ("+" if str(phone).strip().startswith("+") else "") + d


def sms(phone):
    t = tel(phone)
    return "sms:" + t[4:] if t else ""


def sms_with(phone, body):
    """A text link that opens the phone's messages app with the words already typed. '' if no usable number."""
    base = sms(phone)
    return base + "?&body=" + quote(body or "", safe="") if base else ""


def mail_with(email, subject, body):
    base = mail(email)
    return base + "?" + urlencode({"subject": subject or "", "body": body or ""}, quote_via=quote) if base else ""


def mail(email):
    email = (email or "").strip()
    return "mailto:" + quote(email, safe="@+") if "@" in email else ""


def maps(address):
    address = " ".join((address or "").split())
    return "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": address}, quote_via=quote) if address else ""


_CLS = mark_safe('class="text-primary-600 dark:text-primary-500" style="white-space:nowrap"')


def phone_html(phone, with_text=True):
    """The number as a tap-to-call link, plus a small Text link. Empty string when there is no number."""
    if not phone:
        return ""
    href = tel(phone)
    if not href:
        return phone
    out = format_html('<a href="{}" {}>{}</a>', href, _CLS, phone)
    if with_text:
        out += format_html(' <a href="{}" {} title="Send a text">Text</a>', sms(phone), _CLS)
    return out


def email_html(email):
    href = mail(email)
    return format_html('<a href="{}" {}>{}</a>', href, _CLS, email) if href else (email or "")


def maps_html(address, label=None):
    href = maps(address)
    return format_html('<a href="{}" {} target="_blank" rel="noopener">{}</a>', href, _CLS, label or address) if href else (label or address or "")
