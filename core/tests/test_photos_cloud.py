"""Tests: photos cloud."""
# ruff: noqa
from .common import (
    BrandSettings,
    CloudBase,
    Employee,
    FakeCloudStorage,
    FlakyCloudStorage,
    JobFile,
    MyDayBase,
    PhotoBase,
    ScheduleEntry,
    SimpleUploadedFile,
    StringIO,
    TestCase,
    _ContentFile,
    _Path,
    _io,
    _shutil,
    _subprocess,
    _sys,
    _tempfile,
    _zipfile,
    bk,
    call_command,
    cl,
    cloud_settings,
    get_user_model,
    make_image,
    mock,
    override_settings,
    ph,
    reverse,
    settings,
    timedelta,
    timezone,
    upload_of,
    views,
)


class MediaServingTests(TestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        (self.tmp / "brand").mkdir()
        (self.tmp / "job_files").mkdir()
        (self.tmp / "brand" / "logo.png").write_bytes(b"\x89PNG")
        (self.tmp / "job_files" / "roof.jpg").write_bytes(b"jpg")
        (self.tmp / "job_files" / "page.html").write_text("<script>alert(1)</script>")
        (self.tmp.parent / "outside_secret.txt").write_text("secret")
        self.ov = override_settings(MEDIA_ROOT=self.tmp)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def staff(self):
        self.client.force_login(get_user_model().objects.create_user("s", password="pw", is_staff=True))

    def test_brand_files_are_public_job_files_are_not(self):
        self.assertEqual(self.client.get("/media/brand/logo.png").status_code, 200)
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 404)
        self.staff()
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 200)

    def test_non_staff_login_is_not_enough(self):
        self.client.force_login(get_user_model().objects.create_user("n", password="pw", is_staff=False))
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 404)

    def test_cannot_walk_out_of_the_media_folder(self):
        self.staff()
        for bad in ("job_files/../../outside_secret.txt", "brand/../../outside_secret.txt", "..%2Foutside_secret.txt"):
            self.assertEqual(self.client.get("/media/" + bad).status_code, 404, bad)

    def test_html_uploads_download_and_never_run(self):
        self.staff()
        r = self.client.get("/media/job_files/page.html")
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertIn("sandbox", r["Content-Security-Policy"])


class PhotoImageTests(TestCase):
    def test_big_picture_is_shrunk_and_a_thumbnail_made(self):
        from PIL import Image
        main, thumb = ph.process_image(upload_of(size=(4000, 3000)))
        a, t = Image.open(_io.BytesIO(main)), Image.open(_io.BytesIO(thumb))
        self.assertEqual((a.format, max(a.size)), ("JPEG", 2000))
        self.assertEqual(max(t.size), 480)

    def test_a_very_big_jpeg_is_decoded_at_reduced_size_to_save_memory(self):
        from PIL import Image, JpegImagePlugin
        real = JpegImagePlugin.JpegImageFile.draft
        with mock.patch.object(JpegImagePlugin.JpegImageFile, "draft", autospec=True, side_effect=real) as spy:
            main, thumb = ph.process_image(upload_of(size=(6000, 4500)))
        self.assertTrue(spy.called)
        a = Image.open(_io.BytesIO(main))
        self.assertEqual(max(a.size), 2000)
        self.assertEqual(a.size, (2000, 1500))                                  # same shape as the original
        self.assertEqual(max(Image.open(_io.BytesIO(thumb)).size), 480)

    def test_a_normal_sized_jpeg_is_left_alone_by_the_shortcut(self):
        with mock.patch("PIL.JpegImagePlugin.JpegImageFile.draft") as spy:
            ph.process_image(upload_of(size=(3000, 2000)))
        self.assertFalse(spy.called)

    def test_small_picture_is_not_enlarged(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(size=(300, 200)))
        self.assertEqual(Image.open(_io.BytesIO(main)).size, (300, 200))

    def test_phone_rotation_is_applied(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(size=(100, 50), exif_orientation=6))     # "rotate 90"
        self.assertEqual(Image.open(_io.BytesIO(main)).size, (50, 100))

    def test_transparent_png_becomes_a_plain_jpeg(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(make_image(mode="RGBA", fmt="PNG"), "x.png", "image/png"))
        self.assertEqual(Image.open(_io.BytesIO(main)).mode, "RGB")

    def test_things_that_are_not_pictures_are_refused(self):
        for data in (b"hello", b"<script>alert(1)</script>", b"", b"%PDF-1.4 fake"):
            with self.assertRaises(ph.PhotoError, msg=data):
                ph.process_image(upload_of(data, "evil.jpg"))

    def test_real_pictures_in_unlisted_formats_are_refused(self):
        for fmt in ("BMP", "TIFF", "ICO"):
            with self.assertRaises(ph.PhotoError, msg=fmt):
                ph.process_image(upload_of(make_image(size=(32, 32), fmt=fmt), "x.jpg"))

    def test_too_many_pixels_and_too_big_are_refused(self):
        with override_settings():
            old = ph.MAX_PIXELS
            ph.MAX_PIXELS = 1000
            try:
                with self.assertRaises(ph.PhotoError):
                    ph.process_image(upload_of(size=(100, 100)))
            finally:
                ph.MAX_PIXELS = old
        big = upload_of()
        big.size = ph.MAX_UPLOAD_BYTES + 1
        with self.assertRaises(ph.PhotoError):
            ph.process_image(big)

    def test_tags_are_cleaned_and_ordered(self):
        self.assertEqual(ph.clean_tags(["damage", "BEFORE", "nonsense", " after "]), "before,after,damage")
        self.assertEqual(ph.clean_tags("leak,leak,roof"), "leak")
        self.assertEqual(ph.clean_tags(None), "")

    def test_coordinates_and_times_are_sanity_checked(self):
        now = timezone.now()
        self.assertEqual(ph._clean_time(None, now), now)
        self.assertEqual(ph._clean_time((now + timedelta(days=2)).isoformat(), now), now)       # a wrong phone clock
        self.assertEqual(ph._clean_time((now - timedelta(days=30)).isoformat(), now), now)
        ok = (now - timedelta(hours=3)).isoformat()
        self.assertEqual(ph._clean_time(ok, now).isoformat(), ok)
        self.assertEqual(ph._clean_time("garbage", now), now)
        self.assertIsNone(ph._clean_coord("91", 90))
        self.assertIsNone(ph._clean_coord("nan", 90))
        self.assertEqual(ph._clean_coord("41.5", 90), 41.5)


class PhotoPermissionTests(PhotoBase):
    def test_who_can_view_add(self):
        self.assertTrue(ph.can_view(self.al_user, self.job1) and ph.can_add(self.al_user, self.job1))      # on a visit there
        self.assertFalse(ph.can_view(self.cy_user, self.job1) or ph.can_add(self.cy_user, self.job1))      # other crew
        self.assertFalse(ph.can_view(self.al_user, self.job2))                                              # a job they're not on
        for u in (self.office, self.sales):
            self.assertTrue(ph.can_view(u, self.job2) and ph.can_add(u, self.job2))
        self.assertTrue(ph.can_view(self.dispatch, self.job2))
        self.assertFalse(ph.can_add(self.dispatch, self.job2))                                              # dispatch only looks

    def test_cancelled_visit_does_not_grant_access(self):
        ScheduleEntry.objects.filter(job=self.job1).update(status="cancelled")
        self.assertFalse(ph.can_view(self.al_user, self.job1))

    def test_edit_and_delete_rules(self):
        p = self.make()
        now = timezone.now()
        self.assertTrue(ph.can_edit(self.al_user, p))
        self.assertFalse(ph.can_edit(self.cy_user, p))
        self.assertTrue(ph.can_edit(self.office, p))
        self.assertTrue(ph.can_delete(self.al_user, p, now))                                  # own, just taken
        self.assertFalse(ph.can_delete(self.al_user, p, now + timedelta(minutes=16)))         # too late
        self.assertFalse(ph.can_delete(self.sales, p, now))                                   # sales has no delete permission
        self.assertTrue(ph.can_delete(self.client_owner(), p, now))

    def client_owner(self):
        u = get_user_model().objects.create_user("own", password="pw")
        Employee.objects.create(name="Owner", role="owner", user=u)
        return u


class PhotoEndpointTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_crew_member_uploads_to_their_job(self):
        r = self.upload(tags="before,damage", lat="41.9", lng="-87.6", visit=ScheduleEntry.objects.first().pk)
        self.assertEqual(r.status_code, 200, r.content)
        p = JobFile.objects.get()
        self.assertEqual((p.kind, p.job_id, p.uploaded_by_id, p.tags), ("photo", self.job1.pk, self.al_user.pk, "before,damage"))
        self.assertEqual((p.latitude, p.longitude), (41.9, -87.6))
        self.assertTrue(p.file.name.endswith(".jpg") and p.thumb.name.endswith(".jpg"))
        self.assertTrue(_Path(p.file.path).exists() and _Path(p.thumb.path).exists())
        self.assertEqual(p.visit_id, ScheduleEntry.objects.first().pk)

    def test_cannot_upload_to_a_job_they_are_not_on(self):
        r = self.upload(job=self.job2)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(JobFile.objects.count(), 0)

    def test_stranger_without_perms_is_refused(self):
        self.client.force_login(self.cy_user)
        self.assertEqual(self.upload().status_code, 403)

    def test_bad_requests(self):
        self.assertEqual(self.client.post(reverse("photo_upload"), {"job": self.job1.pk}).status_code, 400)             # no file
        self.assertEqual(self.client.post(reverse("photo_upload"), {"photo": upload_of()}).status_code, 400)            # no job
        r = self.client.post(reverse("photo_upload"), {"job": self.job1.pk, "photo": upload_of(b"nope", "x.jpg")})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(JobFile.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("photo_upload")).status_code, 405)

    def test_a_visit_from_another_job_is_ignored(self):
        other = self.visit(job=self.job2)
        self.upload(visit=other.pk)
        self.assertIsNone(JobFile.objects.get().visit_id)

    def test_wild_time_and_place_are_not_trusted(self):
        self.upload(taken_at=(timezone.now() + timedelta(days=400)).isoformat(), lat="999", lng="5")
        p = JobFile.objects.get()
        self.assertLess(abs((p.taken_at - timezone.now()).total_seconds()), 60)
        self.assertEqual((p.latitude, p.longitude), (None, None))

    def test_several_files_at_once_and_a_bad_one_among_them(self):
        r = self.client.post(reverse("photo_upload"), {"job": self.job1.pk, "photo": [upload_of(), upload_of(b"junk", "j.jpg"), upload_of()]})
        body = r.json()
        self.assertEqual((len(body["photos"]), len(body["errors"])), (2, 1))

    def test_update_tags_and_caption(self):
        p = self.make()
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"tags": ["after", "bogus", "leak"], "caption": "  Fixed it  "}', content_type="application/json")
        self.assertEqual(r.status_code, 200)
        p.refresh_from_db()
        self.assertEqual((p.tags, p.caption), ("after,leak", "Fixed it"))

    def test_only_the_uploader_or_office_can_change_a_photo(self):
        p = self.make()
        bo_user = get_user_model().objects.create_user("bo", password="pw", is_staff=True)
        self.bo.user = bo_user
        self.bo.save()
        self.client.force_login(bo_user)                                        # same crew, but not their photo
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"caption": "mine now"}', content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.client.force_login(self.office)
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"caption": "ok"}', content_type="application/json")
        self.assertEqual(r.status_code, 200)

    def test_markup_keeps_the_original_and_can_be_removed(self):
        p = self.make()
        orig, thumb0 = p.file.name, p.thumb.name
        r = self.client.post(reverse("photo_annotate", args=[p.pk]), {"image": upload_of(color=(0, 0, 255))})
        self.assertEqual(r.status_code, 200, r.content)
        p.refresh_from_db()
        self.assertTrue(p.annotated and p.file.name == orig and p.thumb.name != thumb0)
        self.assertFalse(_Path(self.tmp / thumb0).exists())                     # old thumbnail cleaned up
        self.assertTrue(r.json()["photo"]["marked"])
        r = self.client.post(reverse("photo_annotate", args=[p.pk]), {"reset": "1"})
        p.refresh_from_db()
        self.assertFalse(p.annotated)
        self.assertTrue(_Path(p.file.path).exists() and _Path(p.thumb.path).exists())

    def test_delete_removes_the_files(self):
        p = self.make()
        paths = [_Path(p.file.path), _Path(p.thumb.path)]
        self.assertEqual(self.client.post(reverse("photo_delete", args=[p.pk])).status_code, 200)
        self.assertEqual(JobFile.objects.count(), 0)
        self.assertFalse(any(x.exists() for x in paths))

    def test_cannot_delete_after_the_window_or_someone_elses(self):
        p = self.make()
        JobFile.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(self.client.post(reverse("photo_delete", args=[p.pk])).status_code, 403)
        self.assertEqual(JobFile.objects.count(), 1)

    def test_only_photos_are_touched_by_these_endpoints(self):
        f = JobFile.objects.create(job=self.job1, kind="contract", file="job_files/x.pdf")
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("photo_delete", args=[f.pk])).status_code, 404)


class PhotoPagesTests(PhotoBase):
    def test_gallery_for_crew_office_and_not_strangers(self):
        self.make()
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]) + "?camera=1")
        self.assertContains(r, 'id="ph-config"')
        self.assertEqual(r.context["config"]["openCamera"], True)
        self.assertTrue(r.context["config"]["canAdd"])
        self.assertEqual(len(r.context["config"]["photos"]), 1)
        self.assertEqual(self.client.get(reverse("job_photos", args=[self.job2.pk])).status_code, 403)
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("job_photos", args=[self.job1.pk])).status_code, 403)
        self.client.force_login(self.dispatch)
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertEqual((r.status_code, r.context["config"]["canAdd"]), (200, False))

    def test_photo_files_need_a_login(self):
        p = self.make()
        self.assertEqual(self.client.get(p.file.url if p.file.url.startswith("/") else "/" + p.file.url).status_code, 404)
        self.client.force_login(self.al_user)
        r = self.client.get("/" + p.thumb.url.lstrip("/"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/jpeg")

    def test_report_lists_chosen_photos_only_and_only_this_jobs(self):
        a, b = self.make(tags="before"), self.make(tags="after", caption="Done well")
        other = ph.save_photo(self.job2, self.office, upload_of())
        self.client.force_login(self.office)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]) + f"?ids={a.pk},{other.pk}")
        self.assertEqual(r.context["count"], 1)                                  # the other job's photo is not included
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]))
        self.assertEqual(r.context["count"], 2)
        self.assertContains(r, "Done well")
        self.assertContains(r, "Before")
        self.assertContains(r, "window.print()")
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job1.pk]) + "?ids=999999").status_code, 404)    # asked for photos that are not there

    def test_report_permissions_and_empty(self):
        self.make()
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job1.pk])).status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job2.pk])).status_code, 404)

    def test_my_day_has_a_photos_button_that_opens_the_camera(self):
        v = ScheduleEntry.objects.get()
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, f"{reverse('job_photos', args=[self.job1.pk])}?camera=1&amp;visit={v.pk}")

    def test_job_page_links_to_the_gallery(self):
        self.make()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1")
        self.assertContains(r, reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, "1 photo")


class CloudStorageTests(CloudBase):
    def test_new_photos_go_to_the_bucket_not_the_disk(self):
        self.assertTrue(cl.active())
        self.assertEqual(self.upload().status_code, 200)
        p = JobFile.objects.get()
        store = cl.storage()
        self.assertTrue(store.exists(p.file.name) and store.exists(p.thumb.name))
        self.assertEqual(cl.local_names(), [])
        self.assertTrue(p.file.url.startswith("/media/"), "pages must keep using the CRM's own address, not the bucket's")

    def test_staff_get_a_short_lived_private_link(self):
        p = self.make()
        r = self.client.get("/media/" + p.file.name)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://bucket.example/job_files/"))
        self.assertIn("expire=900", r["Location"])
        self.assertIn("type=None&attachment=0", r["Location"])                 # a plain picture: no overrides asked of the bucket
        self.assertIn("private", r["Cache-Control"])

    def test_no_login_no_link(self):
        p = self.make()
        self.client.logout()
        self.assertEqual(self.client.get("/media/" + p.file.name).status_code, 404)
        self.assertEqual(self.client.get("/media/" + p.file.name + "?proxy=1").status_code, 404)

    def test_documents_are_offered_as_downloads(self):
        cl.storage().save("job_files/x/page.html", _ContentFile(b"<script>alert(1)</script>"))
        cl.storage().save("job_files/x/logo.svg", _ContentFile(b"<svg onload='alert(1)'/>"))
        cl.storage().save("job_files/x/scan.pdf", _ContentFile(b"%PDF"))
        self.assertIn("type=text/html&attachment=1", self.client.get("/media/job_files/x/page.html")["Location"])
        self.assertIn("attachment=1", self.client.get("/media/job_files/x/logo.svg")["Location"])
        self.assertIn("attachment=0", self.client.get("/media/job_files/x/scan.pdf")["Location"])

    def test_edit_mode_passes_the_picture_through_on_our_own_address(self):
        p = self.make()
        r = self.client.get("/media/" + p.file.name + "?edit=123")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/jpeg")
        self.assertIn("sandbox", r["Content-Security-Policy"])
        self.assertEqual(b"".join(r.streaming_content)[:2], b"\xff\xd8")
        self.assertEqual(self.client.get("/media/job_files/2026/01/missing.jpg?proxy=1").status_code, 404)

    def test_logos_stay_public_and_on_our_address(self):
        cl.storage().save("brand/logo.png", _ContentFile(b"\x89PNG"))
        self.client.logout()
        r = self.client.get("/media/brand/logo.png")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), b"\x89PNG")
        self.assertIn("public", r["Cache-Control"])

    def test_odd_paths_are_refused(self):
        for bad in ("a/../b.jpg", "/etc/passwd", "a//b.jpg", "a\\b.jpg", "./a.jpg"):
            self.assertEqual(self._status(bad), 404, bad)

    def _req(self):
        from django.test import RequestFactory
        r = RequestFactory().get("/x")
        r.user = self.al_user
        return r

    def _status(self, path):
        from django.http import Http404
        try:
            return views.media_file(self._req(), path).status_code
        except Http404:
            return 404

    def test_a_file_only_on_the_disk_is_still_served_until_it_is_copied(self):
        self.put_local("job_files/old.jpg", b"\xff\xd8old")
        r = self.client.get("/media/job_files/old.jpg")
        self.assertEqual((r.status_code, b"".join(r.streaming_content)), (200, b"\xff\xd8old"))
        self.assertEqual(cl.pending(), [("job_files/old.jpg", 5)])
        res = cl.copy_to_cloud()
        self.assertEqual((res["copied"], res["failed"], res["remaining"]), (1, [], 0))
        self.assertEqual(cl.pending(), [])
        self.assertEqual(self.client.get("/media/job_files/old.jpg").status_code, 302)       # now sent from the bucket
        self.assertTrue((self.tmp / "job_files/old.jpg").exists(), "copying never deletes")

    def test_copy_stops_when_time_is_up_and_carries_on_next_time(self):
        for i in range(4):
            self.put_local(f"job_files/f{i}.jpg", b"x" * (i + 1))
        ticks = iter(x * 0.6 for x in range(100))
        res = cl.copy_to_cloud(budget_seconds=1, now=lambda: next(ticks))
        self.assertEqual((res["copied"], res["remaining"]), (1, 3))
        res = cl.copy_to_cloud()
        self.assertEqual((res["copied"], res["remaining"]), (3, 0))
        self.assertEqual(cl.pending(), [])

    def test_a_half_copied_file_is_replaced(self):
        self.put_local("job_files/a.jpg", b"whole file")
        cl.storage().save("job_files/a.jpg", _ContentFile(b"whol"))
        self.assertEqual(cl.pending(), [("job_files/a.jpg", 10)])
        cl.copy_to_cloud()
        self.assertEqual(cl.storage().size("job_files/a.jpg"), 10)

    def test_one_bad_file_does_not_stop_the_rest(self):
        with cloud_settings("core.tests.common.FlakyCloudStorage"):
            self.put_local("job_files/bad.jpg")
            self.put_local("job_files/good.jpg")
            res = cl.copy_to_cloud()
            self.assertEqual(res["copied"], 1)
            self.assertEqual([n for n, _ in res["failed"]], ["job_files/bad.jpg"])
            self.assertIn("refused the keys", res["failed"][0][1])
            self.assertEqual(res["remaining"], 0)

    def test_freeing_the_disk_only_removes_files_that_are_safely_in_the_bucket(self):
        self.put_local("job_files/safe.jpg", b"1234")
        self.put_local("job_files/new/unsafe.jpg", b"5678")
        cl.storage().save("job_files/safe.jpg", _ContentFile(b"1234"))
        self.assertEqual(cl.remove_copied_local(), 1)
        self.assertEqual(cl.local_names(), ["job_files/new/unsafe.jpg"])

    def test_connection_check(self):
        ok, msg = cl.test_connection()
        self.assertTrue(ok, msg)
        self.assertIn("topsidecrm", msg)
        self.assertEqual(cl.remote_sizes(), {}, "the check cleans up after itself")
        with cloud_settings("core.tests.common.FlakyCloudStorage"):
            with mock.patch.object(FlakyCloudStorage, "_save", side_effect=OSError("InvalidAccessKeyId")):
                ok, msg = cl.test_connection()
        self.assertFalse(ok)
        self.assertIn("refused the keys", msg)

    def test_connection_check_when_not_switched_on(self):
        with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            self.assertFalse(cl.active())
            ok, msg = cl.test_connection()
            self.assertFalse(ok)
            self.assertIn("not switched on", msg)
            self.assertEqual(cl.pending(), [])
            with self.assertRaises(RuntimeError):
                cl.copy_to_cloud()

    def test_markup_and_delete_work_in_the_bucket(self):
        p = self.make()
        names = {p.file.name, p.thumb.name}
        ph.save_annotation(p, upload_of(color=(0, 0, 255)))
        p.refresh_from_db()
        self.assertTrue(p.annotated and cl.storage().exists(p.annotated.name))
        names |= {p.annotated.name}
        ph.clear_annotation(p)
        p.refresh_from_db()
        self.assertEqual(len(cl.remote_sizes()), 2, "the marked-up copy and old thumbnail are gone")
        ph.delete_photo(p)
        self.assertEqual(cl.remote_sizes(), {})

    def test_backups_do_not_try_to_zip_the_bucket(self):
        self.put_local("job_files/old.jpg")
        with override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR=""):
            r = bk.make_backup(include_media=True)
            self.assertNotIn("media/job_files/old.jpg", _zipfile.ZipFile(r.path).namelist())


class CloudPageTests(CloudBase):
    def setUp(self):
        super().setUp()
        self.bov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="")
        self.bov.enable()
        self.addCleanup(self.bov.disable)
        u = get_user_model().objects.create_user("own", password="pw")
        Employee.objects.create(name="Owner", role="owner", user=u)
        self.owner = u

    def test_only_the_owner_can_use_the_buttons(self):
        for who in (self.office, self.sales, self.dispatch, self.al_user):
            self.client.force_login(who)
            for a in ("test", "copy", "free"):
                self.assertEqual(self.client.post(reverse("cloud_action", args=[a])).status_code, 403, (who, a))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("cloud_action", args=["test"])).status_code, 404)           # buttons only
        self.assertEqual(self.client.post(reverse("cloud_action", args=["explode"])).status_code, 404)

    def test_backups_page_describes_the_bucket(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("backups"))
        self.assertContains(r, "private Cloudflare R2 bucket")
        self.assertContains(r, "topsidecrm")
        self.assertNotContains(r, "Include uploaded files")

    def test_test_button_reports_success_and_failure(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("cloud_action", args=["test"]), follow=True)
        self.assertContains(r, "Connected.")
        with mock.patch.object(FakeCloudStorage, "_save", side_effect=OSError("NoSuchBucket")):
            r = self.client.post(reverse("cloud_action", args=["test"]), follow=True)
        self.assertContains(r, "bucket name was not found")

    def test_copy_button_then_free_the_disk(self):
        self.put_local("job_files/old.jpg", b"abc")
        self.client.force_login(self.owner)
        page = self.client.get(reverse("backups"))
        self.assertContains(page, "1 older file still on the server")
        self.assertEqual(self.client.post(reverse("cloud_action", args=["free"]), follow=True).status_code, 200)
        self.assertTrue((self.tmp / "job_files/old.jpg").exists(), "nothing is removed before it is copied")
        r = self.client.post(reverse("cloud_action", args=["copy"]), follow=True)
        self.assertContains(r, "Copied 1 file")
        self.assertContains(r, "Everything that was saved on the server")
        self.assertContains(self.client.get(reverse("backups")), "Free up the disk")
        r = self.client.post(reverse("cloud_action", args=["free"]), follow=True)
        self.assertContains(r, "Removed 1 copied file")
        self.assertFalse((self.tmp / "job_files/old.jpg").exists())

    def test_half_set_up_is_called_out_for_the_owner_only(self):
        with override_settings(R2_MISSING=["R2_SECRET_ACCESS_KEY"],
                               STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            self.client.force_login(self.owner)
            self.assertContains(self.client.get(reverse("backups")), "R2_SECRET_ACCESS_KEY")
            self.assertContains(self.client.get(reverse("dashboard")), "only partly set up")
            self.client.force_login(self.office)
            self.assertNotContains(self.client.get(reverse("dashboard")), "only partly set up")

    def test_command_copies_and_can_free_the_disk(self):
        self.put_local("job_files/old.jpg", b"abc")
        out = StringIO()
        call_command("copy_media_to_cloud", "--remove-local", stdout=out)
        self.assertIn("Copied 1 file", out.getvalue())
        self.assertEqual(cl.local_names(), [])
        self.assertTrue(cl.storage().exists("job_files/old.jpg"))
        with self.assertRaises(Exception):
            with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                             "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
                call_command("copy_media_to_cloud", stdout=StringIO())


class R2SettingsTests(TestCase):
    """The switch lives in config/settings.py and reads the host's environment settings."""

    ALL = {"R2_ACCOUNT_ID": "abc123", "R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s", "R2_BUCKET": "topsidecrm"}

    def ask(self, **env):
        import os
        base = {k: v for k, v in os.environ.items() if not k.startswith("R2_") and k != "DJANGO_DEBUG"}
        code = ("import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'\n"
                "from django.conf import settings as s\n"
                "d=s.STORAGES['default']\n"
                "print(d['BACKEND']); print(','.join(s.R2_MISSING)); print(d.get('OPTIONS',{}).get('endpoint_url',''))")
        out = _subprocess.run([_sys.executable, "-c", code], cwd=str(settings.BASE_DIR), env={**base, **env},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().splitlines() + [""] * 3

    def test_all_four_values_switch_it_on(self):
        backend, missing, endpoint = self.ask(**self.ALL)[:3]
        self.assertEqual(backend, "core.storage.R2Storage")
        self.assertEqual(missing, "")
        self.assertEqual(endpoint, "https://abc123.r2.cloudflarestorage.com")

    def test_nothing_set_keeps_the_disk(self):
        backend, missing = self.ask()[:2]
        self.assertEqual(backend, "django.core.files.storage.FileSystemStorage")
        self.assertEqual(missing.count("R2_"), 4)

    def test_three_of_four_keeps_the_disk_and_names_what_is_missing(self):
        env = dict(self.ALL)
        del env["R2_SECRET_ACCESS_KEY"]
        backend, missing = self.ask(**env)[:2]
        self.assertEqual(backend, "django.core.files.storage.FileSystemStorage")
        self.assertEqual(missing, "R2_SECRET_ACCESS_KEY")


class OfflineShellTests(MyDayBase):
    def test_service_worker_is_public_and_served_from_the_root(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r["Content-Type"])
        self.assertEqual(r["Cache-Control"], "no-cache")
        body = r.content.decode()
        self.assertIn("logout", body)                            # signing out wipes the saved pages
        self.assertIn("myday", body)

    def test_service_worker_is_reachable_while_a_password_change_is_pending(self):
        from ..middleware import require
        require(self.al_user)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get("/sw.js").status_code, 200)

    def test_crew_pages_register_it_and_other_pages_do_not(self):
        self.client.force_login(self.al_user)
        self.visit()
        marker = "navigator.serviceWorker.register"
        self.assertContains(self.client.get(reverse("field_mode")), marker)
        self.assertContains(self.client.get(reverse("myday")), marker)
        self.assertContains(self.client.get(reverse("job_photos", args=[self.job1.pk])), marker)
        self.client.force_login(get_user_model().objects.create_superuser("boss_sw", password="pw"))
        self.assertNotContains(self.client.get(reverse("dashboard")), marker)

    def test_view_as_does_not_cache_someone_elses_page(self):
        self.assertIn("'hello'", self.client.get("/sw.js").content.decode())      # the person is checked on every visit


class FieldModeTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_giant_buttons_for_todays_visit(self):
        v = self.visit()
        r = self.client.get(reverse("field_mode"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f"{reverse('job_photos', args=[self.job1.pk])}?camera=1&amp;visit={v.pk}")
        self.assertContains(r, "Directions")
        self.assertContains(r, reverse("myday"))                      # sidebar and the clock button

    def test_call_the_office_uses_the_branding_phone(self):
        from core.models import BrandSettings
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_phone": "501-555-0199"})
        self.assertContains(self.client.get(reverse("field_mode")), "tel:5015550199")

    def test_no_office_button_without_a_phone(self):
        self.assertNotContains(self.client.get(reverse("field_mode")), "Call the office")

    def test_empty_day_message(self):
        self.assertContains(self.client.get(reverse("field_mode")), "Nothing scheduled for you today")

    def test_login_without_employee_gets_a_friendly_message(self):
        u = get_user_model().objects.create_user("nolink2", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("field_mode")), "isn&rsquo;t linked")

    def test_manager_without_employee_can_view_as_a_crew_member(self):
        self.visit()
        boss = get_user_model().objects.create_superuser("boss60", password="pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, "Pick a person above")
        self.assertContains(r, reverse("field_mode"))                  # sidebar entry
        r = self.client.get(reverse("field_mode"), {"as": self.al.pk})
        self.assertContains(r, "Viewing Al Laborer")
        self.assertContains(r, "Take photos")
        self.assertContains(r, f"{reverse('myday')}?as={self.al.pk}")

    def test_crew_cannot_view_as_someone_else(self):
        self.visit()
        r = self.client.get(reverse("field_mode"), {"as": self.lead.pk})
        self.assertNotContains(r, "Viewing")
        self.assertNotContains(r, "View as:")

    def test_sidebar_entry_for_crew(self):
        self.assertContains(self.client.get(reverse("myday")), reverse("field_mode"))

    def test_phone_styles_on_my_day_and_photos(self):
        self.assertContains(self.client.get(reverse("myday")), "max-width: 700px")
        self.client.force_login(get_user_model().objects.create_superuser("boss59", password="pw"))
        self.assertContains(self.client.get(reverse("job_photos", args=[self.job1.pk])), "#ph-cam")


class OfflinePhotoQueueTests(MyDayBase):
    """The queue itself runs in the phone's browser (checked by hand in a real browser); these check it is wired into the right pages."""
    def test_photo_page_has_the_persistent_queue(self):
        self.client.force_login(get_user_model().objects.create_superuser("q1", password="pw"))
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, "topside-photo-queue")
        self.assertContains(r, "PQ.add(")

    def test_my_day_and_field_mode_upload_waiting_photos(self):
        self.client.force_login(self.al_user)
        for name in ("myday", "field_mode"):
            r = self.client.get(reverse(name))
            self.assertContains(r, 'id="pq-banner"', msg_prefix=name)
            self.assertContains(r, reverse("photo_upload"), msg_prefix=name)
            self.assertContains(r, f"uid: '{self.al_user.pk}'", msg_prefix=name)

    def test_looking_at_someone_elses_day_never_uploads_for_them(self):
        boss = get_user_model().objects.create_superuser("q2", password="pw")
        self.client.force_login(boss)
        self.assertNotContains(self.client.get(reverse("myday"), {"as": self.al.pk}), "pq-banner")
        self.assertNotContains(self.client.get(reverse("field_mode"), {"as": self.al.pk}), "pq-banner")


class VideoClipTests(MyDayBase):
    MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 200

    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("vidboss", password="pw")

    def upload(self, data=None, name="clip.mp4", user=None, **extra):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(user or self.boss)
        body = {"job": self.job1.pk, "video": SimpleUploadedFile(name, self.MP4 if data is None else data, content_type="video/mp4")}
        body.update(extra)
        return self.client.post(reverse("video_upload"), body)

    def test_upload_saves_a_video_that_is_not_a_photo(self):
        r = self.upload(caption="Ridge before")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        v = JobFile.objects.get(job=self.job1)
        self.assertEqual(v.kind, "video")
        self.assertTrue(v.file.name.endswith(".mp4"))
        self.assertEqual(v.caption, "Ridge before")
        from .. import photos
        self.assertEqual(photos.job_photos(self.job1).count(), 0)             # never in the photo gallery or reports
        self.assertEqual(photos.job_videos(self.job1).count(), 1)

    def test_poster_becomes_the_thumbnail_and_bad_poster_is_ignored(self):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (64, 48), (10, 20, 30)).save(buf, "JPEG")
        self.upload(poster=SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg"))
        self.assertTrue(JobFile.objects.get(kind="video").thumb)
        JobFile.objects.all().delete()
        self.upload(poster=SimpleUploadedFile("p.jpg", b"not an image", content_type="image/jpeg"))
        self.assertFalse(JobFile.objects.get(kind="video").thumb)

    def test_refuses_things_that_are_not_videos_and_oversize_clips(self):
        self.assertIn("not a video", self.upload(data=b"MZ" + b"\x00" * 100, name="run.mp4").json()["error"])
        from .. import photos
        with mock.patch.object(photos, "MAX_VIDEO_BYTES", 50):
            self.assertIn("too large", self.upload().json()["error"])
        self.assertEqual(JobFile.objects.count(), 0)

    def test_webm_and_quicktime_are_recognised(self):
        from .. import photos
        self.assertEqual(photos.video_kind(b"\x1a\x45\xdf\xa3" + b"\x00" * 12), ".webm")
        self.assertEqual(photos.video_kind(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 8), ".mov")

    def test_crew_with_a_visit_can_add_and_delete_their_own_within_the_window(self):
        self.visit()
        r = self.upload(user=self.al_user)
        self.assertTrue(r.json()["ok"])
        vid = r.json()["video"]["id"]
        self.assertTrue(r.json()["video"]["can_delete"])
        self.assertTrue(self.client.post(reverse("video_delete", args=[vid])).json()["ok"])
        self.assertEqual(JobFile.objects.count(), 0)

    def test_crew_without_a_visit_cannot_add(self):
        r = self.upload(user=self.al_user)
        self.assertEqual(r.status_code, 403)

    def test_gallery_lists_videos_and_wires_the_recorder(self):
        self.upload()
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, 'id="ph-vid"')
        self.assertContains(r, reverse("video_upload"))
        self.assertEqual(len(r.context["config"]["videos"]), 1)
        self.assertEqual(r.context["config"]["maxVideoSeconds"], 60)

    def test_offline_queue_handles_videos(self):
        self.client.force_login(self.al_user)
        html = self.client.get(reverse("myday")).content.decode()
        self.assertIn(reverse("video_upload"), html)                          # waiting videos upload from My day too
        self.assertIn("r.type === 'video'", html)


class FieldClockAndSearchTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_clock_in_button_for_each_of_todays_visits_then_clock_out_with_break(self):
        v = self.visit()
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, f'data-job="{self.job1.pk}" data-visit="{v.pk}"')
        self.assertNotContains(r, 'fm-big out"')
        self.assertEqual(self.post("myday_clock", {"action": "in", "job": self.job1.pk, "visit": v.pk}).status_code, 200)
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, 'fm-big out"')
        self.assertContains(r, "Clocked in on this job")
        self.assertContains(r, 'id="fm-break"')
        self.assertNotContains(r, f'data-job="{self.job1.pk}" data-visit="{v.pk}"')
        # Arming the clock-out confirm announces through the page's existing aria-live toast, not just a silent label swap.
        self.assertContains(r, "Tap the button again within 5 seconds to clock out.")
        self.assertContains(r, 'id="sb-toast" class="sb-toast" role="status" aria-live="polite"')

    def test_view_as_shows_no_clock_buttons(self):
        self.visit()
        boss = get_user_model().objects.create_superuser("boss73", password="pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("field_mode"), {"as": self.al.pk})
        self.assertNotContains(r, "Clock in here")
        self.assertNotContains(r, 'id="fm-q"')

    def test_search_finds_open_jobs_by_name_street_and_number_but_not_closed_ones(self):
        self.job2.job_number = "7788"
        self.job2.save()
        closed = self.job("paid", name="Zed Closed", address="1 Done Rd")
        url = reverse("field_job_search")
        names = lambda q: [j["customer"] for j in self.client.get(url, {"q": q}).json()["jobs"]]
        self.assertEqual(names("hayes"), ["Hayes"])
        self.assertEqual(names("elm"), ["Lee"])
        self.assertEqual(names("7788"), ["Lee"])
        self.assertEqual(names("zed"), [])
        self.assertEqual(names("h"), [])                      # too short
        self.assertEqual(names("lee elm"), ["Lee"])            # every word must match
        hit = self.client.get(url, {"q": "hayes"}).json()["jobs"][0]
        self.assertIn("google.com/maps", hit["maps_url"])

    def test_search_needs_a_linked_employee(self):
        u = get_user_model().objects.create_user("nolink3", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("field_job_search"), {"q": "hayes"}).status_code, 403)

    def test_clocking_in_on_a_searched_job_works_without_a_visit(self):
        r = self.post("myday_clock", {"action": "in", "job": self.job2.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(self.client.get(reverse("field_mode")), 'fm-big out"')

    def test_search_box_is_on_the_page(self):
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, 'id="fm-q"')
        self.assertContains(r, reverse("field_job_search"))
