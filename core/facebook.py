"""Connect the company's Facebook Page and publish approved marketing posts to it (Phase 2).

Setup (Render environment): META_APP_ID and META_APP_SECRET from the Meta app. Optional: META_LOGIN_CONFIG_ID (only if the Meta app uses
Facebook Login for Business), META_GRAPH_VERSION (default v23.0).

Rules:
- Only an approved post, with the homeowner's OK still on the job, is ever sent, and only once.
- The Page token is stored encrypted and never shown. Nothing is posted until a person with approval rights presses the button.
Network calls go through _get/_post_form/_post_multipart so tests can swap them.
"""
import base64
import hashlib
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
import uuid

from django.conf import settings
from django.core import signing
from django.utils import timezone

from . import marketing
from .models import FacebookConnection, MarketingPost

DEFAULT_VERSION = "v23.0"
SCOPES = "pages_show_list,pages_read_engagement,pages_manage_posts,instagram_basic,instagram_content_publish"
CHOOSE_SALT = "topside-facebook-choose"


class FacebookError(Exception):
    """Something staff can read. The message is shown as-is."""


def _env(name):
    return (os.environ.get(name) or "").strip()


def configured():
    return bool(_env("META_APP_ID") and _env("META_APP_SECRET"))


def _base():
    return f"https://graph.facebook.com/{_env('META_GRAPH_VERSION') or DEFAULT_VERSION}"


# ---- token encryption ----------------------------------------------------------------
def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("topside-facebook-tokens:" + settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode() if text else ""


def decrypt(blob):
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(blob.encode()).decode() if blob else ""
    except InvalidToken:
        return ""


# ---- network (swapped in tests) ------------------------------------------------------
def _read(req):
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            body = {}
        raise FacebookError(_explain(body.get("error") or {}, exc.code)) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise FacebookError("Could not reach Facebook. Try again in a minute.") from exc


def _get(path, params):
    return _read(urllib.request.Request(f"{_base()}{path}?{urllib.parse.urlencode(params)}"))


def _post_form(path, data):
    return _read(urllib.request.Request(f"{_base()}{path}", data=urllib.parse.urlencode(data).encode(), method="POST"))


def _post_multipart(path, fields, file_name, file_bytes):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += f'--{boundary}\r\nContent-Disposition: form-data; name="source"; filename="{file_name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{_base()}{path}", data=body, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return _read(req)


def _explain(err, status):
    code = err.get("code")
    if code == 190 or status == 401:
        return "Facebook says the connection has expired or was removed. Connect the Page again."
    if code in (10, 200, 283) or status == 403:
        return "Facebook says this app or login does not have permission to post to the Page. Check the app's permissions and that you have a role on the app."
    msg = (err.get("message") or "").strip()
    return ("Facebook refused it: " + msg[:200]) if msg else "Facebook had a problem. Try again."


# ---- connecting ----------------------------------------------------------------------
def redirect_uri(request):
    from django.urls import reverse
    uri = request.build_absolute_uri(reverse("facebook_callback"))
    host = request.get_host().split(":")[0]
    return uri.replace("http://", "https://", 1) if host not in ("localhost", "127.0.0.1") else uri


def login_url(request):
    if not configured():
        raise FacebookError("Facebook is not set up yet. META_APP_ID and META_APP_SECRET must be added on the server.")
    state = secrets.token_urlsafe(16)
    request.session["fb_state"] = state
    q = {"client_id": _env("META_APP_ID"), "redirect_uri": redirect_uri(request), "state": state, "response_type": "code"}
    if _env("META_LOGIN_CONFIG_ID"):
        q["config_id"] = _env("META_LOGIN_CONFIG_ID")
    else:
        q["scope"] = SCOPES
    return f"https://www.facebook.com/{_env('META_GRAPH_VERSION') or DEFAULT_VERSION}/dialog/oauth?{urllib.parse.urlencode(q)}"


def exchange(request, code, state):
    """Sign-in finished: returns the long-lived user token. Raises FacebookError."""
    want = request.session.pop("fb_state", "")
    if not want or not secrets.compare_digest(want, state or ""):
        raise FacebookError("That sign-in could not be checked. Start again from Marketing settings.")
    short = _get("/oauth/access_token", {"client_id": _env("META_APP_ID"), "client_secret": _env("META_APP_SECRET"), "redirect_uri": redirect_uri(request), "code": code})
    token = short.get("access_token")
    if not token:
        raise FacebookError("Facebook did not return a sign-in. Try again.")
    long = _get("/oauth/access_token", {"grant_type": "fb_exchange_token", "client_id": _env("META_APP_ID"), "client_secret": _env("META_APP_SECRET"), "fb_exchange_token": token})
    return long.get("access_token") or token


def _usable(rows):
    return [p for p in rows if p.get("id") and p.get("access_token")]


def selected_page_ids(user_token):
    """Page ids the person ticked in the sign-in window (Facebook records them against the permission)."""
    try:
        data = _get("/debug_token", {"input_token": user_token, "access_token": f"{_env('META_APP_ID')}|{_env('META_APP_SECRET')}"}).get("data", {})
    except FacebookError:
        return []
    if not isinstance(data, dict):
        return []
    ids = []
    for g in data.get("granular_scopes") or []:
        if g.get("scope") in ("pages_show_list", "pages_manage_posts", "pages_read_engagement"):
            ids += [str(i) for i in g.get("target_ids") or []]
    return list(dict.fromkeys(ids))


def pages_for(user_token):
    """Pages we can post to: the normal list first, then the ones ticked in the sign-in window, then the ones under the person's business portfolios."""
    found = _usable(_get("/me/accounts", {"access_token": user_token, "fields": "id,name,access_token", "limit": 50}).get("data", []))
    if found:
        return found
    for pid in selected_page_ids(user_token)[:10]:
        try:
            one = _get(f"/{pid}", {"access_token": user_token, "fields": "id,name,access_token"})
        except FacebookError:
            continue
        found += _usable([one])
    if found:
        return found
    try:
        businesses = _get("/me/businesses", {"access_token": user_token, "fields": "id,name", "limit": 10}).get("data", [])
    except FacebookError:
        businesses = []
    for b in businesses:
        for edge in ("owned_pages", "client_pages"):
            try:
                found += _usable(_get(f"/{b['id']}/{edge}", {"access_token": user_token, "fields": "id,name,access_token", "limit": 25}).get("data", []))
            except FacebookError:
                continue
    return list({p["id"]: p for p in found}.values())


def granted(user_token):
    """({granted permissions}, {declined permissions}) the person gave this app, or None when Facebook will not say."""
    try:
        rows = _get("/me/permissions", {"access_token": user_token}).get("data", [])
    except FacebookError:
        return None
    return ({r.get("permission") for r in rows if r.get("status") == "granted"}, {r.get("permission") for r in rows if r.get("status") != "granted"})


def why_no_pages(user_token):
    """A plain sentence for when Facebook lists no Pages, saying what was and was not granted."""
    info = granted(user_token)
    base = "Facebook did not list any Pages you manage."
    if info is None:
        return base + " Make sure you have full control of the company Page and a role on the app."
    ok, no = info
    need = {"pages_show_list", "pages_manage_posts", "pages_read_engagement"}
    missing = sorted(need - ok)
    if missing:
        return (base + " Facebook only allowed: " + (", ".join(sorted(ok)) or "nothing") + ". Not allowed: " + ", ".join(missing) +
                ". In the sign-in window, choose the company Page and keep every permission switched on. If the window never asked which Page, the Meta app's login configuration needs fixing.")
    ids = selected_page_ids(user_token)
    if not ids:
        return base + " The permissions were granted, but no Page was ticked in the sign-in window. Sign in again and tick the company Page."
    return (base + f" You did tick {len(ids)} Page{'s' if len(ids) != 1 else ''} in the sign-in window, but Facebook would not hand over a posting key for "
            "them. That happens when this Facebook account only has partial access to the Page. In Meta Business Suite, give this account full control (Facebook access) over the Page, then try again.")


def pack(user_token):
    """A signed, short-lived note carrying the user token between the two connect steps (so nothing is kept on the server meanwhile)."""
    return signing.dumps(encrypt(user_token), salt=CHOOSE_SALT)


def unpack(blob):
    try:
        return decrypt(signing.loads(blob, salt=CHOOSE_SALT, max_age=600))
    except signing.BadSignature:
        raise FacebookError("That took too long. Start again from Marketing settings.")


def instagram_for(page_id, page_token):
    """(Instagram account id, username) linked to the Page, or ("", "") when none is linked or Facebook will not say."""
    try:
        data = _get(f"/{page_id}", {"access_token": page_token, "fields": "instagram_business_account{id,username}"})
    except FacebookError:
        return "", ""
    ig = data.get("instagram_business_account") or {}
    return str(ig.get("id") or ""), (ig.get("username") or "")[:100]


def save_page(page, user):
    conn = FacebookConnection.current()
    conn.instagram_id, conn.instagram_name = instagram_for(page["id"], page["access_token"])
    conn.page_id, conn.page_name = page["id"], (page.get("name") or "")[:200]
    conn.page_token = encrypt(page["access_token"])
    conn.status, conn.connected_by, conn.connected_at, conn.last_error = FacebookConnection.Status.CONNECTED, user, timezone.now(), ""
    conn.save()
    return conn


def disconnect():
    conn = FacebookConnection.current()
    conn.page_id = conn.page_name = conn.page_token = conn.last_error = conn.instagram_id = conn.instagram_name = ""
    conn.status = FacebookConnection.Status.DISCONNECTED
    conn.save()


def connected():
    conn = FacebookConnection.current()
    return conn if conn.status == FacebookConnection.Status.CONNECTED and conn.page_id and conn.page_token else None


# ---- publishing ----------------------------------------------------------------------
IG_SALT = "topside-instagram-image"
IG_MAX_AGE = 3600


def instagram_ready():
    conn = connected()
    return conn if conn and conn.instagram_id else None


def image_token(post):
    return signing.dumps(post.pk, salt=IG_SALT)


def image_post_for(token):
    """The post a short-lived Instagram picture link was made for, or None."""
    try:
        pk = signing.loads(token, salt=IG_SALT, max_age=IG_MAX_AGE)
    except signing.BadSignature:
        return None
    return MarketingPost.objects.filter(pk=pk, status=MarketingPost.Status.APPROVED, job__photos_ok=True).select_related("job").first()


def image_url(post):
    from django.urls import reverse
    base = getattr(settings, "PUBLIC_URL", "").rstrip("/")
    if not base:
        raise FacebookError("PUBLIC_URL is not set on the server, so Instagram cannot fetch the picture.")
    return base + reverse("instagram_image", args=[image_token(post)])


def _checks(post, user, scheduled):
    if not (user and marketing.can_approve(user)):
        raise FacebookError("Only the marketing director can post." if not scheduled else "The person who scheduled this no longer has approval rights.")
    if post.status != MarketingPost.Status.APPROVED:
        raise FacebookError("Only an approved post can be posted.")
    try:
        marketing.require_ok(post.job)
    except marketing.MarketingError as exc:
        raise FacebookError(str(exc)) from exc


def publish_instagram(post, user, scheduled=False):
    """Post the approved picture and the Instagram caption to the linked Instagram account. Returns the Instagram media id."""
    _checks(post, user, scheduled)
    if post.instagram_post_id:
        raise FacebookError("This post is already on Instagram.")
    conn = instagram_ready()
    if not conn:
        raise FacebookError("No Instagram account is linked. Link the Instagram account to the Facebook Page, then connect the Page again in Marketing settings.")
    caption = post.caption_instagram.strip()
    if not caption:
        raise FacebookError("This post has no Instagram caption.")
    token = decrypt(conn.page_token)
    try:
        made = _post_form(f"/{conn.instagram_id}/media", {"image_url": image_url(post), "caption": caption[:2200], "access_token": token})
        cid = made.get("id")
        if not cid:
            raise FacebookError("Instagram did not accept the picture.")
        for _ in range(5):                                     # normally ready at once; wait briefly otherwise
            state = _get(f"/{cid}", {"fields": "status_code", "access_token": token}).get("status_code", "FINISHED")
            if state == "FINISHED":
                break
            if state in ("ERROR", "EXPIRED"):
                raise FacebookError("Instagram could not process the picture.")
            _sleep(2)
        else:
            raise FacebookError("Instagram is still processing the picture. Try again in a few minutes.")
        out = _post_form(f"/{conn.instagram_id}/media_publish", {"creation_id": cid, "access_token": token})
    except FacebookError as exc:
        post.instagram_error = str(exc)[:300]
        post.save(update_fields=["instagram_error", "updated_at"])
        raise
    mid = str(out.get("id") or "")
    if not mid:
        raise FacebookError("Instagram did not confirm the post. Check the account before trying again.")
    post.instagram_post_id, post.instagram_posted_at, post.instagram_error = mid[:60], timezone.now(), ""
    post.save(update_fields=["instagram_post_id", "instagram_posted_at", "instagram_error", "updated_at"])
    return mid


def _sleep(seconds):
    import time
    time.sleep(seconds)

def publish(post, user, scheduled=False):
    """Post the approved picture and Facebook caption to the Page. Returns the Facebook post id."""
    if not (user and marketing.can_approve(user)):
        raise FacebookError("Only the marketing director can post." if not scheduled else "The person who scheduled this no longer has approval rights.")
    if post.status != MarketingPost.Status.APPROVED:
        raise FacebookError("Only an approved post can be posted.")
    if post.facebook_post_id:
        raise FacebookError("This post is already on Facebook.")
    try:
        marketing.require_ok(post.job)
        image = marketing.render(post)
    except marketing.MarketingError as exc:
        raise FacebookError(str(exc)) from exc
    conn = connected()
    if not conn:
        raise FacebookError("No Facebook Page is connected. Connect one in Marketing settings.")
    caption = post.caption_facebook.strip()
    if not caption:
        raise FacebookError("This post has no Facebook caption.")
    try:
        out = _post_multipart(f"/{conn.page_id}/photos", {"message": caption, "published": "true", "access_token": decrypt(conn.page_token)}, f"post-{post.pk}.jpg", image)
    except FacebookError as exc:
        post.facebook_error = str(exc)[:300]
        post.save(update_fields=["facebook_error", "updated_at"])
        if "Connect the Page again" in str(exc):
            conn.status, conn.last_error = FacebookConnection.Status.RECONNECT, str(exc)[:300]
            conn.save(update_fields=["status", "last_error"])
        raise
    fid = str(out.get("post_id") or out.get("id") or "")
    if not fid:
        raise FacebookError("Facebook did not confirm the post. Check the Page before trying again.")
    post.facebook_post_id, post.facebook_posted_at, post.facebook_error = fid[:60], timezone.now(), ""
    post.scheduled_for = None
    post.save(update_fields=["facebook_post_id", "facebook_posted_at", "facebook_error", "scheduled_for", "updated_at"])
    return fid
