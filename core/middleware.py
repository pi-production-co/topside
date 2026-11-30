"""Make people choose their own password the first time they sign in with a temporary one (see models.LoginFlag)."""
from django.contrib import messages
from django.http import HttpResponseRedirect
from django.urls import reverse

from .models import LoginFlag

# Everything a person still needs while they are being asked: the password pages, sign in/out, and the files the pages themselves load.
OPEN_PREFIXES = ("/static/", "/brand/", "/media/", "/manifest.webmanifest", "/sw.js", "/favicon")


def must_change(user):
    return bool(user and user.is_authenticated and LoginFlag.objects.filter(user_id=user.pk, must_change_password=True).exists())


def require(user, on=True):
    """Turn the requirement on (or off) for one login."""
    flag, _ = LoginFlag.objects.get_or_create(user=user)
    if flag.must_change_password != on:
        flag.must_change_password = on
        flag.save(update_fields=["must_change_password"])


class DropNulCharacters:
    """r369: removes NUL characters (%00) from the address's ?parameters before any page sees them.

    PostgreSQL (the live database) refuses any query containing one, so a link like /app/claims/?carrier=%00 crashed the page with a server
    error, while SQLite (local copies) quietly accepted it. Every filter and search box reads these parameters, and none needs a NUL, so they
    are dropped once here rather than in every page. Form posts are already checked by Django's form fields."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if any("\x00" in key or any("\x00" in v for v in values) for key, values in request.GET.lists()):
            clean = request.GET.copy()
            clean.clear()
            for key, values in request.GET.lists():
                clean.setlist(key.replace("\x00", ""), [v.replace("\x00", "") for v in values])
            clean._mutable = False
            request.GET = clean
        return self.get_response(request)


class RequirePasswordChange:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            path = request.path
            change, done = reverse("admin:password_change"), reverse("admin:password_change_done")
            if path == done:
                require(user, False)                        # reached only after the password was really changed
            elif not path.startswith(OPEN_PREFIXES) and path not in (change, reverse("admin:logout"), reverse("admin:login")) and must_change(user):
                if request.method == "GET":
                    messages.info(request, "Welcome! Please choose your own password to continue.")
                return HttpResponseRedirect(change)
        return self.get_response(request)


class RequireTwoStep:
    """Owners, executives, bookkeepers and accountants must use two-step sign-in (core/two_step.py). Before the start date set in Setup > Branding they see a reminder once a day;
    from that date they can only reach the Two-step sign-in page (and sign out, change the password, and load the page's own files) until it is switched on."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not request.path.startswith(OPEN_PREFIXES):
            from . import two_step
            st = two_step.state(user)
            if st == "enforced":
                page = reverse("two_step")
                if request.path not in (page, reverse("admin:logout"), reverse("admin:login"), reverse("admin:password_change"), reverse("admin:password_change_done")):
                    if request.method == "GET":
                        messages.warning(request, "Your role needs two-step sign-in. Please set it up now (it takes about two minutes): you can use Topside as soon as it is on.")
                    return HttpResponseRedirect(page)
            elif st == "reminder" and request.method == "GET" and not request.path.startswith(("/app/assistant/", "/app/getting-started/tour/")):
                from django.utils import timezone
                today = timezone.localdate().isoformat()
                if request.session.get("ts_reminded") != today:
                    request.session["ts_reminded"] = today
                    start = two_step.start_date()
                    messages.warning(request, f"Your role will need two-step sign-in from {start:%B} {start.day}. Please set it up before then: My day > Two-step sign-in.")
        return self.get_response(request)


class RememberWho:
    """Lets the change history (core/changelog.py) know who is signed in while a request is handled."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from . import changelog
        changelog.set_request(request)
        try:
            return self.get_response(request)
        finally:
            changelog.clear()
