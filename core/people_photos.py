"""People's pictures (r334): one small square picture per employee, shown in the top corner for that person's own login and in the Employees list.

A picture is cut to a centred square and shrunk to 256 pixels, so what is stored is a few KB whatever the camera sent. Like every uploaded file it is
opened only by people who are signed in (views.media_file), never from a public address.
"""
import io

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile

EDGE = 256
MAX_BYTES = 15 * 1024 * 1024
TYPES = (".jpg", ".jpeg", ".png", ".webp")


def validate_photo(f):
    name = (getattr(f, "name", "") or "").lower()
    if not name.endswith(TYPES):
        raise ValidationError("Use a JPG, PNG or WebP picture.")
    if getattr(f, "size", 0) > MAX_BYTES:
        raise ValidationError(f"That picture is too large ({f.size // (1024 * 1024)} MB). The limit is {MAX_BYTES // (1024 * 1024)} MB.")


def square(upload):
    """Uploaded picture -> ContentFile of a 256 px square JPEG. Raises ValidationError when it is not a readable picture."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        img = Image.open(upload)
        if img.format not in ("JPEG", "PNG", "WEBP", "MPO"):
            raise ValidationError("Use a JPG, PNG or WebP picture.")
        if img.width * img.height > 100_000_000:
            raise ValidationError("That picture has too many pixels.")
        if img.format in ("JPEG", "MPO"):
            img.draft("RGB", (EDGE * 2, EDGE * 2))                 # let the decoder skip detail we would throw away
        img.load()
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError("That file is not a readable picture.")
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    img = ImageOps.fit(img, (EDGE, EDGE), Image.LANCZOS)         # centred square
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    return ContentFile(out.getvalue())


def avatar_url(user):
    """The address of this login's picture, or "" (then the top corner shows their initial, as before). Read from the employee linked to the login."""
    if not getattr(user, "pk", None):
        return ""
    cached = getattr(user, "_avatar_url", None)
    if cached is not None:
        return cached
    url = ""
    try:
        emp = user.employee
        if emp.photo:
            url = emp.photo.url
    except Exception:                                              # no employee linked, or storage not reachable: never break a page for a picture
        url = ""
    user._avatar_url = url
    return url
