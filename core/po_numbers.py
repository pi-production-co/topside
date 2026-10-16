"""Purchase order numbers: a counter on Setup > Job numbers that carries on from the numbers already on your paper POs."""
from django.db import transaction

from .models import BrandSettings, MaterialOrder


def highest():
    """The biggest all-digit PO number in use (0 when there is none)."""
    best = 0
    for number in MaterialOrder.objects.filter(po_number__regex=r"^[0-9]{1,15}$").values_list("po_number", flat=True):
        best = max(best, int(number))
    return best


def claim():
    """The next PO number as text. Uses the counter when one is set, else one more than the highest in use (or 1)."""
    with transaction.atomic():
        brand, _ = BrandSettings.objects.select_for_update().get_or_create(pk=1)
        n = brand.next_po_number or highest() + 1
        while MaterialOrder.objects.filter(po_number=str(n)).exists():     # a number already used is skipped
            n += 1
        brand.next_po_number = n + 1
        brand.save(update_fields=["next_po_number", "updated_at"])
        return str(n)


def set_next(value):
    """Start (or restart) the counter at `value`; blank or 0 goes back to one more than the highest. Returns the saved value or None."""
    brand, _ = BrandSettings.objects.get_or_create(pk=1)
    brand.next_po_number = int(value) if value else None
    brand.save(update_fields=["next_po_number", "updated_at"])
    return brand.next_po_number
