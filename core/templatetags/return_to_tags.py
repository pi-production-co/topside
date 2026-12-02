"""with_next: add ?next=<page> to an address, so the page it opens can send the person back there (r390, core/return_to.py)."""
from urllib.parse import urlencode

from django import template

register = template.Library()


@register.filter
def with_next(url, back):
    if not back:
        return url
    return f"{url}{'&' if '?' in url else '?'}{urlencode({'next': back})}"
