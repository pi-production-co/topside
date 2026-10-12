"""
Sign-in protection: too many wrong passwords lock the sign-in for a while.

* 5 wrong attempts for the same username within 15 minutes lock that username for 15 minutes (even the right password is refused),
* 30 wrong attempts from one address in 15 minutes lock that address,
* a successful sign-in clears that username's count; records older than 30 days are deleted.
The count lives in the database (FailedSignIn) so it is shared by every web worker and survives restarts.
Wrong usernames are counted too, so the lock cannot be used to find out which usernames exist.
"""
from datetime import timedelta

from django.utils import timezone

from .models import FailedSignIn

MAX_PER_USER = 5
MAX_PER_IP = 30
WINDOW = timedelta(minutes=15)
KEEP = timedelta(days=30)


def client_ip(request):
    if request is None:
        return ""
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", "")
    return ip[:45]


def _minutes_left(qs, limit, now):
    recent = list(qs.filter(at__gte=now - WINDOW).order_by("-at").values_list("at", flat=True)[:limit])
    if len(recent) < limit:
        return 0
    unlock = recent[-1] + WINDOW                    # the attempt that is about to age out of the window frees one slot
    # locked until the oldest of the counted attempts leaves the window
    return max(1, int((unlock - now).total_seconds() // 60) + 1)


def locked_minutes(username, ip, now=None):
    """0 if the sign-in is open, else roughly how many minutes until it is."""
    now = now or timezone.now()
    username = (username or "").strip().lower()
    left = 0
    if username:
        left = _minutes_left(FailedSignIn.objects.filter(username=username), MAX_PER_USER, now)
    if ip:
        left = max(left, _minutes_left(FailedSignIn.objects.filter(ip=ip), MAX_PER_IP, now))
    return left


def record_failure(username, ip):
    username = (username or "").strip().lower()[:150]
    FailedSignIn.objects.create(username=username, ip=ip or "")
    if FailedSignIn.objects.count() % 50 == 0:      # tidy now and then, no scheduler needed
        FailedSignIn.objects.filter(at__lt=timezone.now() - KEEP).delete()


def clear(username):
    FailedSignIn.objects.filter(username=(username or "").strip().lower()).delete()


def message(minutes):
    return f"Too many wrong passwords. Sign-in is paused for about {minutes} minute{'s' if minutes != 1 else ''}. Try again then, or ask an owner for help."
