"""Tests: the dashboard's summary, section tabs and Needs attention items (r376), and the look the three pages share."""
# ruff: noqa
from datetime import timedelta
from unittest import mock

from django.template.loader import get_template
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from .common import DashboardBase


class Summary(DashboardBase):
    def test_owner_sees_every_part(self):
        self.client.force_login(self.boss)
        html = self.client.get(reverse("dashboard")).content.decode()
        for part in ('id="db-summary"', 'id="db-sum-visits"', 'id="db-sum-crews"', 'id="db-sum-jobs"', 'id="db-sum-money"', 'id="db-today-count"', 'id="db-week-count"'):
            self.assertIn(part, html)
        self.assertIn('<a href="#db-root" class="on" aria-current="page" data-tab="overview">Overview</a>', html)
        self.assertIn('href="#db-money">Money</a>', html)

    def test_a_limited_login_gets_only_its_parts_and_tabs(self):
        self.limited_user("view_scheduleentry")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="db-sum-visits"', html)
        for hidden in ('id="db-sum-money"', 'id="db-sum-jobs"', 'href="#db-money"', 'href="#db-results"', 'href="#db-activity-h"'):
            self.assertNotIn(hidden, html)


class Attention(DashboardBase):
    def test_each_item_is_tagged_and_has_its_own_open_button(self):
        needs = [{"key": "overdue", "level": "bad", "count": 2, "text": "invoices are past due", "url": "/x/", "names": ""},
                 {"key": "stale", "level": "warn", "count": 4, "text": "jobs have sat in the same stage", "url": "/y/", "names": "Hayes, Lee"}]
        self.client.force_login(self.boss)
        with mock.patch("core.attention.build_attention", return_value=needs):
            html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('<span class="db-tag bad">Blocker</span>', html)
        self.assertIn('<span class="db-tag warn">Check</span>', html)
        self.assertIn('<a class="db-btn" href="/x/" aria-label="Open: 2 invoices are past due">Open</a>', html)
        self.assertIn('<p class="db-att-ctx">Hayes, Lee</p>', html)
        self.assertIn('<span class="db-count">2</span>', html)


class SharedLook(SimpleTestCase):
    def test_the_three_pages_share_one_stylesheet(self):
        for name in ("core/job_overview.html", "core/customer_page.html", "core/dashboard.html"):
            self.assertIn('{% include "core/_warm_theme.html" %}', get_template(name).template.source, name)


class DesignSystem(DashboardBase):
    """r379: one stylesheet for the whole app, loaded on every page, with the type and tokens the pages build on."""
    def test_loaded_on_every_page_before_the_small_fixes(self):
        self.client.force_login(self.boss)
        for url in (reverse("dashboard"), reverse("admin:core_job_changelist")):
            html = self.client.get(url).content.decode()
            self.assertIn("core/design.css", html, url)
            self.assertLess(html.index("core/design.css"), html.index("core/admin_fixes.css"), url)

    def test_tokens_type_and_the_brand_color(self):
        import pathlib
        css = (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")
        for token in ("--ds-surface", "--ds-text", "--ds-muted", "--ds-primary", "--ds-fs-base", "--ds-r-lg", "--ds-4"):
            self.assertIn(token + ":", css)
        self.assertIn('"cv11", "ss01"', css)                                  # Inter's softer alternates, everywhere
        self.assertIn("var(--color-primary-700", css)                          # main buttons follow the company's brand color
        self.assertIn(".dark {", css)


class Sidebar(DashboardBase):
    """r380: the sidebar on the design system: quiet group names, thin muted icons, the current page as a soft tint, a quiet Create new."""
    def test_the_sidebar_rules_are_in_the_design_system(self):
        import pathlib
        css = (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")
        for rule in ("#nav-sidebar-apps h2, .dark #nav-sidebar-apps h2 {", "#nav-sidebar-apps ol a.active, .dark #nav-sidebar-apps ol a.active {", "#create-new > button {", "'wght' 300"):
            self.assertIn(rule, css)

    def test_the_markup_it_styles_is_still_there(self):
        self.client.force_login(self.boss)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="nav-sidebar-apps"', html)
        self.assertIn('id="create-new"', html)


class ListsAndForms(DashboardBase):
    """r381: record lists and edit forms on the design system, and the edit form's tab row no longer pushes the page wider."""
    def css(self):
        import pathlib
        return (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")

    def test_the_rules_are_in_the_design_system(self):
        css = self.css()
        for rule in ("table.result-list thead th {", "table.result-list tbody tr:hover > td", "#content fieldset.module > h2 {",
                     "#tabs-wrapper nav { min-width: 0; max-width: 100%; overflow-x: auto;", "#tabs-wrapper nav > a.active {", "#submit-row .backdrop-blur-xs {"):
            self.assertIn(rule, css)

    def test_the_markup_they_style_is_still_there(self):
        self.client.force_login(self.boss)
        listing = self.client.get(reverse("admin:core_job_changelist")).content.decode()
        self.assertIn('result-list', listing)
        self.assertIn('id="changelist"', listing)
        self.assertIn('id="searchbar"', listing)
        form = self.client.get(reverse("admin:core_job_change", args=[self.job("lead").pk]) + "?edit=1").content.decode()
        for part in ('id="tabs-wrapper"', 'id="submit-row"', 'fieldset class="module'):
            self.assertIn(part, form)


class CustomPagesBatch1(DashboardBase):
    """r382: the shared tab strip and the first five custom pages on the design system, without rewriting the pages."""
    PAGES = (("pipeline_board", "pb"), ("schedule_board", "sb"), ("myday", "md"), ("unpaid_invoices", "up"), ("follow_ups", "fu"))

    def test_each_page_still_has_the_root_the_design_system_points_at(self):
        self.client.force_login(self.boss)
        for name, root in self.PAGES:
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn(f'class="{root}', html, name)

    def test_their_colors_and_the_tab_strip_follow_the_design_system(self):
        import pathlib
        css = (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")
        self.assertIn("html :is(.pb, .sb, .md, .up) {", css)
        self.assertIn("html.dark :is(.pb, .sb, .md, .up) {", css)
        self.assertIn("nav.ts a.on { color: var(--ds-text) !important;", css)
        self.assertNotIn("--t-retail", css.split("custom pages on the design system, batch 1")[1])          # job-type colors are data: left alone


class TopsideTwo(DashboardBase):
    """r385: Topside 2.0, the approved mockups: cool grays, white cards, a dark graphite sidebar, and the dashboard's new layout."""
    def css(self):
        import pathlib
        return (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")

    def test_the_dark_rail_and_the_new_tokens(self):
        css = self.css()
        for rule in ("--ds-rail: #0c111b;", "--ds-surface: #ffffff;", "--ds-r-lg: 14px;",
                     "#nav-sidebar-inner, .dark #nav-sidebar-inner { background: var(--ds-rail);"):
            self.assertIn(rule, css)

    def test_cool_grays(self):
        from django.conf import settings
        base = settings.UNFOLD["COLORS"]["base"]
        self.assertTrue(all(v.endswith((" 260)", " 262)", " 264)", " 265)", " 266)")) for v in base.values()), base)

    def test_dashboard_layout(self):
        needs = [{"key": "overdue", "level": "bad", "count": 2, "text": "invoices are past due", "url": "/x/", "names": ""}]
        self.client.force_login(self.boss)
        with mock.patch("core.attention.build_attention", return_value=needs):
            html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('class="db-split two" id="db-now"', html)
        self.assertIn('class="db-hero-side"', html)
        # Needs attention and today's visits come first, then the side column with the pipeline, then the results
        self.assertLess(html.index('id="db-need"'), html.index('id="db-today"'))
        self.assertLess(html.index('id="db-today"'), html.index('class="db-col side"'))
        self.assertLess(html.index('class="db-col side"'), html.index('id="db-pipeline"'))
        if 'id="db-results"' in html:
            self.assertLess(html.index('id="db-pipeline"'), html.index('id="db-results"'))

    def test_a_schedule_only_login_gets_one_column(self):
        self.limited_user("view_scheduleentry")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="db-today"', html)
        self.assertNotIn('class="db-col side"', html)
