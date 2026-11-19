"""
Optional two-step sign-in with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password, Authy...).

Standard time-based codes (RFC 6238: HMAC-SHA1, 30-second steps, 6 digits). A code is accepted for the current step and one step either
side (clock drift), and only once. Eight one-time recovery codes are made when it is switched on; they are stored hashed and shown once.
An owner can switch someone's two-step off from Users (they lose their phone); the person can switch it on again afterwards.

Required for some roles (r348): owners, executives, bookkeepers and accountants. An owner sets "Require two-step sign-in from" (Setup > Branding). Before that date those people
get a reminder; from it, they are taken to the Two-step sign-in page until it is on (core/middleware.py RequireTwoStep). Switch the whole requirement off in an emergency with
CRM_REQUIRE_TWO_STEP=0 on the host; reset one person who lost their phone from Users, or with `manage.py reset_two_step <username>`.
"""
import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

from .models import TwoStep

STEP = 30
DIGITS = 6
DRIFT = 1
RECOVERY_COUNT = 8


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return f"{value:0{DIGITS}d}"


def code_at(secret, now=None):
    return _hotp(secret, int((now if now is not None else time.time()) // STEP))


def matching_step(secret, code, last_step=0, now=None):
    """The 30-second step this code belongs to (newer than last_step), or None."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    now_step = int((now if now is not None else time.time()) // STEP)
    for step in range(now_step - DRIFT, now_step + DRIFT + 1):
        if step > last_step and hmac.compare_digest(_hotp(secret, step), code):
            return step
    return None


def uri(username, secret, issuer):
    return f"otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret}&issuer={quote(issuer)}&digits={DIGITS}&period={STEP}"


def qr_svg(text):
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode()
    return svg[svg.index("<svg"):]


def _hash(code):
    return hashlib.sha256(code.strip().lower().replace("-", "").encode()).hexdigest()


def make_recovery():
    """(codes to show once, text to store)."""
    codes = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(RECOVERY_COUNT)]
    return codes, "\n".join(_hash(c) for c in codes)


def is_on(user):
    return TwoStep.objects.filter(user=user, enabled=True).exists()


def accept(user, code):
    """True if this code (authenticator or an unused recovery code) is good for this person right now. Uses it up."""
    ts = TwoStep.objects.filter(user=user, enabled=True).first()
    if ts is None:
        return True
    step = matching_step(ts.secret, code, ts.last_step)
    if step:
        TwoStep.objects.filter(pk=ts.pk, last_step__lt=step).update(last_step=step)
        return True
    text = (code or "").strip()
    if text:
        h = _hash(text)
        left = [x for x in ts.recovery.split("\n") if x]
        if h in left:
            left.remove(h)
            TwoStep.objects.filter(pk=ts.pk).update(recovery="\n".join(left))
            return True
    return False


def recovery_left(user):
    ts = TwoStep.objects.filter(user=user).first()
    return len([x for x in ts.recovery.split("\n") if x]) if ts else 0


# ---- who must use it, and from when (r348) ------------------------------------------------------------------------------------------------
REQUIRED_ROLES = ("owner", "executive", "bookkeeper", "accountant")


def required_for(user):
    """True for a signed-in staff login that has one of the roles that must use two-step: owner, executive, bookkeeper, accountant (any of its roles). A superuser with no
    employee record counts as an owner."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active or not user.is_staff:
        return False
    from .models import Employee
    emp = Employee.objects.filter(user=user).first()
    if emp is None:
        return bool(user.is_superuser)
    return any(r in REQUIRED_ROLES for r in emp.all_roles)


def start_date():
    from . import branding
    return branding.current().two_step_required_from


def state(user, today=None):
    """'off' (nothing asked of this person), 'reminder' (required, not on yet, and the start date is still ahead) or 'enforced' (required, not on, and the date has come)."""
    from django.conf import settings
    from django.utils import timezone
    if getattr(settings, "DEMO_MODE", False) or not getattr(settings, "REQUIRE_TWO_STEP", True):
        return "off"
    start = start_date()
    if start is None or not required_for(user) or is_on(user):
        return "off"
    return "enforced" if (today or timezone.localdate()) >= start else "reminder"


def locked_in(user, today=None):
    """True when this person's two-step may not be switched off, because their role requires it and the start date has come."""
    from django.conf import settings
    from django.utils import timezone
    if getattr(settings, "DEMO_MODE", False) or not getattr(settings, "REQUIRE_TWO_STEP", True):
        return False
    start = start_date()
    return bool(start is not None and required_for(user) and (today or timezone.localdate()) >= start)
