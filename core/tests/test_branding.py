"""Tests: branding."""
# ruff: noqa
from .common import (
    BrandSettings,
    CommandError,
    Contact,
    EstimateBase,
    Invoice,
    Job,
    LOCMEM,
    PNG,
    Payment,
    PipelineTestBase,
    REMINDER_DEFAULT,
    SimpleUploadedFile,
    TestCase,
    ValidationError,
    _BrandHelpers,
    _mail,
    app_icon,
    branding,
    call_command,
    est_mod,
    get_user_model,
    hcp,
    make_image,
    override_settings,
    reverse,
    shutil,
    stream,
    tempfile,
)


class BrandColorTests(TestCase):
    def test_presets_all_keep_white_text_readable(self):
        for name, color in branding.PRESETS:
            self.assertGreaterEqual(branding.contrast_with_white(color), branding.MIN_CONTRAST, name)
            branding.validate_brand_color(color)

    def test_stock_color_is_one_of_the_presets(self):
        self.assertIn(branding.STOCK_COLOR, [c for _, c in branding.PRESETS])

    def test_contrast_math(self):
        self.assertAlmostEqual(branding.contrast_with_white("#000000"), 21.0, places=1)
        self.assertAlmostEqual(branding.contrast_with_white("#ffffff"), 1.0, places=1)

    def test_validator_rejects_bad_and_too_light_colors(self):
        for bad in ["red", "#12", "#12345g", "7c3aed", "", None, "#7c3aed;}", "#ffeb3b", "#ffffff", "#a5d6a7"]:
            with self.assertRaises(ValidationError, msg=repr(bad)):
                branding.validate_brand_color(bad)
        for good in ["#7c3aed", "#7C3AED", "#000000", "#b91c1c"]:
            branding.validate_brand_color(good)

    def test_palette_is_eleven_valid_shades_with_the_chosen_color_at_600(self):
        for _, color in branding.PRESETS + [("custom", "#0b3d2e"), ("custom", "#8b1a1a")]:
            p = branding.palette(color)
            self.assertEqual(list(p), branding.WEIGHTS)
            self.assertEqual(p["600"], color.lower())
            for v in p.values():
                self.assertRegex(v, r"^#[0-9a-f]{6}$")
            lums = [branding._luminance(p[w]) for w in branding.WEIGHTS]
            self.assertEqual(lums, sorted(lums, reverse=True), f"{color}: shades should go light to dark")
            self.assertGreater(lums[0], 0.8)           # 50 is near white
            self.assertLess(lums[-1], 0.05)            # 950 is near black


class BrandSettingsTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.client.force_login(self.boss)

    def tearDown(self):
        self._ov.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        super().tearDown()

    def save_brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

    def png(self, name="logo.png"):
        return SimpleUploadedFile(name, PNG, content_type="image/png")

    def test_stock_defaults_before_anything_is_saved(self):
        self.assertFalse(BrandSettings.objects.exists())
        self.assertEqual((branding.site_title(), branding.site_icon(), branding.site_logo()), ("Topside", None, None))
        self.assertEqual(branding.primary_palette()["600"], branding.STOCK_COLOR)
        self.assertIn("brand/favicon.svg", branding.site_favicons()[0]["href"])
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "--color-primary-600: rgb(124, 58, 237)")

    def test_brand_color_reaches_every_page(self):
        self.save_brand(primary_color="#15803d")
        for name in ("admin:index", "customer_directory", "visit_list", "pipeline_board", "schedule_board"):
            page = self.client.get(reverse(name))
            self.assertContains(page, "--color-primary-600: rgb(21, 128, 61)", msg_prefix=name)
        self.assertNotContains(self.client.get(reverse("admin:index")), "--color-primary-600: rgb(124, 58, 237)")

    def test_company_name_in_title_and_sidebar(self):
        self.save_brand(company_name="Ridgeline Roofing")
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "Ridgeline Roofing")
        self.assertNotContains(page, "Topside")

    def test_uploaded_icon_and_logo_show_up(self):
        self.save_brand(icon=self.png("mark.png"))
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "/media/brand/mark")
        self.save_brand(logo=self.png("wide.png"), logo_dark=self.png("wide-dark.png"))
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "/media/brand/wide.png")
        self.assertContains(page, "/media/brand/wide-dark")                    # dark variant used when given
        both = branding.site_logo(None)
        self.assertEqual(set(both), {"light", "dark"})
        self.assertIn("wide-dark", both["dark"])
        self.assertNotIn("wide-dark", both["light"])

    def test_icon_alone_is_used_for_both_themes(self):
        self.save_brand(icon=self.png("mark.png"))
        icon = branding.site_icon(None)
        self.assertIsInstance(icon, str)                       # a single URL: Unfold uses it in light and dark
        self.assertIn("/media/brand/mark", icon)

    def test_uploaded_favicon_replaces_the_stock_one(self):
        self.save_brand(favicon=self.png("fav.png"))
        self.assertContains(self.client.get(reverse("admin:index")), "/media/brand/fav")

    def test_stock_favicon_is_drawn_in_the_brand_color(self):
        self.save_brand(primary_color="#b91c1c")
        r = self.client.get(reverse("brand_favicon"))
        self.assertEqual(r["Content-Type"], "image/svg+xml")
        self.assertIn(b'fill="#b91c1c"', r.content)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("brand_favicon")).status_code, 200)    # public

    def test_only_one_record_ever(self):
        BrandSettings(company_name="A").save()
        BrandSettings(company_name="B").save()
        self.assertEqual((BrandSettings.objects.count(), BrandSettings.objects.get().company_name), (1, "B"))

    def test_color_is_normalized_to_lowercase(self):
        self.assertEqual(self.save_brand(primary_color="#7C3AED").primary_color, "#7c3aed")

    def test_admin_list_opens_the_single_record_and_add_is_blocked(self):
        r = self.client.get(reverse("admin:core_brandsettings_changelist"))
        self.assertRedirects(r, reverse("admin:core_brandsettings_change", args=[1]), fetch_redirect_response=False)
        self.assertEqual(BrandSettings.objects.count(), 1)
        self.assertEqual(self.client.get(reverse("admin:core_brandsettings_add")).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:core_brandsettings_delete", args=[1]), {"post": "yes"}).status_code, 403)
        page = self.client.get(reverse("admin:core_brandsettings_change", args=[1]))
        self.assertContains(page, "Your shades")
        self.assertContains(page, 'class="bc-preset"', count=len(branding.PRESETS))

    def test_admin_form_saves_name_and_color(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "Ridgeline Roofing", "primary_color": "#1e40af", "estimate_valid_days": "30", "reminder_send_hour": "16", "task_reminder_hour": "7", "card_fee_pct": "0", "reminder_message": REMINDER_DEFAULT, "_save": "Save"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.company_name, b.primary_color), ("Ridgeline Roofing", "#1e40af"))

    def test_admin_form_saves_estimate_contact_details(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {
            "company_name": "Ridgeline Roofing", "primary_color": "#1e40af", "company_phone": "501-555-0101", "company_email": "hi@ridge.test",
            "company_address": "1 Main", "license_number": "L-1", "estimate_valid_days": "45", "reminder_send_hour": "16", "task_reminder_hour": "7", "card_fee_pct": "0", "reminder_message": REMINDER_DEFAULT, "estimate_terms": "Net 10.", "_save": "Save"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.company_phone, b.company_email, b.license_number, b.estimate_valid_days, b.estimate_terms), ("501-555-0101", "hi@ridge.test", "L-1", 45, "Net 10."))

    def test_admin_form_refuses_a_color_that_is_too_light(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "X", "primary_color": "#ffeb3b", "_save": "Save"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "too light for white button text")
        self.assertEqual(BrandSettings.objects.get().primary_color, "#7c3aed")

    def test_admin_form_uploads_then_clears_a_logo(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        url = reverse("admin:core_brandsettings_change", args=[1])
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "task_reminder_hour": "7", "card_fee_pct": "0", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        self.assertEqual(self.client.post(url, {**base, "logo": self.png()}).status_code, 302)
        b = BrandSettings.objects.get()
        self.assertTrue(b.logo and b.logo.storage.exists(b.logo.name))
        old = b.logo.name
        self.assertEqual(self.client.post(url, {**base, "logo-clear": "on"}).status_code, 302)
        b = BrandSettings.objects.get()
        self.assertFalse(b.logo)
        self.assertFalse(b.icon.storage.exists(old), "the cleared file should be deleted")

    def test_replacing_a_logo_deletes_the_old_file(self):
        b = self.save_brand(logo=self.png("one.png"))
        first = b.logo.name
        b = self.save_brand(logo=self.png("two.png"))
        self.assertNotEqual(first, b.logo.name)
        self.assertFalse(b.logo.storage.exists(first))
        self.assertTrue(b.logo.storage.exists(b.logo.name))

    def test_upload_checks(self):
        for bad in [SimpleUploadedFile("evil.exe", b"MZ"), SimpleUploadedFile("notes.txt", b"hi"),
                    SimpleUploadedFile("big.png", b"0" * (branding.MAX_UPLOAD_BYTES + 1)),
                    SimpleUploadedFile("x.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
                    SimpleUploadedFile("y.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>')]:
            with self.assertRaises(ValidationError, msg=bad.name):
                branding.validate_logo(bad)
        branding.validate_logo(SimpleUploadedFile("ok.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="4"/></svg>'))
        branding.validate_logo(self.png())
        with self.assertRaises(ValidationError):
            branding.validate_favicon(SimpleUploadedFile("f.jpg", b"x"))
        branding.validate_favicon(SimpleUploadedFile("f.ico", b"x"))

    def test_sidebar_link_and_page_are_for_people_who_can_edit_branding(self):
        self.assertContains(self.client.get(reverse("admin:index")), reverse("admin:core_brandsettings_changelist"))
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        self.client.force_login(clerk)
        self.assertNotContains(self.client.get(reverse("admin:index")), reverse("admin:core_brandsettings_changelist"))
        self.assertEqual(self.client.get(reverse("admin:core_brandsettings_change", args=[1])).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "Hacked", "primary_color": "#000000"}).status_code, 403)

    def test_custom_pages_use_the_brand_color_not_a_hardcoded_one(self):
        import pathlib
        folder = pathlib.Path(__file__).parent.parent / "templates" / "core"
        for name in ("customer_page.html", "job_overview.html", "_warm_theme.html", "dashboard.html", "_tree_styles.html", "pipeline_board.html", "schedule_board.html", "_board_toast.html"):
            text = (folder / name).read_text()
            self.assertIn("var(--color-primary-", text, name)
            for line in text.splitlines():
                if "--accent:" in line or "--today-line:" in line:
                    self.assertIn("var(--color-primary-", line, f"{name}: {line.strip()[:60]}")

    def test_company_name_is_escaped(self):
        self.save_brand(company_name="<b>Hi</b> & Sons")
        page = self.client.get(reverse("admin:index"))
        self.assertNotContains(page, "<b>Hi</b>")


class TopsideNameTests(EstimateBase):
    def test_the_stock_app_name_never_appears_on_customer_paperwork(self):
        b = BrandSettings.objects.get(pk=1)
        b.company_name = "Topside"
        b.save()
        r = self.page()
        self.assertNotContains(r, "Topside")
        doc = r.context["doc"]
        self.assertEqual(doc["company"], "")
        self.assertEqual(est_mod.default_subject(doc), "Your roof estimate")
        self.assertTrue(est_mod.default_message(doc).endswith("Thank you."))
        with override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test"):
            self.client.post(reverse("estimate_email", args=[self.est.pk]), {"to": "pat@example.com", "subject": "", "message": "Hi"})
            m = _mail.outbox[0]
            self.assertEqual(m.from_email, "crm@acme.test")
            self.assertNotIn("Topside", m.subject + m.body + m.alternatives[0].content)

    def test_the_old_name_counts_as_the_stock_name_too(self):
        self.assertTrue(branding.is_stock_name("Roofing CRM"))
        self.assertTrue(branding.is_stock_name("  topside ".title().strip()))
        self.assertTrue(branding.is_stock_name(""))
        self.assertFalse(branding.is_stock_name("Acme Roofing"))


class SignInBrandingTests(_BrandHelpers):
    def setUp(self):
        super().setUp()
        self.anon = self.client_class()
        self.login = reverse("admin:login")

    def page(self):
        r = self.anon.get(self.login)
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_stock_sign_in_page_still_works_and_has_no_return_to_site_link(self):
        html = self.page()
        self.assertIn("Welcome back to", html)
        self.assertIn("Topside", html)
        self.assertNotIn("Return to site", html)
        self.assertNotIn("login-logo", html)
        r = self.anon.post(self.login, {"username": "boss", "password": "pw"})
        self.assertEqual(r.status_code, 302)

    def test_company_logo_headline_and_note_appear(self):
        self.save_brand(company_name="Ridge Roofing", login_headline="Crew sign-in", login_note="Forgot your password? Call 501-555-0101.",
                        logo=self.png("wide.png"), logo_dark=self.png("wide-dark.png"))
        html = self.page()
        self.assertIn("/media/brand/wide.png", html)
        self.assertIn("/media/brand/wide-dark", html)
        self.assertIn("Crew sign-in", html)
        self.assertNotIn("Welcome back to", html)
        self.assertIn("Forgot your password? Call 501-555-0101.", html)

    def test_icon_is_used_when_there_is_no_wide_logo(self):
        self.save_brand(icon=self.png("mark.png"))
        html = self.page()
        self.assertIn("/media/brand/mark", html)
        self.assertIn("Welcome back to", html)

    def test_text_is_escaped(self):
        self.save_brand(login_headline="<script>alert(1)</script>", login_note="<b>hi</b>")
        html = self.page()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<b>hi</b>", html)
        self.assertIn("&lt;b&gt;hi&lt;/b&gt;", html)

    def test_photo_beside_the_form_only_when_uploaded(self):
        self.assertNotIn("background-image", self.page())
        self.save_brand(login_image=SimpleUploadedFile("crew.jpg", PNG, content_type="image/jpeg"))
        self.assertIn("/media/brand/crew", self.page())
        self.assertEqual(self.anon.get("/media/brand/" + BrandSettings.objects.get().login_image.name.split("/")[-1]).status_code, 200)   # public: shown before sign-in

    def test_password_pages_and_other_screens_are_not_broken(self):
        self.save_brand(login_note="x")
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_pages_advertise_the_app_to_phones(self):
        self.save_brand(company_name="Ridge Roofing")
        for html in (self.page(), self.client.get(reverse("admin:index")).content.decode()):
            self.assertIn('rel="manifest"', html)
            self.assertIn("/manifest.webmanifest?v=", html)
            self.assertIn('rel="apple-touch-icon"', html)
            self.assertIn("/brand/app-icon-180.png?v=", html)

    def test_branding_form_saves_the_new_fields_and_checks_the_photo(self):
        url = reverse("admin:core_brandsettings_change", args=[1])
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "task_reminder_hour": "7", "card_fee_pct": "0", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        r = self.client.post(url, {**base, "login_headline": "Hello crew", "login_note": "Call the office", "app_name": "Ridge CRM"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.login_headline, b.login_note, b.app_name), ("Hello crew", "Call the office", "Ridge CRM"))
        r = self.client.post(url, {**base, "login_image": SimpleUploadedFile("x.gif", PNG, content_type="image/gif")})
        self.assertContains(r, "must be a JPG, PNG or WebP")
        big = SimpleUploadedFile("big.jpg", b"0" * (branding.LOGIN_IMAGE_MAX_BYTES + 1), content_type="image/jpeg")
        self.assertContains(self.client.post(url, {**base, "login_image": big}), "too large")
        self.assertContains(self.client.get(url), "Sign-in page and phone app name")

    def test_replaced_photo_is_cleaned_up(self):
        import os
        self.save_brand(login_image=SimpleUploadedFile("a.jpg", PNG, content_type="image/jpeg"))
        first = BrandSettings.objects.get().login_image.path
        self.assertTrue(os.path.exists(first))
        self.save_brand(login_image=SimpleUploadedFile("b.jpg", PNG, content_type="image/jpeg"))
        self.assertFalse(os.path.exists(first))


class AppIconTests(_BrandHelpers):
    def setUp(self):
        super().setUp()
        self.anon = self.client_class()

    def test_names(self):
        b = BrandSettings(company_name="Ridge Roofing and Exteriors")
        self.assertEqual((app_icon.app_name(b), app_icon.short_name(b)), ("Ridge Roofing and Exteriors", "Ridge Roofin"))
        b.app_name = "Ridge CRM"
        self.assertEqual((app_icon.app_name(b), app_icon.short_name(b)), ("Ridge CRM", "Ridge CRM"))
        self.assertEqual(app_icon.app_name(BrandSettings()), "Topside")

    def test_manifest_is_public_and_correct(self):
        self.save_brand(company_name="Ridge Roofing", primary_color="#1e40af", app_name="Ridge CRM")
        r = self.anon.get(reverse("app_manifest"))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/manifest+json"))
        data = r.json()
        self.assertEqual((data["name"], data["short_name"], data["theme_color"], data["display"], data["start_url"]), ("Ridge CRM", "Ridge CRM", "#1e40af", "standalone", "/app/"))
        self.assertEqual([i["sizes"] for i in data["icons"]], ["192x192", "512x512"])
        for icon in data["icons"]:
            self.assertEqual(self.anon.get(icon["src"]).status_code, 200)

    def test_icons_are_real_pngs_of_the_right_size(self):
        from io import BytesIO

        from PIL import Image
        for size in app_icon.SIZES:
            r = self.anon.get(reverse("app_icon", args=[size]))
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
            img = Image.open(BytesIO(r.content))
            self.assertEqual((img.format, img.size), ("PNG", (size, size)))
        self.assertEqual(self.anon.get("/brand/app-icon-100.png").status_code, 404)

    def test_stock_icon_uses_the_brand_color_and_follows_changes(self):
        from io import BytesIO

        from PIL import Image
        self.save_brand(primary_color="#b91c1c")
        img = Image.open(BytesIO(self.anon.get(reverse("app_icon", args=[192])).content)).convert("RGB")
        self.assertEqual(img.getpixel((2, 2)), (185, 28, 28))
        self.assertTrue(any(img.getpixel((x, 96)) == (255, 255, 255) or img.getpixel((x, 96))[0] > 240 for x in range(192)))      # the white roof is drawn

    def test_uploaded_icon_is_used_but_svg_and_broken_files_fall_back(self):
        from io import BytesIO

        from PIL import Image

        def corner():
            return Image.open(BytesIO(self.anon.get(reverse("app_icon", args=[192])).content)).convert("RGB").getpixel((2, 2))
        self.save_brand(primary_color="#b91c1c", icon=SimpleUploadedFile("mark.png", make_image(size=(64, 64), fmt="PNG", color=(10, 20, 200)), content_type="image/png"))
        self.assertEqual(corner(), (255, 255, 255))                   # their icon, centered on white
        self.save_brand(icon=SimpleUploadedFile("mark.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml"))
        self.assertEqual(corner(), (185, 28, 28))                     # SVG can't be resized here: stock icon in brand color
        self.save_brand(icon=SimpleUploadedFile("broken.png", b"not a picture", content_type="image/png"))
        self.assertEqual(corner(), (185, 28, 28))


class DemoPackageTests(TestCase):
    """The fictional Housecall Pro files used to demo the importer, and the guarded reset for the demo copy."""

    def setUp(self):
        call_command("seed_stages", verbosity=0)

    def loaded(self):
        from core.demo import hcp as demo_hcp
        custs, jobs = demo_hcp.build()
        imp = hcp.build_import(None, stream(demo_hcp.to_csv(demo_hcp.CUST_COLS, custs)), stream(demo_hcp.to_csv(demo_hcp.JOB_COLS, jobs)))
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        return imp

    def test_files_are_fictional_and_stable(self):
        from core.demo import hcp as demo_hcp
        a, b = demo_hcp.build(), demo_hcp.build()
        self.assertEqual(a, b)
        text = demo_hcp.to_csv(demo_hcp.JOB_COLS, a[1]) + demo_hcp.to_csv(demo_hcp.CUST_COLS, a[0])
        self.assertNotIn("@gmail", text)
        for row in a[0]:
            self.assertTrue(row["Email"] == "" or row["Email"].endswith("example.com") or "@" not in row["Email"] or row["Email"].split("@")[-1].startswith("example"), row["Email"])

    def test_quirks_come_through_the_importer(self):
        imp = self.loaded()
        self.assertEqual(imp.status, "done", imp.message)
        # multi-day job: one job, $11,850 once, extra days at $0
        job = Job.objects.get(hcp_id="29000410-1")
        self.assertEqual(job.contract_total_cents, 1185000)
        self.assertFalse(Job.objects.filter(hcp_id__in=["29000410-2", "29000410-3"]).exists())
        # entry slip counted once
        self.assertEqual(Job.objects.get(hcp_id="29000430-1").contract_total_cents, 480000)
        # repeat service: main job plus four separate $179 jobs
        self.assertEqual(Job.objects.get(hcp_id="29000450-1").contract_total_cents, 480000)
        self.assertEqual(Job.objects.filter(hcp_id__startswith="29000450-", contract_total_cents=17900).count(), 4)
        # long commercial job: twelve days, one price
        big = Job.objects.get(hcp_id="29000500-1")
        self.assertEqual(big.contract_total_cents, 14200000)
        self.assertEqual(big.schedule_entries.count(), 12)
        self.assertEqual(Job.objects.get(hcp_id="29000103").job_number, "29000103")

    def test_running_twice_changes_nothing(self):
        self.loaded()
        n = (Job.objects.count(), Contact.objects.count())
        self.loaded()
        self.assertEqual((Job.objects.count(), Contact.objects.count()), n)

    def test_reset_refuses_when_not_a_demo(self):
        self.loaded()
        n = Job.objects.count()
        with override_settings(DEMO_MODE=False), self.assertRaises(CommandError):
            call_command("demo_reset", verbosity=0)
        self.assertEqual(Job.objects.count(), n)

    def test_demo_reload_adds_invoices_and_payments(self):
        from core.models import Invoice, Payment
        with override_settings(DEMO_MODE=True):
            call_command("demo_reset", "--load", verbosity=0)
        self.assertGreater(Invoice.objects.count(), 20)
        job = Job.objects.get(hcp_id="29000410-1")
        self.assertEqual(job.invoices.count(), 1)
        self.assertEqual(job.cost_summary()["collected_cents"], 1185000)
        self.assertTrue(Payment.objects.exists())
        self.assertFalse(Job.objects.filter(stage__key="paid", invoices__isnull=True, contract_total_cents__gt=0).exists())
        n = Invoice.objects.count()
        from core.demo import seed as demo_seed
        self.assertEqual(demo_seed.add_invoices(), 0)           # asking again adds nothing
        self.assertEqual(Invoice.objects.count(), n)

    def test_reset_in_demo_mode_reloads(self):
        self.loaded()
        with override_settings(DEMO_MODE=True):
            call_command("demo_reset", "--load", verbosity=0)
            n = Job.objects.count()                      # the reload adds a few jobs that only have estimates
            self.assertGreater(n, 64)
            call_command("demo_reset", "--load", verbosity=0)
        self.assertEqual(Job.objects.count(), n)

    def test_badge_only_in_demo_mode(self):
        from core import branding
        self.assertIsNone(branding.environment_badge())
        with override_settings(DEMO_MODE=True):
            self.assertEqual(branding.environment_badge()[1], "warning")

    def test_admin_shows_badge_in_demo_mode(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("demoboss", "d@example.com", "pw-for-test-1")
        self.client.force_login(u)
        with override_settings(DEMO_MODE=True):
            html = self.client.get("/app/").content.decode()
        self.assertIn("DEMO - fictional data", html)
        self.assertNotIn("DEMO - fictional data", self.client.get("/app/").content.decode())


class LandingPageTests(TestCase):
    def test_root_shows_sign_in_without_login(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sign in")
        self.assertContains(r, "/app/")
        self.assertNotContains(r, "fictional")

    def test_demo_copy_says_so(self):
        with override_settings(DEMO_MODE=True):
            self.assertContains(self.client.get("/"), "fictional")


class LegalPagesTests(TestCase):
    """r100: public privacy policy and terms of use (Intuit's app setup asks for both addresses)."""
    def test_pages_are_public_and_name_the_company(self):
        from ..models import BrandSettings
        b = BrandSettings.load() if hasattr(BrandSettings, "load") else BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_name, b.company_email, b.company_phone = "Acme Roofing", "office@acme.test", "501-555-0100"
        b.save()
        for url, title in (("/privacy/", "Privacy policy"), ("/terms/", "Terms of use")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, title)
            self.assertContains(r, "Acme Roofing")
            self.assertContains(r, "office@acme.test")
        self.assertContains(self.client.get("/privacy/"), "Connecting to QuickBooks")
        self.assertContains(self.client.get("/terms/"), "Who may use it")

    def test_landing_page_links_to_them(self):
        r = self.client.get("/")
        self.assertContains(r, 'href="/privacy/"')
        self.assertContains(r, 'href="/terms/"')

    def test_pages_work_without_company_contact_details(self):
        r = self.client.get("/privacy/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "mailto:")
