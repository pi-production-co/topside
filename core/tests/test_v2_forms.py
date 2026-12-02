"""Tests: forms in the v2 look (r389). A page title on every record edit form, and the custom form pages on the design system."""
import pathlib
import re

from django.urls import reverse

from .common import EstimateBase

CSS = pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css"
TEMPLATES = pathlib.Path(__file__).parent.parent / "templates" / "core"


class RecordFormTitle(EstimateBase):
    def test_an_add_form_has_a_title_and_a_link_to_its_list(self):
        r = self.client.get(reverse("admin:core_contact_add"))
        self.assertContains(r, 'id="ds-form-head"')
        self.assertContains(r, "<h1>Add contact</h1>", html=False)
        self.assertContains(r, f'<a href="{reverse("admin:core_contact_changelist")}">Contacts</a>')

    def test_an_edit_form_is_titled_with_the_record_name(self):
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertContains(r, "<h1>Pat Customer</h1>")

    def test_paper_forms_and_pop_ups_keep_their_own_heading(self):
        r = self.client.get(reverse("admin:core_estimate_change", args=[self.est.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="ds-form-head"')
        r = self.client.get(reverse("admin:core_contact_add") + "?_popup=1")
        self.assertNotContains(r, 'id="ds-form-head"')

    def test_the_visit_form_still_opens(self):
        r = self.client.get(reverse("admin:core_scheduleentry_add"))
        self.assertContains(r, "<h1>Add schedule entry</h1>")


class FormStyles(EstimateBase):
    def css(self):
        return CSS.read_text(encoding="utf-8")

    def test_record_form_rules_are_in_the_design_system(self):
        css = self.css()
        for rule in ("#content form fieldset.module .form-rows { border-color: var(--ds-line); border-radius: var(--ds-r-lg);",
                     "#content form .field-line { border-bottom-style: solid;",
                     '#submit-row button[name="_save"] { background: var(--ds-primary);',
                     '#content input[type="checkbox"], #content input[type="radio"] { accent-color: var(--ds-primary); }'):
            self.assertIn(rule, css)

    def test_every_custom_form_page_that_names_its_own_colors_is_bridged(self):
        """A page with a form whose wrapper sets three or more colors of its own must be in the bridge, or it keeps the old look."""
        css = self.css()
        bridge = css[css.index("the custom form pages on the design system"):]
        bridged = set(re.findall(r"\.[a-z][a-z0-9-]*", bridge))
        already = {".jo", ".fu", ".cp", ".db", ".pb", ".sb", ".md", ".up"}
        missing = []
        for f in sorted(TEMPLATES.glob("*.html")):
            s = f.read_text(encoding="utf-8")
            if 'method="post"' not in s:
                continue
            for sel, body in re.findall(r"(?m)^\s*(\.[a-z][a-z0-9-]*)\s*\{([^}]*)\}", s):
                colors = [v for v in re.findall(r"--[a-z][a-z0-9-]*\s*:\s*([^;]+)", body) if re.search(r"#[0-9a-fA-F]{3,6}|var\(--color", v)]
                if len(colors) >= 3 and sel not in already and sel not in bridged and not (sel == ".on" and ".order-new" in bridged):
                    missing.append((f.name, sel))
        self.assertEqual(missing, [])

    def test_the_old_hard_coded_blue_is_gone_from_the_form_buttons(self):
        for name in ("marketing_home", "marketing_post", "marketing_settings", "text_thread", "_invoice_list_top", "_job_invoice_add"):
            self.assertNotIn("#2563eb", (TEMPLATES / f"{name}.html").read_text(encoding="utf-8"), name)

    def test_a_sample_of_custom_form_pages_still_opens(self):
        for name in ("marketing_settings", "two_step", "tasks", "call_settings", "merge_customers"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
