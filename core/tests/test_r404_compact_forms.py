"""Tests (r404): the Add prospect and Add job forms are compact like Add contact: fields two to a row, switches on their own rows."""
import re
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from .common import EstimateBase


def row_with(html, *names):
    """True when these fields are drawn in the same row of the form."""
    starts = [m.start() for m in re.finditer(r'<div class="([^"]*)"', html) if {"form-row", "field-row"} <= set(m.group(1).split())]   # Unfold's class order varies
    for a, b in zip(starts, starts[1:] + [len(html)]):
        if all(f'name="{n}"' in html[a:b] for n in names):
            return True
    return False


class CompactForms(EstimateBase):
    def test_add_prospect_pairs_fields(self):
        html = self.client.get(reverse("admin:core_prospect_add")).content.decode()
        self.assertTrue(row_with(html, "name", "source"))
        self.assertTrue(row_with(html, "phone", "email"))
        self.assertTrue(row_with(html, "status", "assigned_to"))
        self.assertFalse(row_with(html, "email_opt_out", "follow_up_on"))        # switches keep their own row

    def test_add_job_pairs_fields(self):
        html = self.client.get(reverse("admin:core_job_add")).content.decode()
        self.assertTrue(row_with(html, "primary_contact", "site"))
        self.assertTrue(row_with(html, "stage", "lead_source"))
        self.assertTrue(row_with(html, "sales_rep", "project_manager"))

    def test_shared_style_covers_all_three_forms(self):
        css = (Path(settings.BASE_DIR) / "core/static/core/design.css").read_text(encoding="utf-8")
        for model in ("contact", "prospect", "job"):
            self.assertIn(f".model-{model} .form-row.field-row:has(> .field-line + .field-line)", css)
