"""
The live connection to QuickBooks Online / Intuit Enterprise Suite (OAuth 2.0 and the Accounting API).

Rules this module keeps (they are also the answers given on Intuit's app questionnaire):
- Nothing runs by itself unless an owner turned it on. A call happens when an owner clicks Connect, Import, Pull or Disconnect, or,
  only after the owner ticks "Pull job costs every morning" (core/qbo_costs.py), once a day. That pull only reads.
- Endpoints come from Intuit's discovery document (cached), with built-in fallbacks.
- Access tokens last about an hour; one is refreshed just before a request when it is within 5 minutes of ending. Intuit
  issues a new refresh token each time, and it is saved at once.
- Tokens are stored encrypted (Fernet, key derived from the server's secret key) and are never logged, shown or sent anywhere
  but Intuit. The client ID and secret come from the server's environment, never from code.
- A request that fails for a temporary reason (network, 429, 5xx) is tried again a couple of times. An expired access token is
  refreshed and the request repeated once. A refused login (invalid_grant), an expired refresh token or a second 401 marks the
  connection "needs to be reconnected" and stops. A validation error (400) or a refusal (403) is reported, never retried.
- Every failure is written to QboLog with Intuit's `intuit_tid` header so Intuit support can find it.
- The CSRF `state` value is random per connect attempt, kept in the session, and checked on the way back.
All outside calls go through _http(), the one place tests replace.
"""
import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import QboConnection, QboLog

SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
DISCOVERY = {"sandbox": "https://developer.intuit.com/.well-known/openid_sandbox_configuration",
             "production": "https://developer.intuit.com/.well-known/openid_configuration"}
FALLBACK = {"authorization_endpoint": "https://appcenter.intuit.com/connect/oauth2",
            "token_endpoint": "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
            "revocation_endpoint": "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"}
API_BASE = {"sandbox": "https://sandbox-quickbooks.api.intuit.com", "production": "https://quickbooks.api.intuit.com"}
REFRESH_EARLY = timedelta(minutes=5)
RETRIES = 2                                 # extra tries after the first, for temporary failures
LOG_KEEP_DAYS = 90
PAGE = 1000
MAX_PAGES = 30

_discovery_cache = {}


class QboError(Exception):
    """A failure with a message that is safe to show an owner."""
    def __init__(self, message, status=None, tid="", reconnect=False):
        super().__init__(message)
        self.status, self.tid, self.reconnect = status, tid, reconnect


# ---- settings ------------------------------------------------------------

def environment():
    env = (getattr(settings, "QBO_ENVIRONMENT", "") or "sandbox").strip().lower()
    return env if env in ("sandbox", "production") else "sandbox"


def configured():
    return bool(getattr(settings, "QBO_CLIENT_ID", "") and getattr(settings, "QBO_CLIENT_SECRET", ""))


def redirect_uri(request):
    return (getattr(settings, "QBO_REDIRECT_URI", "") or request.build_absolute_uri("/app/quickbooks/callback/")).strip()


# ---- the one place that talks to the network (tests replace this) ------------

def _http(method, url, headers=None, data=None, timeout=25):
    """Returns (status, headers with lower-case names, body text). Network trouble raises OSError."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError) as exc:
        raise OSError(str(exc)) from exc


def _sleep(seconds):
    time.sleep(seconds)


# ---- logging -------------------------------------------------------------

def log(what, request="", status=None, tid="", message=""):
    """Never pass a token, key or record into this."""
    QboLog.objects.create(what=what[:40], request=request[:300], status=status, intuit_tid=(tid or "")[:120], message=(message or "")[:500])
    QboLog.objects.filter(at__lt=timezone.now() - timedelta(days=LOG_KEEP_DAYS)).delete()


# ---- token encryption ----------------------------------------------------

def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("topside-qbo-tokens:" + settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode() if text else ""


def decrypt(blob):
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(blob.encode()).decode() if blob else ""
    except InvalidToken:
        return ""


# ---- discovery document --------------------------------------------------

def endpoints():
    env = environment()
    cached = _discovery_cache.get(env)
    if cached and time.time() - cached[0] < 86400:
        return cached[1]
    found = dict(FALLBACK)
    try:
        status, _h, body = _http("GET", DISCOVERY[env], {"Accept": "application/json"}, timeout=10)
        if status == 200:
            doc = json.loads(body)
            for k in FALLBACK:
                if doc.get(k, "").startswith("https://"):
                    found[k] = doc[k]
    except (OSError, ValueError):
        pass                                          # use the built-in addresses
    _discovery_cache[env] = (time.time(), found)
    return found


# ---- connecting ----------------------------------------------------------

def begin(request):
    """The address to send the owner to. Remembers a random state value in their session."""
    if not configured():
        raise QboError("QuickBooks keys are not set on the server yet (QBO_CLIENT_ID and QBO_CLIENT_SECRET).")
    state = secrets.token_urlsafe(32)
    request.session["qbo_state"] = state
    query = urllib.parse.urlencode({"client_id": settings.QBO_CLIENT_ID, "scope": SCOPE, "redirect_uri": redirect_uri(request), "response_type": "code", "state": state})
    return f"{endpoints()['authorization_endpoint']}?{query}"


def _basic():
    return "Basic " + base64.b64encode(f"{settings.QBO_CLIENT_ID}:{settings.QBO_CLIENT_SECRET}".encode()).decode()


def _token_call(form, what):
    """POST to the token address. Returns the parsed reply or raises QboError."""
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded", "Authorization": _basic()}
    last = None
    for attempt in range(RETRIES + 1):
        try:
            status, hdr, body = _http("POST", endpoints()["token_endpoint"], headers, urllib.parse.urlencode(form).encode())
        except OSError as exc:
            last = QboError("Could not reach QuickBooks. Try again in a minute.")
            log(what, "token", None, "", f"Network trouble: {str(exc)[:200]}")
        else:
            tid = hdr.get("intuit_tid", "")
            if status == 200:
                try:
                    return json.loads(body)
                except ValueError:
                    last = QboError("QuickBooks sent a reply that could not be read.", status, tid)
                    log(what, "token", status, tid, "Unreadable reply")
            else:
                error = ""
                try:
                    error = json.loads(body).get("error", "")
                except ValueError:
                    pass
                if status in (400, 401) or error == "invalid_grant":
                    log(what, "token", status, tid, f"Refused: {error or 'invalid request'}")
                    raise QboError("QuickBooks no longer accepts this connection. An owner needs to reconnect.", status, tid, reconnect=True)
                last = QboError("QuickBooks had a problem. Try again in a minute.", status, tid)
                log(what, "token", status, tid, f"Server problem: {error or status}")
                if status < 500 and status != 429:
                    raise last
        if attempt < RETRIES:
            _sleep(1 + attempt)
    raise last


def _save_tokens(conn, reply):
    now = timezone.now()
    conn.access_token = encrypt(reply["access_token"])
    conn.refresh_token = encrypt(reply["refresh_token"])
    conn.access_expires_at = now + timedelta(seconds=int(reply.get("expires_in", 3600)))
    conn.refresh_expires_at = now + timedelta(seconds=int(reply.get("x_refresh_token_expires_in", 8640000)))
    conn.status = QboConnection.Status.CONNECTED
    conn.last_error = ""


def finish(request, user):
    """The owner comes back from Intuit. Checks the state value, trades the code for tokens, saves them."""
    sent = request.session.pop("qbo_state", "")
    got = request.GET.get("state", "")
    if not sent or not got or not secrets.compare_digest(sent, got):
        log("csrf", "callback", None, "", "State value missing or did not match; connection refused")
        raise QboError("That sign-in could not be verified (it may have expired). Start again from the QuickBooks page.")
    if request.GET.get("error"):
        log("denied", "callback", None, "", f"Intuit returned: {request.GET.get('error')[:80]}")
        raise QboError("QuickBooks access was not approved, so nothing was connected.")
    code, realm = request.GET.get("code", ""), request.GET.get("realmId", "")
    if not code or not realm:
        raise QboError("QuickBooks did not send back what was needed. Start again from the QuickBooks page.")
    reply = _token_call({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(request)}, "connect")
    conn = QboConnection.current()
    conn.realm_id, conn.environment, conn.connected_by, conn.connected_at = realm[:40], environment(), user, timezone.now()
    _save_tokens(conn, reply)
    conn.company_name = ""
    conn.save()
    log("connected", f"company {realm[:40]}", 200, "", f"Connected ({environment()})")
    try:
        info = get(request_path="companyinfo/" + conn.realm_id)
        conn.company_name = ((info.get("CompanyInfo") or {}).get("CompanyName") or "")[:200]
        conn.save(update_fields=["company_name"])
    except QboError:
        pass                                          # the name is only for display
    return conn


def refresh(conn):
    """Trade the refresh token for a new pair. Raises QboError(reconnect=True) if QuickBooks refuses."""
    token = decrypt(conn.refresh_token)
    if not token:
        _needs_reconnect(conn, "No saved login")
        raise QboError("The saved QuickBooks login is unreadable. An owner needs to reconnect.", reconnect=True)
    try:
        reply = _token_call({"grant_type": "refresh_token", "refresh_token": token}, "refresh")
    except QboError as exc:
        if exc.reconnect:
            _needs_reconnect(conn, "QuickBooks refused the saved login")
        raise
    _save_tokens(conn, reply)
    conn.save()
    return conn


def _needs_reconnect(conn, why):
    conn.status = QboConnection.Status.RECONNECT
    conn.access_token = conn.refresh_token = ""
    conn.last_error = why[:300]
    conn.save()


def disconnect(conn):
    """Revoke at Intuit if possible; always forget the tokens here."""
    token = decrypt(conn.refresh_token)
    if token and configured():
        try:
            _http("POST", endpoints()["revocation_endpoint"], {"Accept": "application/json", "Content-Type": "application/json", "Authorization": _basic()},
                  json.dumps({"token": token}).encode(), timeout=15)
        except OSError:
            pass
    conn.access_token = conn.refresh_token = ""
    conn.access_expires_at = conn.refresh_expires_at = None
    conn.status = QboConnection.Status.DISCONNECTED
    conn.last_error = ""
    conn.save()
    log("disconnected", "", None, "", "Disconnected by an owner")


# ---- asking for data -----------------------------------------------------

def _fault_text(body):
    try:
        errors = (json.loads(body).get("Fault") or {}).get("Error") or []
        if errors:
            e = errors[0]
            return " - ".join(x for x in (e.get("Message"), e.get("Detail")) if x)[:300]
    except (ValueError, AttributeError):
        pass
    return ""


def get(request_path, params=None):
    """GET one Accounting API address for the connected company and return the parsed JSON."""
    return _call("GET", request_path, params)


def post(request_path, payload, params=None, request_id=""):
    """
    POST JSON to the Accounting API (create or update a record) and return the parsed reply. `request_id` makes a repeated
    send of the same thing safe: QuickBooks answers a repeat with the first result instead of making a second record.
    """
    extra = dict(params or {})
    if request_id:
        extra["requestid"] = request_id[:50]
    return _call("POST", request_path, extra, payload)


def _call(method, request_path, params=None, payload=None):
    conn = QboConnection.current()
    if conn.status != QboConnection.Status.CONNECTED or not conn.realm_id:
        raise QboError("QuickBooks is not connected." if conn.status == QboConnection.Status.DISCONNECTED else "QuickBooks needs to be reconnected.",
                       reconnect=conn.status == QboConnection.Status.RECONNECT)
    query = {"minorversion": MINOR_VERSION, **(params or {})}
    url = f"{API_BASE[conn.environment if conn.environment in API_BASE else 'sandbox']}/v3/company/{conn.realm_id}/{request_path}?{urllib.parse.urlencode(query)}"
    shown = (method + " " if method != "GET" else "") + request_path + ("?" + urllib.parse.urlencode(params)[:120] if params else "")
    body_bytes = json.dumps(payload).encode() if payload is not None else None
    refreshed, last = False, None
    for attempt in range(RETRIES + 1):
        if not conn.access_expires_at or conn.access_expires_at - timezone.now() < REFRESH_EARLY or not conn.access_token:
            refresh(conn)
            refreshed = True
        headers = {"Accept": "application/json", "Authorization": "Bearer " + decrypt(conn.access_token)}
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, hdr, body = _http(method, url, headers, body_bytes)
        except OSError as exc:
            last = QboError("Could not reach QuickBooks. Try again in a minute.")
            log("network", shown, None, "", f"Network trouble: {str(exc)[:200]}")
        else:
            tid = hdr.get("intuit_tid", "")
            if status == 200:
                conn.last_used_at = timezone.now()
                conn.save(update_fields=["last_used_at"])
                try:
                    return json.loads(body)
                except ValueError:
                    raise QboError("QuickBooks sent a reply that could not be read.", status, tid) from None
            text = _fault_text(body)
            if status == 401:
                log("expired", shown, status, tid, text or "Access token rejected")
                if refreshed:
                    _needs_reconnect(conn, "QuickBooks rejected a fresh login")
                    raise QboError("QuickBooks rejected the saved login. An owner needs to reconnect.", status, tid, reconnect=True)
                refresh(conn)
                refreshed = True
                continue
            if status == 400:
                log("validation", shown, status, tid, text or "Request not accepted")
                raise QboError(f"QuickBooks did not accept the request{': ' + text if text else ''}.", status, tid)
            if status == 403:
                log("refused", shown, status, tid, text or "Not allowed")
                raise QboError("QuickBooks refused that request. The company's plan or this login may not include it" + (f" ({text})" if text else "") + ".", status, tid)
            if status == 404:
                log("not found", shown, status, tid, text or "Not found")
                raise QboError("QuickBooks could not find that.", status, tid)
            last = QboError("QuickBooks is busy or had a problem. Try again in a minute.", status, tid)
            log("retry" if attempt < RETRIES else "failed", shown, status, tid, text or ("Too many requests" if status == 429 else "Server problem"))
            if status != 429 and status < 500:
                raise last
        if attempt < RETRIES:
            _sleep(1 + attempt * 2)
    raise last


def query_all(entity, where="", order=""):
    """Every row of one kind (Estimate, Invoice...), fetched a page at a time."""
    rows = []
    for page in range(MAX_PAGES):
        sql = f"select * from {entity}" + (f" where {where}" if where else "") + (f" order by {order}" if order else "") + f" startposition {page * PAGE + 1} maxresults {PAGE}"
        got = (get("query", {"query": sql}).get("QueryResponse") or {}).get(entity) or []
        rows += got
        if len(got) < PAGE:
            break
    return rows
