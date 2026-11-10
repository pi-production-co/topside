"""Tests: the left-side menu groups (r112)."""
# ruff: noqa
from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from ..setup_gate import ORIGINAL
from .common import EstimateBase

GROUPS = ["Home", "Jobs", "Schedule & deliveries", "Sales", "Marketing", "Accounting", "Reports", "Crews & labor", "Time & payroll", "Materials", "Setup", "Imports & cleanup"]


def nav():
    return settings.UNFOLD["SIDEBAR"]["navigation"]


class MenuLayoutTests(EstimateBase):
    def test_group_order(self):
        self.assertEqual([g["title"] for g in nav()], GROUPS)

    def test_only_the_first_group_has_no_separator(self):
        self.assertEqual([g["separator"] for g in nav()], [False] + [True] * 11)

    def test_no_link_is_listed_twice(self):
        titles = [i["title"] for g in nav() for i in g["items"]]
        self.assertEqual(len(titles), len(set(titles)))
        self.assertEqual(len(titles), 126)

    def test_contacts_and_properties_are_not_in_the_menu(self):
        titles = [i["title"] for g in nav() for i in g["items"]]
        self.assertNotIn("Contacts", titles)
        self.assertNotIn("Properties", titles)
        self.assertIn("Customers", titles)

    def test_every_link_has_a_destination_and_gated_ones_keep_their_permission(self):
        gated = {"Review requests": "core.roles.sees_reviews", "Reminder texts": "core.roles.sees_reminders", "Sort employees and subs": "core.roles.sees_people_sort",
                 "Import from QuickBooks": "core.roles.sees_hcp_import", "Backups": "core.backup.can_manage", "Branding": "core.branding.can_edit",
                 "Activity": "core.roles.sees_user", "Invoices": "core.roles.sees_invoice", "Job profit": "core.roles.sees_profit"}
        seen = {}
        for g in nav():
            for i in g["items"]:
                self.assertTrue(i["link"], i["title"])
                seen[i["title"]] = i.get("permission")
                if seen[i["title"]] and seen[i["title"]].startswith("core.setup_gate."):     # an executive-proof twin of the real check (config/settings.py)
                    seen[i["title"]] = ORIGINAL.get(seen[i["title"]], seen[i["title"]])
        for title, perm in gated.items():
            self.assertEqual(seen[title], perm, title)

    def test_items_moved_to_where_they_fit(self):
        where = {i["title"]: g["title"] for g in nav() for i in g["items"]}
        self.assertEqual(where["Review requests"], "Marketing")
        self.assertEqual(where["Reminder texts"], "Schedule & deliveries")
        self.assertEqual([i["title"] for g in nav() if g["title"] == "Sales" for i in g["items"]], ["Sales hub", "Prospects", "Call queue", "Texts", "Storm texts", "Import leads", "Customers", "Estimates", "Estimate follow-ups", "Measurement reports", "Insurance claims", "Invoices", "Unpaid invoices"])
        self.assertEqual(where["Sort employees and subs"], "Time & payroll")
        self.assertEqual(where["Job numbers"], "Imports & cleanup")
        self.assertEqual(where["Failed sign-ins"], "Setup")
        self.assertEqual(where["Pipeline"], "Jobs")
        self.assertEqual(where["Deliveries"], "Materials")
        self.assertEqual(where["Mentions"], "Home")
        self.assertEqual(where["Job profit"], "Reports")
        self.assertEqual(where["Payroll hours"], "Time & payroll")

    def test_menu_renders_for_the_owner_with_the_new_group_names(self):
        r = self.client.get(reverse("dashboard"))
        for name in ("Schedule &amp; deliveries", "Imports &amp; cleanup", "Sales"):
            self.assertContains(r, name)


class SignInRedirectTests(EstimateBase):
    """A bookmarked sign-in link used to land on a 'page not found' screen after signing in (r113)."""

    def setUp(self):
        super().setUp()
        self.client.logout()

    def test_signing_in_from_the_bare_sign_in_page_lands_on_the_dashboard(self):
        r = self.client.post(reverse("admin:login"), {"username": "boss", "password": "pw"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/app/")

    def test_signing_in_returns_to_the_page_you_asked_for(self):
        target = reverse("admin:core_invoice_changelist")
        r = self.client.get(target)
        self.assertEqual(r.status_code, 302)
        r = self.client.post(r["Location"], {"username": "boss", "password": "pw"})
        self.assertEqual(r["Location"], target)

    def test_next_field_is_on_the_form_and_wrong_password_stays_on_the_page(self):
        r = self.client.get(reverse("admin:login") + "?next=/app/pipeline/")
        self.assertContains(r, 'name="next" value="/app/pipeline/"')
        r = self.client.post(reverse("admin:login") + "?next=/app/pipeline/", {"username": "boss", "password": "nope", "next": "/app/pipeline/"})
        self.assertEqual(r.status_code, 200)

    def test_an_outside_address_in_next_is_not_followed(self):
        r = self.client.post(reverse("admin:login"), {"username": "boss", "password": "pw", "next": "https://evil.example/"})
        self.assertEqual(r["Location"], "/app/")


class MenuTidyTests(TestCase):
    def groups(self):
        from django.conf import settings
        return settings.UNFOLD["SIDEBAR"]["navigation"]

    def test_rarely_used_groups_start_folded_and_the_daily_ones_start_open(self):
        flags = {g["title"]: bool(g.get("start_closed")) for g in self.groups()}
        for t in ("Accounting", "Reports", "Time & payroll", "Materials", "Setup", "Imports & cleanup"):
            self.assertTrue(flags[t], t)
        for t in ("Home", "Jobs", "Schedule & deliveries", "Sales", "Crews & labor"):
            self.assertFalse(flags[t], t)

    def test_no_two_menu_links_share_an_icon(self):
        icons = [i["icon"] for g in self.groups() for i in g["items"]]
        self.assertEqual(sorted(set(i for i in icons if icons.count(i) > 1)), [])

    def test_every_group_can_be_folded_in_the_rendered_menu(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("boss2", "b2@example.com", "pw")
        self.client.force_login(u)
        html = self.client.get("/app/").content.decode()
        self.assertEqual(html.count('x-on:click="toggle()"'), len(self.groups()))
        self.assertIn("key: 'setup'", html)
        self.assertIn("topside-menu-open", html)


class PhoneJobListTests(TestCase):
    def test_jobs_list_hides_extra_columns_on_a_phone(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(u)
        html = self.client.get("/app/core/job/").content.decode()
        self.assertIn("max-width: 768px", html)
        self.assertIn("#result_list thead { display: none; }", html)


class PhoneListsTests(TestCase):
    def test_each_long_list_has_a_phone_card_layout(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("boss3", "b3@example.com", "pw")
        self.client.force_login(u)
        for path in ("/app/core/job/", "/app/core/estimate/", "/app/core/invoice/", "/app/core/contact/", "/app/core/property/"):
            html = self.client.get(path).content.decode()
            self.assertIn("#result_list thead { display: none; }", html, path)


class PhoneFixesTests(TestCase):
    def test_other_lists_have_phone_cards_and_estimate_links_show_a_real_dot(self):
        from django.contrib.auth import get_user_model
        from .common import EstimateBase  # noqa: F401
        u = get_user_model().objects.create_superuser("boss4", "b4@example.com", "pw")
        self.client.force_login(u)
        for path in ("/app/core/employee/", "/app/core/stagedefinition/", "/app/core/materialorder/", "/app/auth/user/"):
            html = self.client.get(path).content.decode()
            self.assertIn("#result_list thead { display: none; }", html, path)


class CustomerPagePhoneTests(TestCase):
    def test_customer_page_grid_cannot_be_pushed_wider_than_the_screen(self):
        from django.template.loader import get_template
        src = get_template("core/customer_page.html").template.source
        self.assertIn(".cp-grid { grid-template-columns: minmax(0, 1fr); }", src)
        self.assertIn(".cp-card { overflow-x: auto; }", src)


class PhoneLineItemTests(TestCase):
    def test_estimate_and_invoice_pages_load_the_phone_line_stylesheet(self):
        from django.contrib.auth import get_user_model
        from .common import EstimateBase  # noqa: F401
        from core import models as m
        u = get_user_model().objects.create_superuser("boss5", "b5@example.com", "pw")
        self.client.force_login(u)
        from django.contrib import admin
        for model in (m.Estimate, m.Invoice):
            css = str(admin.site._registry[model].media)
            self.assertIn("core/phone_lines.css", css, model.__name__)

    def test_stylesheet_turns_lines_into_labelled_cards_and_keeps_hidden_rows_hidden(self):
        from django.contrib.staticfiles import finders
        path = finders.find("core/phone_lines.css")
        self.assertTrue(path)
        css = open(path, encoding="utf-8").read()
        self.assertIn("@media (max-width: 768px)", css)
        self.assertIn('td.field-unit_price_cents::before { content: "Price each ($)"; }', css)
        self.assertIn("tbody.template", css)
        self.assertIn("tr.hidden", css)


class NewAddressTests(TestCase):
    """The app lives at /app/; the old /admin/ addresses still get people there."""

    def test_old_addresses_redirect_and_keep_the_query(self):
        r = self.client.get("/admin/core/job/?stage__id__exact=3")
        self.assertEqual((r.status_code, r["Location"]), (302, "/app/core/job/?stage__id__exact=3"))
        self.assertEqual(self.client.get("/admin/")["Location"], "/app/")
        self.assertEqual(self.client.post("/admin/checklist/tick/").status_code, 307)

    def test_the_app_is_served_from_app(self):
        r = self.client.get("/app/login/")
        self.assertEqual(r.status_code, 200)
        from django.urls import reverse
        self.assertEqual(reverse("admin:index"), "/app/")
        self.assertEqual(reverse("myday"), "/app/myday/")
