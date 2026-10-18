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
