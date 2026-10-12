"""The sign-in form with the lock check (see core/lockout.py)."""
from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm

from . import lockout, two_step


class LockoutLoginForm(AdminAuthenticationForm):
    code = forms.CharField(
        label="Two-step code", required=False, max_length=20,
        help_text="Only if you turned on two-step sign-in: the 6-digit code from your authenticator app, or a recovery code. Otherwise leave this empty.",
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}),
    )

    def clean(self):
        username = self.cleaned_data.get("username")
        ip = lockout.client_ip(self.request)
        minutes = lockout.locked_minutes(username, ip)
        if minutes:
            raise forms.ValidationError(lockout.message(minutes), code="locked")
        cleaned = super().clean()                                   # password check; raises on a wrong password
        user = self.get_user()
        if user is not None and not two_step.accept(user, self.cleaned_data.get("code")):
            lockout.record_failure(username, ip)                    # a wrong or missing code counts like a wrong password
            raise forms.ValidationError("Enter the 6-digit code from your authenticator app (or a recovery code) in the Two-step code box.", code="two_step")
        return cleaned
