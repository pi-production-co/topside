"""Round-robin lead routing (r246): each new web inquiry goes to the next person in a chosen list, round and round.

Only web inquiries are routed (imports and hand-added leads stay as they are). A person who is no longer active is skipped.
"""
from django.db import transaction

from .models import LeadAlertSettings


def next_rep():
    """The employee who should get the next new lead, or None when routing is off or nobody is in the list."""
    with transaction.atomic():
        s = LeadAlertSettings.objects.select_for_update().order_by("id").first()
        if not s or not s.route_enabled:
            return None
        pool = list(s.route_to.filter(active=True).order_by("id"))
        if not pool:
            return None
        last = s.last_routed_id or 0
        pick = next((e for e in pool if e.pk > last), pool[0])
        s.last_routed = pick
        s.save(update_fields=["last_routed"])
        return pick
