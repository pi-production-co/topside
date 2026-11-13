"""Template filters that format cents as dollars."""
from django import template

register = template.Library()


@register.filter
def dollars(cents):
    """Whole dollars from cents: 123456 -> $1,235 ; negatives as -$12."""
    try:
        cents = int(cents or 0)
    except (TypeError, ValueError):
        return ""
    whole = round(abs(cents) / 100)
    return f"{'-' if cents < 0 else ''}${whole:,}"


@register.filter
def cents_fmt(cents):
    """Exact dollars and cents: 123456 -> $1,234.56 ; negatives as -$12.34."""
    try:
        cents = int(cents or 0)
    except (TypeError, ValueError):
        return ""
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


@register.filter
def cents_plain(cents):
    """For a number box: 123456 -> 1234.56 ; 0 -> empty."""
    try:
        cents = int(cents or 0)
    except (TypeError, ValueError):
        return ""
    return f"{cents / 100:.2f}" if cents else ""
