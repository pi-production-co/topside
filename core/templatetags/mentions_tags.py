"""Template filter that shows a note's text with its @mentions highlighted."""
from django import template
from django.utils.safestring import mark_safe

from .. import mentions

register = template.Library()


@register.filter
def with_mentions(body):
    """A note's text with line breaks and real @mentions highlighted (escaped first, so safe)."""
    return mark_safe(mentions.render_html(body))
