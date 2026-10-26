"""
The icon and name a phone uses when someone taps "Add to Home Screen".

The icon is made from the company's icon (Setup -> Branding) when there is one, otherwise the Topside ridgeline mark drawn in the
brand color. Phones want plain PNG squares, so the picture is resized here and cached by the browser, not stored.
Pure data layer (no views) so it can be unit-tested.
"""
import io

from PIL import Image, ImageColor, ImageDraw

from . import branding

SIZES = (180, 192, 512)
APP_NAME_MAX = 30
SHORT_NAME_MAX = 12


def app_name(brand):
    """What shows under the icon: the name set in Branding, else the company name."""
    return (brand.app_name or "").strip() or (brand.company_name or branding.STOCK_NAME).strip() or branding.STOCK_NAME


def short_name(brand):
    name = app_name(brand)
    return name if len(name) <= SHORT_NAME_MAX else name[:SHORT_NAME_MAX].rstrip()


def _stock(color, size):
    """The Topside ridgeline mark (two chevrons) on a square, drawn big and shrunk for smooth edges.
    Stock color: navy with an orange second chevron. Any other brand color: that color with white chevrons."""
    stock = (color or "").lower() == branding.STOCK_COLOR.lower()
    bg = "#12263F" if stock else color
    big = size * 3
    img = Image.new("RGB", (big, big), bg)
    d = ImageDraw.Draw(img)
    k = big / 64 * 0.72                                   # keep the mark inside the safe area (Android may crop to a circle)
    off = big * 0.14

    def pt(x, y):
        return (off + x * k, off + y * k)

    if stock:
        second = (255, 138, 76)
    else:                                                 # white at 70% over the brand color
        r, g, b = ImageColor.getrgb(bg)
        second = tuple(round(v * 0.3 + 255 * 0.7) for v in (r, g, b))
    w = max(2, int(7 * k))
    for path, fill in (([(10, 34), (32, 14), (54, 34)], "white"), ([(10, 52), (32, 32), (54, 52)], second)):
        pts = [pt(*p) for p in path]
        d.line(pts, fill=fill, width=w, joint="curve")
        for x, y in pts:
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=fill)
    return img.resize((size, size), Image.LANCZOS)


def _from_upload(field, size):
    """The company's own icon, centered on white with a little padding. None if it can't be read (SVG, missing, broken)."""
    name = (getattr(field, "name", "") or "").lower()
    if not field or name.endswith(".svg"):
        return None
    try:
        with field.open("rb") as fh:
            src = Image.open(io.BytesIO(fh.read()))
            src.load()
    except Exception:                                    # noqa: BLE001  any unreadable file falls back to the stock icon
        return None
    src = src.convert("RGBA")
    inner = int(size * 0.76)
    src.thumbnail((inner, inner), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), "white")
    canvas.alpha_composite(src, ((size - src.width) // 2, (size - src.height) // 2))
    return canvas.convert("RGB")


def png(brand, size):
    """PNG bytes for one of SIZES."""
    if size not in SIZES:
        raise ValueError("size")
    img = _from_upload(brand.icon, size) or _stock(brand.primary_color or branding.STOCK_COLOR, size)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def manifest(brand, version=""):
    """The web app manifest (what Android/Chrome and newer iPhones read)."""
    suffix = f"?v={version}" if version else ""
    return {
        "name": app_name(brand), "short_name": short_name(brand), "start_url": "/app/", "scope": "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": brand.primary_color or branding.STOCK_COLOR,
        "icons": [
            {"src": f"/brand/app-icon-192.png{suffix}", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": f"/brand/app-icon-512.png{suffix}", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        ],
    }
