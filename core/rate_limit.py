"""
A limit on how often a public form may be used, counted in the database.

The site has no shared cache (Django's cache is switched off here), so a limit kept in the cache never counts anything. Each use is
saved as a PublicFormHit row; the limit counts the rows from the last hour: per connection, and for everyone together (a bot that
changes its address on every try, or that sends a made-up forwarding header, still runs into the overall cap). Rows older than
two days are removed as a side effect. Used by the contact form (core/text_consent.py).
"""
from datetime import timedelta

from django.utils import timezone

from .models import PublicFormHit

KEEP = timedelta(days=2)


class Limited(Exception):
    """Too many uses just now. `scope` is 'ip' or 'all'."""
    def __init__(self, scope):
        super().__init__(scope)
        self.scope = scope


def hit(form, ip, per_ip, overall, now=None):
    """Counts this use, or raises Limited (and does not count it) when the limit is already reached."""
    now = now or timezone.now()
    hour = now - timedelta(hours=1)
    recent = PublicFormHit.objects.filter(form=form, created_at__gte=hour)
    if ip and recent.filter(ip_address=ip).count() >= per_ip:
        raise Limited("ip")
    if recent.count() >= overall:
        raise Limited("all")
    PublicFormHit.objects.create(form=form, ip_address=ip or None)
    PublicFormHit.objects.filter(created_at__lt=now - KEEP).delete()
