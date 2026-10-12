"""
Error alerts: when a page crashes (a 500 error), email a short report to the owner so nobody has to read Render's logs.

Set CRM_ALERT_EMAIL on the host (one address, or several separated by commas). Mail goes out through the same mail account as estimates.
The report has the time, the page's address (without anything after a "?"), who was signed in, and the error with the lines of code it
passed through. It does NOT include form data, cookies or variable values. The same error is mailed at most once an hour and no more than
20 alerts go out in an hour, so a broken page cannot flood the inbox.
"""
import logging
import os
import sys
import threading
import time
import traceback

from django.conf import settings
from django.core.mail import send_mail

SAME_ERROR_SECONDS = 3600
MAX_PER_HOUR = 20
_lock = threading.Lock()
_seen = {}
_sent = []


def recipients():
    raw = getattr(settings, "CRM_ALERT_EMAIL", "") or os.environ.get("CRM_ALERT_EMAIL", "")
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def send_alert(subject, body):
    """Send now. Raises if there is no address or the mail server refuses (the caller shows why)."""
    to = recipients()
    if not to:
        raise ValueError("No alert address is set (CRM_ALERT_EMAIL).")
    send_mail(f"[Topside] {subject}"[:200], body, None, to, fail_silently=False)


def _allowed(signature, now=None):
    now = now or time.time()
    with _lock:
        _sent[:] = [t for t in _sent if now - t < 3600]
        if len(_sent) >= MAX_PER_HOUR or now - _seen.get(signature, 0) < SAME_ERROR_SECONDS:
            return False
        _seen[signature] = now
        _sent.append(now)
        if len(_seen) > 500:
            for k in [k for k, t in _seen.items() if now - t > SAME_ERROR_SECONDS]:
                _seen.pop(k, None)
        return True


def _report(record):
    exc_type, exc, tb = record.exc_info
    frames = traceback.extract_tb(tb)
    last = frames[-1] if frames else None
    where = f"{last.filename.split('/')[-1]}:{last.lineno}" if last else "unknown"
    request = getattr(record, "request", None)
    path = getattr(request, "path", "") if request is not None else ""
    user = getattr(request, "user", None)
    who = user.get_username() if user is not None and getattr(user, "is_authenticated", False) else "nobody signed in"
    method = getattr(request, "method", "")
    lines = traceback.format_exception_only(exc_type, exc)
    lines = [ln for ln in lines if ln.strip()]
    text = "".join(traceback.format_list(frames)) + "".join(lines)
    subject = f"Error: {exc_type.__name__} at {where}"
    body = (f"A page crashed.\n\nPage: {method} {path}\nSigned in as: {who}\nTime: {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n\n"
            f"{text}\nThis report leaves out form data, cookies and variable values. The same error is mailed at most once an hour.\n")
    return (exc_type.__name__, where), subject, body


class ErrorAlertHandler(logging.Handler):
    def emit(self, record):
        try:
            if not record.exc_info or not recipients():
                return
            signature, subject, body = _report(record)
            if _allowed(signature):
                send_alert(subject, body)
        except Exception:                                     # an alert must never make things worse
            print("Error alert could not be sent:", sys.exc_info()[1], file=sys.stderr)
