"""The sign-in form with the lock check (see core/lockout.py)."""
from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm

from . import lockout


class LockoutLoginForm(AdminAuthenticationForm):
    def clean(self):
        username = self.cleaned_data.get("username")
        minutes = lockout.locked_minutes(username, lockout.client_ip(self.request))
        if minutes:
            raise forms.ValidationError(lockout.message(minutes), code="locked")
        return super().clean()
