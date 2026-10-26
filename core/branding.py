"""
Company branding: name, brand color, logos.

Everything here is read at request time from one settings record
(BrandSettings), so changing the branding in the admin changes the whole app at
once: sidebar, buttons, links, boards, browser tab. Nothing is baked into files.

Stock branding (what you get before anyone changes anything) is the Topside ridgeline
mark (navy and orange) with violet app colors and the name "Topside". Uploading a logo, picking a color or
renaming the company replaces that part only; clearing it brings the stock
version back.

Unfold (the admin theme) calls the hooks near the bottom of this file with the
request; they are wired up in config/settings.py by dotted path.

Keep this module free of model imports at import time (models.py imports the
validators from here).
"""
import colorsys
import re

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.html import format_html, format_html_join

STOCK_NAME = "Topside"
LEGACY_NAMES = {"Roofing CRM"}     # the name before the app was called Topside


def is_stock_name(name):
    """True when no company name has been entered yet (so the stock app name must not appear on customer paperwork)."""
    n = (name or "").strip()
    return not n or n == STOCK_NAME or n in LEGACY_NAMES
STOCK_COLOR = "#7c3aed"
STOCK_SYMBOL = "roofing"           # Material Symbols icon shown in the sidebar until a logo is uploaded
MIN_CONTRAST = 4.5                 # white text on the brand color must stay readable (WCAG AA)
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
WEIGHTS = ["50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"]

# Ready-made choices. Every one passes the contrast rule (a test checks).
PRESETS = [
    ("Violet", "#7c3aed"),
    ("Blue", "#2563eb"),
    ("Navy", "#1e40af"),
    ("Teal", "#0f766e"),
    ("Green", "#15803d"),
    ("Burnt orange", "#c2410c"),
    ("Red", "#b91c1c"),
    ("Slate", "#475569"),
]

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


# --------------------------------------------------------------------------
# Color math
# --------------------------------------------------------------------------
def hex_to_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def rgb_to_hex(r, g, b):
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, round(c))) for c in (r, g, b)))


def _luminance(hex_value):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in hex_to_rgb(hex_value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_with_white(hex_value):
    """WCAG contrast ratio of white text on this color (1 to 21)."""
    return 1.05 / (_luminance(hex_value) + 0.05)


def palette(base_hex):
    """
    Eleven shades (50 lightest to 950 darkest) built around the chosen color,
    which becomes shade 600 exactly (buttons, links, active items). Lighter
    shades fade toward near-white, darker ones toward near-black, keeping the hue.
    """
    r, g, b = (c / 255 for c in hex_to_rgb(base_hex))
    h, light, sat = colorsys.rgb_to_hls(r, g, b)
    steps = {  # weight: (fraction of the way from the base toward the end, saturation factor)
        "50": (1.0, 0.55), "100": (0.88, 0.65), "200": (0.72, 0.75), "300": (0.54, 0.85),
        "400": (0.34, 0.93), "500": (0.15, 1.0),
        "700": (0.2, 1.0), "800": (0.42, 1.0), "900": (0.64, 1.0), "950": (0.84, 1.0),
    }
    out = {}
    for weight in WEIGHTS:
        if weight == "600":
            out[weight] = base_hex.lower()
            continue
        t, sat_factor = steps[weight]
        end = 0.965 if int(weight) < 600 else 0.1
        shade_light = light + (end - light) * t
        shade = colorsys.hls_to_rgb(h, shade_light, min(sat * sat_factor, 1.0))
        out[weight] = rgb_to_hex(*(c * 255 for c in shade))
    return out


# --------------------------------------------------------------------------
# Validators (used by the model fields)
# --------------------------------------------------------------------------
def validate_brand_color(value):
    if not isinstance(value, str) or not _HEX.match(value):
        raise ValidationError("Use a color like #7c3aed (a # followed by six letters or digits).")
    ratio = contrast_with_white(value)
    if ratio < MIN_CONTRAST:
        raise ValidationError(
            f"That color is too light for white button text (contrast {ratio:.1f}:1; it needs {MIN_CONTRAST}:1). Pick a darker shade."
        )


def _check_upload(f, allowed, label):
    name = (getattr(f, "name", "") or "").lower()
    if not any(name.endswith(ext) for ext in allowed):
        raise ValidationError(f"{label} must be one of: {', '.join(allowed)}.")
    if getattr(f, "size", 0) > MAX_UPLOAD_BYTES:
        raise ValidationError(f"That file is too large ({f.size // 1024:,} KB). The limit is {MAX_UPLOAD_BYTES // 1024:,} KB.")
    if name.endswith(".svg"):
        head = f.read(MAX_UPLOAD_BYTES + 1).lower()
        f.seek(0)
        if b"<script" in head or b"javascript:" in head or re.search(rb"\son[a-z]+\s*=", head):
            raise ValidationError("That SVG contains scripting, which isn't allowed. Export a plain SVG or use a PNG.")


def validate_logo(f):
    _check_upload(f, (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"), "A logo")


LOGIN_IMAGE_MAX_BYTES = 3 * 1024 * 1024


def validate_login_image(f):
    name = (getattr(f, "name", "") or "").lower()
    if not name.endswith((".jpg", ".jpeg", ".png", ".webp")):
        raise ValidationError("The sign-in photo must be a JPG, PNG or WebP.")
    if getattr(f, "size", 0) > LOGIN_IMAGE_MAX_BYTES:
        raise ValidationError(f"That photo is too large ({f.size // 1024:,} KB). The limit is {LOGIN_IMAGE_MAX_BYTES // 1024:,} KB.")


def validate_favicon(f):
    _check_upload(f, (".png", ".ico", ".svg"), "A favicon")


# --------------------------------------------------------------------------
# Admin widget: color picker + presets + live contrast check
# --------------------------------------------------------------------------
class ColorChoiceWidget(forms.TextInput):
    def render(self, name, value, attrs=None, renderer=None):
        value = value or STOCK_COLOR
        wid = (attrs or {}).get("id") or f"id_{name}"
        presets = format_html_join(
            "", '<button type="button" class="bc-preset" data-color="{}" title="{}" aria-label="{}" style="background:{}"></button>',
            ((hex_, label, label, hex_) for label, hex_ in PRESETS),
        )
        return format_html(
            '<div class="bc" id="{wid}-box">'
            '<div class="bc-row"><input type="color" value="{value}" class="bc-pick" aria-label="Pick a color">'
            '<input type="text" name="{name}" id="{wid}" value="{value}" maxlength="7" spellcheck="false" autocomplete="off" class="bc-hex">'
            '<span class="bc-note" aria-live="polite"></span></div>'
            '<div class="bc-presets">{presets}</div></div>'
            '<style>'
            '.bc-row{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}}'
            '.bc-pick{{width:46px;height:38px;padding:2px;border:1px solid #d1d5db;border-radius:8px;background:transparent;cursor:pointer}}'
            '.bc-hex{{width:8rem;padding:8px 10px;border:1px solid #d1d5db;border-radius:8px;font-family:ui-monospace,monospace;background:transparent;color:inherit}}'
            '.bc-presets{{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}}'
            '.bc-preset{{width:30px;height:30px;border-radius:999px;border:2px solid transparent;outline:1px solid #9ca3af;cursor:pointer}}'
            '.bc-preset.on{{border-color:#fff;outline:2px solid #111827}}'
            '.bc-note{{font-size:.82rem}} .bc-note.bad{{color:#dc2626}} .bc-note.ok{{color:#047857}}'
            '</style>'
            '<script>(function(){{'
            'var box=document.getElementById("{wid}-box"),pick=box.querySelector(".bc-pick"),hex=box.querySelector(".bc-hex"),note=box.querySelector(".bc-note");'
            'function lum(h){{var c=[1,3,5].map(function(i){{var v=parseInt(h.substr(i,2),16)/255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)}});return 0.2126*c[0]+0.7152*c[1]+0.0722*c[2]}}'
            'function check(){{var v=hex.value.trim();var ok=/^#[0-9a-fA-F]{{6}}$/.test(v);'
            'if(!ok){{note.textContent="Use a color like #7c3aed";note.className="bc-note bad";return}}'
            'pick.value=v.toLowerCase();var r=1.05/(lum(v)+0.05);'
            'note.textContent=r>={min}?"Good contrast with white text ("+r.toFixed(1)+":1)":"Too light for white text ("+r.toFixed(1)+":1). Pick a darker shade.";'
            'note.className="bc-note "+(r>={min}?"ok":"bad");'
            'box.querySelectorAll(".bc-preset").forEach(function(b){{b.classList.toggle("on",b.dataset.color.toLowerCase()===v.toLowerCase())}})}}'
            'pick.addEventListener("input",function(){{hex.value=pick.value;check()}});'
            'hex.addEventListener("input",check);'
            'box.querySelectorAll(".bc-preset").forEach(function(b){{b.addEventListener("click",function(){{hex.value=b.dataset.color;check()}})}});'
            'check();}})();</script>',
            wid=wid, name=name, value=value, presets=presets, min=MIN_CONTRAST,
        )


# --------------------------------------------------------------------------
# Reading the current branding
# --------------------------------------------------------------------------
def current(request=None):
    """The saved BrandSettings, or an unsaved one holding the stock defaults. Cached on the request."""
    if request is not None and hasattr(request, "_brand"):
        return request._brand
    from django.db import DatabaseError

    from .models import BrandSettings
    try:
        brand = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
    except DatabaseError:        # before the first migrate
        brand = BrandSettings()
    if request is not None:
        request._brand = brand
    return brand


def _url(field):
    try:
        return field.url if field else ""
    except ValueError:
        return ""


def _images(light, dark):
    """What Unfold wants for a logo: one URL, or both light and dark."""
    if light and dark:
        return {"light": light, "dark": dark}
    return light or dark or None


# ---- hooks Unfold calls (dotted paths in config/settings.py) ----------------
def environment_badge(request=None):
    """The badge beside the user menu: only on the demo copy, so nobody mistakes it for the real app."""
    from django.conf import settings
    return ["DEMO - fictional data", "warning"] if getattr(settings, "DEMO_MODE", False) else None


def site_title(request=None):
    return current(request).company_name or STOCK_NAME


site_header = site_title


def site_icon(request=None):
    b = current(request)
    return _images(_url(b.icon), _url(b.icon_dark))


def site_logo(request=None):
    b = current(request)
    return _images(_url(b.logo), _url(b.logo_dark))


def site_favicons(request=None):
    b = current(request)
    url = _url(b.favicon)
    if url:
        kind = {"svg": "image/svg+xml", "ico": "image/x-icon", "png": "image/png"}.get(url.rsplit(".", 1)[-1].lower())
        return [{"rel": "icon", "href": url, "type": kind}]
    color = (b.primary_color or STOCK_COLOR).lstrip("#")
    return [{"rel": "icon", "href": f"{reverse('brand_favicon')}?c={color}", "type": "image/svg+xml"}] + home_screen_links(b)


def _version(b):
    return str(int(b.updated_at.timestamp())) if getattr(b, "updated_at", None) else ""


def home_screen_links(b):
    """Tags that let a phone add the app to its home screen with the right name and icon."""
    v = f"?v={_version(b)}" if _version(b) else ""
    return [
        {"rel": "manifest", "href": f"/manifest.webmanifest{v}"},
        {"rel": "apple-touch-icon", "href": f"/brand/app-icon-180.png{v}", "sizes": "180x180"},
    ]


def login_image(request=None):
    """The photo beside the sign-in form (Unfold shows it on wide screens), or nothing."""
    return _url(current(request).login_image) or None


def primary_palette(request=None):
    return palette(current(request).primary_color or STOCK_COLOR)


def can_edit(request):
    return request.user.has_perm("core.change_brandsettings")


# ---- the stock favicon, drawn in the brand color -----------------------------
def favicon_svg(color):
    """The Topside ridgeline mark on a rounded square. Stock color: navy with an orange second chevron.
    Any other brand color: that color with two white chevrons (the second a little softer)."""
    stock = (color or "").lower() == STOCK_COLOR.lower()
    bg = "#12263F" if stock else color
    second = '<path d="M10 52 32 32l22 20" stroke="#FF8A4C"/>' if stock else '<path d="M10 52 32 32l22 20" stroke="#fff" opacity=".7"/>'
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect width="64" height="64" rx="14" fill="{bg}"/>'
        '<g fill="none" stroke-width="7" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M10 34 32 14l22 20" stroke="#fff"/>'
        f'{second}</g></svg>'
    )
