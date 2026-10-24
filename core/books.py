"""
The books' month lock and the rules around it (Accounting, Phase A).

"Locked through" is one date on BrandSettings. Accounting entries (bills, bill payments, quick expenses; later journal entries) dated on or
before it cannot be added, changed or voided, so a month your accountant has closed stays closed. Rules:
* The date must be a month end (so whole months are locked) and in a past month.
* Locking forward only needs permission to change expense accounts (owner, office-with-change, bookkeeper).
* Moving the lock earlier, or removing it, reopens closed months. That needs the delete permission on expense accounts, which is owner-only.
* Every change is written to the activity log.
"""
from calendar import monthrange
from datetime import date

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from . import branding, two_step
from .models import BrandSettings, ChangeLog


def locked_through():
    return branding.current().books_locked_through


def is_locked(day):
    through = locked_through()
    return bool(through and day and day <= through)


def check_open(day, what="This entry"):
    """Raise ValidationError if `day` falls in a locked month. Call before saving anything dated."""
    through = locked_through()
    if through and day and day <= through:
        raise ValidationError(f"{what} is dated {day:%b %d, %Y}, but the books are locked through {through:%b %d, %Y}. "
                              "Pick a later date, or ask the owner to reopen the month.")


def month_end(day):
    return date(day.year, day.month, monthrange(day.year, day.month)[1])


def may_change_lock(user, new):
    """(allowed, reason). `new` is the date the lock would move to (None removes it)."""
    if not user.has_perm("core.change_expenseaccount"):
        return False, "You do not have permission to change the books lock."
    old = locked_through()
    reopening = old is not None and (new is None or new < old)
    if reopening and not user.has_perm("core.delete_expenseaccount"):
        return False, "Only the owner can reopen a closed month."
    return True, ""


def set_lock(through, user):
    """Move the lock to `through` (a date, or None to remove it). Returns the saved date. Raises ValidationError / PermissionDenied."""
    ok, why = may_change_lock(user, through)
    if not ok:
        raise PermissionDenied(why)
    if through is not None:
        today = timezone.localdate()
        if through != month_end(through):
            raise ValidationError("Lock through the last day of a month, for example Sep 30.")
        if through >= date(today.year, today.month, 1):
            raise ValidationError("You can only lock months that have already finished.")
    brand, _ = BrandSettings.objects.get_or_create(pk=1)
    old = brand.books_locked_through
    if old == through:
        return through
    brand.books_locked_through = through
    brand.save(update_fields=["books_locked_through", "updated_at"])
    fmt = lambda d: d.isoformat() if d else "none"
    ChangeLog.objects.create(user=user, who=(user.get_full_name() or user.get_username())[:150], action=ChangeLog.Action.CHANGED,
                             model="books", label="Books lock", object_id=1, object_repr="Locked through " + fmt(through),
                             changes=[{"field": "Locked through", "old": fmt(old), "new": fmt(through)}])
    return through


def needs_two_step(user):
    """Accounting pages ask owner and bookkeeper logins to use two-step sign-in. Skipped in demo mode and for logins that already have it."""
    if settings.DEMO_MODE:
        return False
    if two_step.is_on(user):
        return False
    from . import roles
    return user.has_perm("core.change_expenseaccount") or user.groups.filter(name=roles.group_name("accountant")).exists()


def past_month_ends(n=18):
    """The last n finished month ends, newest first, for the lock drop-down."""
    today = timezone.localdate()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(date(y, m, monthrange(y, m)[1]))
    return out
