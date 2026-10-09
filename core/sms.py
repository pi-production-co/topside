"""
Sending one text message through Twilio, with nothing but the Python standard library.

Set three environment variables (on Render: Environment tab):
    TWILIO_ACCOUNT_SID   starts with AC
    TWILIO_AUTH_TOKEN
    TWILIO_FROM          your Twilio number, like +15555550123 (or a Messaging Service id starting with MG)

Without them, `configured()` is False and nothing is ever sent. Tests swap `_post` for a fake.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
OPTED_OUT_CODE = 21610          # Twilio: the person replied STOP to this number


class SmsError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _env(name):
    return os.environ.get(name, "").strip()


def configured():
    return bool(_env("TWILIO_ACCOUNT_SID") and _env("TWILIO_AUTH_TOKEN") and _env("TWILIO_FROM"))


def normalize(phone):
    """'(555) 123-4567' -> '+15551234567'. Returns '' if it can't be a real number."""
    raw = str(phone or "").strip()
    d = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        return "+" + d if 8 <= len(d) <= 15 else ""
    if len(d) == 10:
        return "+1" + d
    if len(d) == 11 and d.startswith("1"):
        return "+" + d
    return ""


def _post(url, fields, sid, token):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode() or "{}")
        except ValueError:
            body = {}
        raise SmsError(body.get("message") or f"Twilio answered {exc.code}.", body.get("code")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SmsError("Could not reach Twilio. Try again in a few minutes.") from exc


def send(to_phone, body):
    """Send one text. Returns Twilio's message id. Raises SmsError with a message a person can read."""
    if not configured():
        raise SmsError("Texting is not set up yet. See 'Appointment reminder texts' in the README.")
    to = normalize(to_phone)
    if not to:
        raise SmsError("That phone number can't receive texts.")
    sender = _env("TWILIO_FROM")
    fields = {"To": to, "Body": body}
    fields["MessagingServiceSid" if sender.startswith("MG") else "From"] = sender
    sid = _env("TWILIO_ACCOUNT_SID")
    data = _post(API.format(sid=sid), fields, sid, _env("TWILIO_AUTH_TOKEN"))
    return str(data.get("sid", ""))
