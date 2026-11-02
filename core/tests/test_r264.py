"""Tests: stronger passwords (core/password_rules.py)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.urls import reverse

from .. import password_rules as pr
from ..models import Employee
from .common import DashboardBase


def bad(pw):
    try:
        validate_password(pw)
    except ValidationError as exc:
        return " ".join(exc.messages)
    return ""


class Rules(DashboardBase):
    def test_a_strong_password_passes(self):
        self.assertEqual(bad("Roofing-Crew42!"), "")
        self.assertEqual(bad("Tr0ub4dor&3xx"), "")

    def test_each_rule_is_enforced_with_a_plain_message(self):
        self.assertIn("at least 12", bad("Short1!"))
        self.assertIn("uppercase", bad("alllowercase1!x"))
        self.assertIn("number", bad("NoNumbersHere!!x"))
        self.assertIn("special character", bad("NoSpecialChar123"))
        both = bad("onlylowercaseletters")
        self.assertIn("uppercase letter, a number and a special", both)

    def test_exactly_twelve_is_enough_and_eleven_is_not(self):
        self.assertEqual(bad("Abcdefghij1!"), "")
        self.assertIn("at least 12", bad("Abcdefghi1!"))

    def test_generated_passwords_always_pass(self):
        for _ in range(200):
            self.assertEqual(bad(pr.generate()), "")
        self.assertGreaterEqual(len(pr.generate()), 12)

    def test_help_text_is_shown_on_the_change_password_page(self):
        r = self.client.get(reverse("admin:password_change"))
        self.assertContains(r, "at least 12 characters")


class Pages(DashboardBase):
    def test_changing_to_a_weak_password_is_refused_and_a_strong_one_accepted(self):
        url = reverse("admin:password_change")
        r = self.client.post(url, {"old_password": "pw", "new_password1": "weakpass", "new_password2": "weakpass"})
        self.assertEqual(r.status_code, 200)
        self.boss.refresh_from_db()
        self.assertTrue(self.boss.check_password("pw"))
        r = self.client.post(url, {"old_password": "pw", "new_password1": "Stronger-Pass42!", "new_password2": "Stronger-Pass42!"})
        self.assertEqual(r.status_code, 302)
        self.boss.refresh_from_db()
        self.assertTrue(self.boss.check_password("Stronger-Pass42!"))
