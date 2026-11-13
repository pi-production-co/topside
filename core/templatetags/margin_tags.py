"""Template filters for the Quoted vs actual margin page."""
from django import template

register = template.Library()


@register.filter
def money(cents):
    """Dollars from cents, blank when there is no figure."""
    if cents is None or cents == "":
        return "-"
    c = int(cents)
    return f"-${abs(c) / 100:,.0f}" if c < 0 else f"${c / 100:,.0f}"


@register.filter
def pct(v):
    return "-" if v is None else f"{v:.1f}%"


@register.filter
def pts(v):
    return "-" if v is None else f"{v:+.1f}"


@register.filter
def get_item(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.filter
def money_cents(cents):
    """Exact dollars and cents from cents."""
    return money(cents) if cents is None else (f"-${abs(int(cents)) / 100:,.2f}" if int(cents) < 0 else f"${int(cents) / 100:,.2f}")
