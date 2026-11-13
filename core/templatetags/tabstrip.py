"""The tab strip tags (rules in core/tabs.py): tab_strip for one family and tab_strip_auto for whichever the page belongs to."""
from django import template
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from .. import tabs

register = template.Library()


def _draw(request, family):
    """The strip for one family, or "" when the slim menu is off, nothing would show, or this page already drew it."""
    done = request.__dict__.setdefault("_tab_strips_drawn", set())
    if family in done:
        return ""
    items = tabs.tabs_for(family, request)
    if not items:
        return ""
    done.add(family)
    return render_to_string("core/_tab_strip.html", {"tabs": items, "family": family})


@register.simple_tag(takes_context=True)
def tab_strip(context, family):
    """The row of tabs for a family of pages (core/tabs.py). Renders nothing while the slim menu is off."""
    request = context.get("request")
    return _draw(request, family) if request is not None else ""


@register.simple_tag(takes_context=True)
def tab_strip_auto(context):
    """Whichever strip(s) belong to the page being shown, worked out from its address. Safe to put in shared page headers."""
    request = context.get("request")
    if request is None or not tabs.enabled():
        return ""
    return mark_safe("".join(_draw(request, family) for family in tabs.families_for_current(request)))     # each strip is already safe HTML
