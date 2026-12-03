"""Tests: the remaining pages in the v2 look (r391). Record lists get a title, and every page that names its own colors is on the design system."""
import pathlib
import re

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from .common import EstimateBase

CSS = pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css"
TEMPLATES = pathlib.Path(__file__).parent.parent / "templates" / "core"
OWN = {".jo", ".fu", ".cp", ".db", ".pb", ".sb", ".md", ".up"}       # the pages with their own bridge (_warm_theme.html, r382)


class ListTitles(EstimateBase):
    def test_a_list_has_a_title_and_an_add_button(self):
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"))
        self.assertContains(r, 'id="ds-list-head"')
        self.assertContains(r, "<h1>Schedule entries</h1>")
        self.assertContains(r, f'href="{reverse("admin:core_scheduleentry_add")}">+ Add schedule entry</a>')

    def test_invoices_keep_their_own_add_button_only(self):
        r = self.client.get(reverse("admin:core_invoice_changelist"))
        self.assertContains(r, "<h1>Invoices</h1>")
        self.assertNotContains(r, 'id="ds-list-add"')
        self.assertContains(r, 'id="add-invoice-button"')

    def test_no_add_button_without_permission_to_add(self):
        u = get_user_model().objects.create_user("lookonly", "l@x.com", "pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_scheduleentry", content_type__app_label="core"))
        self.client.force_login(u)
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "<h1>Schedule entries</h1>")
        self.assertNotContains(r, 'id="ds-list-add"')

    def test_pop_up_lists_have_no_title(self):
        r = self.client.get(reverse("admin:core_contact_changelist") + "?_popup=1")
        self.assertNotContains(r, 'id="ds-list-head"')


class EveryPageOnTheDesignSystem(EstimateBase):
    def test_every_page_that_names_its_own_colors_is_bridged(self):
        """Any page wrapper that sets three or more colors of its own must be in a bridge in design.css, or it keeps the old look."""
        css = CSS.read_text(encoding="utf-8")
        bridged = set(re.findall(r"\.[a-z][a-z0-9-]*", css[css.index("the custom form pages on the design system"):]))
        missing = []
        for f in sorted(TEMPLATES.glob("*.html")):
            for sel, body in re.findall(r"(?m)^\s*(\.[a-z][a-z0-9-]*)\s*\{([^}]*)\}", f.read_text(encoding="utf-8")):
                colors = [v for v in re.findall(r"--[a-z][a-z0-9-]*\s*:\s*([^;]+)", body) if re.search(r"#[0-9a-fA-F]{3,6}|var\(--color", v)]
                if len(colors) >= 3 and sel not in OWN and sel not in bridged and not (sel == ".on" and ".order-new" in bridged):
                    missing.append((f.name, sel))
        self.assertEqual(missing, [])

    def test_the_sign_in_page_and_texts_use_the_design_colors(self):
        login = (TEMPLATES / "login.html").read_text(encoding="utf-8")
        self.assertIn("var(--ds-focus, #7c3aed)", login)
        self.assertNotIn("#2563eb", (TEMPLATES / "texts.html").read_text(encoding="utf-8"))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 200)

    def test_a_sample_of_the_bridged_pages_still_opens(self):
        for name in ("schedule_hub", "stuck_jobs", "texts", "schedule_day", "crew_days", "payroll_hours", "search_page"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
