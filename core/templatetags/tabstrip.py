from django import template
from django.template.loader import render_to_string

from .. import tabs

register = template.Library()


@register.simple_tag(takes_context=True)
def tab_strip(context, family):
    """The row of tabs for a family of pages (core/tabs.py). Renders nothing while the slim menu is off."""
    request = context.get("request")
    items = tabs.tabs_for(family, request) if request is not None else []
    if not items:
        return ""
    return render_to_string("core/_tab_strip.html", {"tabs": items, "family": family})
