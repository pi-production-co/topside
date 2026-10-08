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
