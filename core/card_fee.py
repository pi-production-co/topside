"""The card fee on phone payments (r111).

When a customer pays an invoice by card over the phone, the company may add a percentage fee on top. The fee is kept on the payment
(`Payment.fee_cents`), never on the invoice, so the invoice total, its balance and the job's margin do not change. It is off until a
percent is set in Branding (0 = off). Whether and how a surcharge may be charged is a legal question (Arkansas rules); this only does the sums.
"""
from decimal import ROUND_HALF_UP, Decimal

MAX_PCT = Decimal("10")


def pct():
    """The percent set in Branding as a Decimal (0 when off)."""
    from .models import BrandSettings

    value = BrandSettings.objects.filter(pk=1).values_list("card_fee_pct", flat=True).first()
    return Decimal(value or 0)


def fee_for(amount_cents, percent):
    """Fee in cents on an amount, rounded to the nearest cent (half up)."""
    if not amount_cents or amount_cents < 0 or not percent or percent <= 0:
        return 0
    return int((Decimal(amount_cents) * Decimal(percent) / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pct_text(percent):
    return f"{Decimal(percent).normalize():f}%"
