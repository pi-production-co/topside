"""Template filters that turn phone numbers and addresses into clickable links."""
from django import template

from .. import links

register = template.Library()


@register.filter
def tel_href(phone):
    return links.tel(phone)


@register.filter
def sms_href(phone):
    return links.sms(phone)


@register.filter
def mail_href(email):
    return links.mail(email)


@register.filter
def maps_href(address):
    return links.maps(address)
