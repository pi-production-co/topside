"""
Show and accept dollars in admin forms while the database keeps integer cents.

Any model field whose name ends in ``_cents`` is automatically swapped to a
dollars input by ``DollarsMixin``. No migration is needed because only the form
changes, never the stored column.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError
from unfold.widgets import UnfoldAdminDecimalFieldWidget

# Nicer labels than Django's auto-generated ones (labels only, no DB impact).
LABEL_OVERRIDES = {
    "hcp_id": "Housecall Pro ID",
}


class DollarsFormField(forms.Field):
    """Takes '1,250.50' or '$1250.5' and returns integer cents (125050)."""

    widget = UnfoldAdminDecimalFieldWidget

    def __init__(self, *args, **kwargs):
        kwargs.pop("max_value", None)
        kwargs.pop("min_value", None)
        super().__init__(*args, **kwargs)
        self.widget.attrs.setdefault("step", "0.01")
        self.widget.attrs.setdefault("placeholder", "0.00")

    def prepare_value(self, value):
        if value in (None, ""):
            return value
        if isinstance(value, str):
            return value  # already user text (re-displayed after a form error)
        return f"{(Decimal(int(value)) / 100):.2f}"

    def to_python(self, value):
        if value in (None, ""):
            return 0  # blank means $0; the column is NOT NULL
        text = str(value).strip().replace("$", "").replace(",", "")
        negative = text.startswith("(") and text.endswith(")")  # accounting style (12.50)
        text = text.strip("()")
        try:
            amount = Decimal(text)
        except InvalidOperation:
            raise ValidationError("Enter a dollar amount like 1250.50.", code="invalid")
        if negative:
            amount = -amount
        return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class DollarsMixin:
    """Mix into ModelAdmin and inline classes."""

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name.endswith("_cents"):
            label = db_field.verbose_name
            label = label[0].upper() + label[1:] if label else label
            label = label.replace(" cents", "")
            return DollarsFormField(
                label=f"{label} ($)",
                required=False,
                initial=db_field.get_default() if db_field.has_default() else None,
                help_text=db_field.help_text,
            )
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is not None and db_field.name in LABEL_OVERRIDES:
            field.label = LABEL_OVERRIDES[db_field.name]
        return field
