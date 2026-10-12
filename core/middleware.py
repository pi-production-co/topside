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
