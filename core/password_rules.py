"""Stronger passwords (r264): at least 12 characters with an uppercase letter, a number and a special character.

Used by Django's password checks (settings AUTH_PASSWORD_VALIDATORS), so it applies everywhere a password is chosen: the change-password
page, the admin's set-password page and the new-login box on an employee. Passwords already chosen are not touched (they are only checked
when someone sets a new one).
"""
import re
import secrets
import string

from django.core.exceptions import ValidationError

MIN_LENGTH = 12
SPECIAL = string.punctuation


class ComplexityValidator:
    """One uppercase letter, one number and one special character (like ! ? # $ % & * - _ . @)."""

    def validate(self, password, user=None):
        problems = []
        if not re.search(r"[A-Z]", password):
            problems.append("an uppercase letter")
        if not re.search(r"[0-9]", password):
            problems.append("a number")
        if not any(c in SPECIAL for c in password):
            problems.append("a special character such as ! ? # $ % & * - _ . @")
        if problems:
            raise ValidationError("Your password also needs " + ", ".join(problems[:-1]) + (" and " if len(problems) > 1 else "") + problems[-1] + ".", code="password_too_simple")

    def get_help_text(self):
        return f"Your password must be at least {MIN_LENGTH} characters and include an uppercase letter, a number and a special character."


def generate(length=14):
    """A random password that meets every rule above, for a first sign-in the person must change anyway."""
    pools = [string.ascii_uppercase, string.digits, SPECIAL.replace("\\", "").replace("'", "").replace('"', ""), string.ascii_lowercase]
    chars = [secrets.choice(p) for p in pools]
    allowed = "".join(pools)
    chars += [secrets.choice(allowed) for _ in range(max(length, MIN_LENGTH) - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)
