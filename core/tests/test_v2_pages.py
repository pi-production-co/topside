"""Tests: Topside 2.0 step 2 (r386), the job page and customer page in the approved look."""
from django.test import SimpleTestCase
from django.urls import reverse

from .. import job_status as js
from ..models import Job, StageDefinition
from ..views import _initials
from .test_customer_glance import GlanceBase
from .test_job_page import PageBase


class StageSteps(PageBase):
    def test_each_stage_is_done_now_or_ahead(self):
        steps = js.stage_steps(self.job1)
        states = [s["state"] for s in steps]
        self.assertEqual(states.count("now"), 1)
        at = states.index("now")
        self.assertTrue(all(s == "done" for s in states[:at]))
        self.assertTrue(all(s == "ahead" for s in states[at + 1:]))
        self.assertEqual(steps[at]["label"], self.job1.stage.label)
        self.assertEqual(at + 1, js.stage_position(self.job1)[0])

    def test_a_lost_job_gets_no_strip(self):
        lost = StageDefinition.objects.filter(key="lost").first()
        if lost is None:
            self.skipTest("no lost stage in this setup")
        Job.objects.filter(pk=self.job1.pk).update(stage=lost)
        self.job1.refresh_from_db()
        self.assertEqual(js.stage_steps(self.job1), [])
        self.assertNotContains(self.page(), 'id="jo-steps"')

    def test_the_strip_names_this_stage_and_the_next(self):
        r = self.page()
        self.assertContains(r, 'id="jo-steps"')
        o = js.overview(self.job1)
        self.assertContains(r, f"<b>{self.job1.stage.label}</b> &middot; stage {o['stage_pos']} of {o['stage_count']}")
        if o["next_stage"]:
            self.assertContains(r, f"Next: {o['next_stage']}")
        self.assertNotContains(r, "Stage <b>")                    # the old stage meter is not shown twice


class MoneyCard(PageBase):
    def test_money_sits_beside_the_work_as_a_dark_card(self):
        Job.objects.filter(pk=self.job1.pk).update(contract_total_cents=1_000_000)
        html = self.page(self.boss).content.decode()
        self.assertIn('class="jo-card jo-money-card" id="jo-money"', html)
        side = html.index('<aside class="jo-side"')
        self.assertLess(side, html.index('id="jo-money"'))
        self.assertLess(html.index('id="jo-money"'), html.index("</aside>", side))
        self.assertIn("0% collected", html)

    def test_no_money_card_for_a_login_that_cannot_see_money(self):
        u = self.limited_user("view_job")
        self.assertNotContains(self.page(u), 'id="jo-money"')


class CustomerHeader(GlanceBase):
    def test_initials_badge(self):
        html = self.page()
        self.assertIn('<span class="cp-avatar" aria-hidden="true">', html)


class Initials(SimpleTestCase):
    def test_names(self):
        self.assertEqual(_initials("Pat Hayes"), "PH")
        self.assertEqual(_initials("Hayes Roofing & Sons LLC"), "HR")
        self.assertEqual(_initials("cher"), "C")
        self.assertEqual(_initials(""), "?")
        self.assertEqual(_initials("  - O'Neil"), "O")




class EverydayScreens(PageBase):
    """r387: My day and the other everyday screens in the v2 look."""
    def css(self):
        import pathlib
        return (pathlib.Path(__file__).parent.parent / "static" / "core" / "design.css").read_text(encoding="utf-8")

    def test_the_shared_rules_are_in_the_design_system(self):
        css = self.css()
        for rule in (".pb .pb-col, .sb .sb-scroll, .up .up-tile, .up .up-card, .fu .fu-card { border-radius: var(--ds-r-lg);",
                     ".pb .pb-card:hover { box-shadow: var(--ds-shadow-lift); }"):
            self.assertIn(rule, css)

    def test_my_day_has_the_dark_clock_and_still_renders(self):
        from django.template.loader import get_template
        src = get_template("core/my_day.html").template.source
        self.assertIn(".md .md-clock { background: var(--ds-rail);", src)
        self.client.force_login(self.boss)
        for name in ("myday", "pipeline_board", "schedule_board", "unpaid_invoices", "follow_ups"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
