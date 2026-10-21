"""
Voice to text (r173): turn a short recording into words, for notes and inspections.

The phone records a clip (the browser's MediaRecorder), sends it here, and gets text back. The audio is passed to a speech-to-text service and then
thrown away: only a small VoiceLog row (who, how big, worked or not) is kept for the hourly limit and for cost. Never the audio, never the words.

Turn it on with environment variables (Render > Environment; never paste keys into chat or the code):
    TRANSCRIBE_API_KEY   the service's key. Without it, the mic buttons are hidden.
    TRANSCRIBE_URL       optional. Default is OpenAI's https://api.openai.com/v1/audio/transcriptions. Any service with the same
                         "audio/transcriptions" shape works (for example Groq at https://api.groq.com/openai/v1/audio/transcriptions).
    TRANSCRIBE_MODEL     optional. Default gpt-transcribe. Change it if the service retires or renames a model.

In demo mode (CRM_DEMO=1) with no key, a fixed sample sentence comes back so the feature can be shown without a vendor. Stdlib only; tests swap `_post`.
"""
import json
import os
import urllib.error
import urllib.request
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

DEFAULT_URL = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_MODEL = "gpt-transcribe"
MAX_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 180                       # the page stops a recording at this length
PER_HOUR = 60                           # transcriptions one person may ask for in an hour
EXTENSIONS = {"webm", "mp4", "m4a", "mp3", "wav", "mpeg", "mpga", "ogg", "oga"}
HINT = ("Roofing inspection and job notes from a roofing contractor. Terms that may come up: shingles, squares, ridge cap, ridge vent, drip edge, "
        "flashing, step flashing, counter flashing, valley, underlayment, ice and water shield, decking, OSB, plywood, soffit, fascia, gutters, "
        "downspouts, pipe boot, TPO, EPDM, modified bitumen, standing seam metal, granule loss, hail damage, wind damage, nail pops, blistering, "
        "curling, hip, rake, eave, parapet, scupper, pitch, tear-off, re-roof.")
DEMO_TEXT = "Demo recording. Shingles on the south slope show granule loss and a few lifted tabs near the ridge. Flashing at the chimney looks loose and needs resealing."


class VoiceError(Exception):
    """A reason the words could not be made. The message is safe to show to staff as-is. retry=True means trying the same recording again later may work."""
    def __init__(self, message, retry=False):
        super().__init__(message)
        self.retry = retry


def _env(name):
    return os.environ.get(name, "").strip()


def configured():
    return bool(_env("TRANSCRIBE_API_KEY"))


def enabled():
    """Should the mic buttons show?"""
    return configured() or bool(getattr(settings, "DEMO_MODE", False))


def cfg(url):
    """What the page's script needs."""
    return {"on": enabled(), "url": url, "max": MAX_SECONDS}


def _post(url, key, fields, filename, content_type, data, timeout=90):
    """One multipart POST. Returns the parsed JSON. Swapped out in tests."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'.encode())
    parts.append(data)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, data=b"".join(parts), method="POST", headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace") or "{}")


def _limit_ok(user):
    if user is None or not getattr(user, "pk", None):
        return True
    from .models import VoiceLog
    since = timezone.now() - timedelta(hours=1)
    return VoiceLog.objects.filter(user=user, created_at__gte=since).count() < PER_HOUR


def _log(user, context, size, chars, ok, error=""):
    from .models import VoiceLog
    VoiceLog.objects.create(user=user if getattr(user, "pk", None) else None, context=(context or "")[:60], audio_bytes=size, chars=chars, ok=ok, error=(error or "")[:200])


def transcribe(user, data, filename="clip.webm", content_type="audio/webm", context=""):
    """Words for one recording, or VoiceError."""
    if not enabled():
        raise VoiceError("Voice to text is not turned on. Ask the office.")
    size = len(data or b"")
    if not size:
        raise VoiceError("That recording was empty. Try again.")
    if size > MAX_BYTES:
        raise VoiceError("That recording is too long. Keep each one under three minutes.")
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext not in EXTENSIONS:
        raise VoiceError("That kind of recording is not supported on this phone. Type it, or use the keyboard's own microphone button.")
    if not _limit_ok(user):
        _log(user, context, size, 0, False, "hourly limit")
        raise VoiceError("That is a lot of recordings this hour. Wait a little, or type this one.")
    if not configured():                                         # demo mode
        _log(user, context, size, len(DEMO_TEXT), True)
        return DEMO_TEXT
    try:
        out = _post(_env("TRANSCRIBE_URL") or DEFAULT_URL, _env("TRANSCRIBE_API_KEY"), {"model": _env("TRANSCRIBE_MODEL") or DEFAULT_MODEL, "prompt": HINT},
                    filename, content_type or "application/octet-stream", data)
    except urllib.error.HTTPError as exc:
        _log(user, context, size, 0, False, f"http {exc.code}")
        if exc.code in (401, 403):
            raise VoiceError("Voice to text is not set up correctly. Tell the office.")
        if exc.code == 429:
            raise VoiceError("The voice service is busy. Try again in a minute.", retry=True)
        if exc.code in (400, 413, 415):
            raise VoiceError("The voice service could not read that recording. Try again, or type it.")
        raise VoiceError("The voice service had a problem. Try again in a minute.", retry=True)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        _log(user, context, size, 0, False, "no connection")
        raise VoiceError("Could not reach the voice service. Check your signal and try again.", retry=True)
    text = " ".join(str((out or {}).get("text") or "").split())
    if not text:
        _log(user, context, size, 0, False, "no words")
        raise VoiceError("No words were heard. Hold the phone closer and try again.")
    _log(user, context, size, len(text), True)
    return text
