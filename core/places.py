"""
Address suggestions while typing, from Google Places.

The address box on a property (standalone, or inside a customer's page) gets a
dropdown of real street addresses. Picking one fills in street, city, state, zip
and the map position in one go. The browser talks to Google directly with the
site's API key (Places API (New) must be enabled for that key).

With no GOOGLE_MAPS_API_KEY the box is an ordinary text box and nothing changes.
Everything here is only a convenience: the address can always be typed by hand.
"""
from django import forms
from django.conf import settings
from unfold.widgets import UnfoldAdminTextInputWidget

from . import models as m


def parse_bias(value):
    """'34.74,-92.29' -> (34.74, -92.29), or None when blank or not two valid coordinates."""
    try:
        lat, lng = (float(p) for p in str(value or "").split(","))
    except ValueError:
        return None
    return (lat, lng) if -90 <= lat <= 90 and -180 <= lng <= 180 else None


class PlacesAddressWidget(UnfoldAdminTextInputWidget):
    class Media:
        js = ("core/address_places.js",)
        css = {"all": ("core/address_places.css",)}

    def get_context(self, name, value, attrs):
        attrs = dict(attrs or {})
        key = getattr(settings, "GOOGLE_MAPS_API_KEY", "")
        if key:
            attrs["data-places-key"] = key
            attrs["autocomplete"] = "off"        # keep the browser's own address history from covering ours
            bias = parse_bias(getattr(settings, "GOOGLE_PLACES_BIAS", ""))
            if bias:
                attrs["data-places-bias"] = f"{bias[0]},{bias[1]}"
        return super().get_context(name, value, attrs)


class PropertyForm(forms.ModelForm):
    class Meta:
        model = m.Property
        fields = "__all__"
        widgets = {"address": PlacesAddressWidget}
