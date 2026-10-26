"""Tests: the Topside logo as the stock favicon, home-screen icon, landing mark and 'Powered by' line."""
# ruff: noqa
from io import BytesIO

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from core import app_icon, branding
from core.models import BrandSettings


class TopsideLogoTests(TestCase):
    def brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

    # -- favicon ---------------------------------------------------------
    def test_stock_favicon_is_the_navy_and_orange_ridgeline(self):
        r = self.client.get(reverse("brand_favicon"))
        self.assertEqual(r["Content-Type"], "image/svg+xml")
        self.assertIn(b'fill="#12263F"', r.content)
        self.assertIn(b"#FF8A4C", r.content)

    def test_a_chosen_brand_color_keeps_the_mark_but_uses_that_color(self):
        self.brand(primary_color="#b91c1c")
        r = self.client.get(reverse("brand_favicon"))
        self.assertIn(b'fill="#b91c1c"', r.content)
        self.assertNotIn(b"#FF8A4C", r.content)
        self.assertNotIn(b"#12263F", r.content)

    # -- home-screen icon ------------------------------------------------
    def test_stock_app_icon_is_navy_with_an_orange_chevron(self):
        data = app_icon.png(BrandSettings(), 192)
        img = Image.open(BytesIO(data)).convert("RGB")
        self.assertEqual(img.getpixel((2, 2)), (18, 38, 63))
        orange = [p for p in img.getdata() if abs(p[0] - 255) < 12 and abs(p[1] - 138) < 18 and abs(p[2] - 76) < 18]
        self.assertGreater(len(orange), 200)

    def test_custom_color_app_icon_has_white_and_softer_white_chevrons(self):
        data = app_icon.png(BrandSettings(primary_color="#b91c1c"), 192)
        img = Image.open(BytesIO(data)).convert("RGB")
        self.assertEqual(img.getpixel((2, 2)), (185, 28, 28))
        whites = [p for p in img.getdata() if p == (255, 255, 255)]
        self.assertGreater(len(whites), 200)

    # -- landing page ----------------------------------------------------
    def test_stock_landing_page_shows_the_topside_lockup_and_no_powered_by(self):
        r = self.client.get("/")
        self.assertContains(r, "core/brand/topside-lockup-color.svg")
        self.assertContains(r, "core/brand/topside-lockup-reversed.svg")
        self.assertNotContains(r, "Powered by")

    def test_company_landing_page_keeps_its_own_name_and_adds_powered_by(self):
        self.brand(company_name="Ridge Roofing")
        r = self.client.get("/")
        self.assertContains(r, "<h1>Ridge Roofing</h1>", html=True)
        self.assertContains(r, "Powered by")
        self.assertContains(r, "core/brand/topside-mark-color.svg")
        self.assertNotContains(r, "topside-lockup-color.svg")

    # -- sign-in page ----------------------------------------------------
    def test_sign_in_page_says_powered_by_only_when_the_company_has_its_own_name(self):
        r = self.client.get(reverse("admin:login"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Powered by")
        self.brand(company_name="Ridge Roofing")
        r = self.client.get(reverse("admin:login"))
        self.assertContains(r, "Powered by")
        self.assertContains(r, "core/brand/topside-mark-color.svg")

    # -- files -----------------------------------------------------------
    def test_the_brand_files_exist(self):
        for name in ("topside-mark-color.svg", "topside-mark-reversed.svg", "topside-lockup-color.svg", "topside-lockup-reversed.svg"):
            self.assertIsNotNone(finders.find(f"core/brand/{name}"), name)
