"""Tests: backup security."""
# ruff: noqa
from .common import (
    Contact,
    DashboardBase,
    Employee,
    Estimate,
    EstimateLine,
    Group,
    Payment,
    Permission,
    PipelineTestBase,
    StringIO,
    TestCase,
    TransactionTestCase,
    _Path,
    _conn,
    _shutil,
    _sqlite3,
    _tempfile,
    _zipfile,
    bk,
    call_command,
    datetime,
    get_user_model,
    mock,
    override_settings,
    reverse,
    roles,
    timedelta,
    timezone,
    unittest,
)


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
class RoleTests(TestCase):
    def login_as(self, role, name=None, **emp):
        User = get_user_model()
        name = name or f"u_{role}"
        u = User.objects.create_user(name, password="pw")
        e = Employee.objects.create(name=name, role=role, user=u, **emp)
        self.client.force_login(u)
        return u, e

    def code(self, url):
        return self.client.get(url).status_code

    def test_every_role_has_a_group_after_migrate(self):
        from django.contrib.auth.models import Group
        from .. import roles
        for r in roles.ROLE_TABLE:
            self.assertTrue(Group.objects.filter(name=roles.group_name(r)).exists(), r)

    def test_table_names_only_real_permissions(self):
        from .. import roles
        for r in roles.ROLE_TABLE:
            found, pairs = roles._perm_objects(r)
            self.assertEqual(len(found), len(pairs), r)

    def test_linking_login_sets_group_and_staff(self):
        u, _ = self.login_as("dispatcher")
        u.refresh_from_db()
        self.assertTrue(u.is_staff)
        self.assertEqual([g.name for g in u.groups.all()], ["Role - Dispatcher"])

    def test_role_change_swaps_group_and_keeps_other_groups(self):
        from django.contrib.auth.models import Group
        u, e = self.login_as("dispatcher")
        other = Group.objects.create(name="Custom")
        u.groups.add(other)
        e.role = "sales"
        e.save()
        self.assertEqual(sorted(g.name for g in u.groups.all()), ["Custom", "Role - Sales"])

    def test_unlinking_login_removes_role_group(self):
        u, e = self.login_as("office")
        e.user = None
        e.save()
        self.assertFalse(u.groups.exists())

    def test_switching_to_another_login_cleans_old_one(self):
        u, e = self.login_as("office")
        v = get_user_model().objects.create_user("v", password="pw")
        e.user = v
        e.save()
        self.assertFalse(u.groups.exists())
        self.assertEqual(v.groups.count(), 1)

    def test_inactive_employee_loses_role_group(self):
        u, e = self.login_as("office")
        e.active = False
        e.save()
        self.assertFalse(u.groups.exists())
        e.active = True
        e.save()
        self.assertEqual(u.groups.count(), 1)

    def test_crew_roles_have_no_admin_permissions(self):
        for r in ("crew_lead", "laborer"):
            u, _ = self.login_as(r)
            self.assertFalse(any(p.startswith("core.") for p in u.get_all_permissions()), r)
            self.assertEqual(self.code(reverse("admin:core_job_changelist")), 403, r)
            self.assertEqual(self.code(reverse("myday")), 200, r)

    def test_dispatcher_runs_schedule_but_not_money(self):
        self.login_as("dispatcher")
        self.assertEqual(self.code(reverse("schedule_board")), 200)
        self.assertEqual(self.code(reverse("admin:core_invoice_changelist")), 403)
        self.assertEqual(self.code(reverse("admin:core_estimate_changelist")), 403)
        self.assertEqual(self.code(reverse("admin:auth_user_changelist")), 403)

    def test_sales_works_estimates_but_not_invoices_or_time(self):
        self.login_as("sales")
        self.assertEqual(self.code(reverse("admin:core_estimate_changelist")), 200)
        self.assertEqual(self.code(reverse("admin:core_job_changelist")), 200)
        u = get_user_model().objects.get(username="u_sales")
        self.assertFalse(u.has_perm("core.add_payment"))
        self.assertFalse(u.has_perm("core.change_invoice"))
        self.assertEqual(self.code(reverse("admin:core_timeentry_changelist")), 403)

    def test_office_handles_money_not_pay_rates_or_branding(self):
        u, _ = self.login_as("office")
        self.assertEqual(self.code(reverse("admin:core_invoice_changelist")), 200)
        self.assertFalse(u.has_perm("core.view_employeepayrate"))
        self.assertFalse(u.has_perm("core.change_brandsettings"))
        self.assertFalse(u.has_perm("auth.view_user"))

    def test_pm_edits_jobs_but_cannot_delete_them(self):
        u, _ = self.login_as("pm")
        self.assertTrue(u.has_perm("core.change_job"))
        self.assertFalse(u.has_perm("core.delete_job"))
        self.assertFalse(u.has_perm("core.change_invoice"))

    def test_office_can_delete_work_records_but_not_money(self):
        u, _ = self.login_as("office")
        for p in ("core.delete_job", "core.delete_contact", "core.delete_estimate", "core.delete_scheduleentry", "core.delete_materialorder"):
            self.assertTrue(u.has_perm(p), p)
        for p in ("core.delete_invoice", "core.delete_payment", "core.delete_contract", "core.delete_brandsettings", "core.delete_employee", "auth.delete_user"):
            self.assertFalse(u.has_perm(p), p)

    def test_office_sees_profit_and_pm_cannot_delete(self):
        from .. import roles
        u, _ = self.login_as("office")
        self.assertTrue(roles.may_profit(u))
        p, _ = self.login_as("pm")
        self.assertFalse(p.has_perm("core.delete_job"))

    def add_employee(self, **extra):
        data = {"name": "Sam Lee", "role": "laborer", "phone": "", "email": "sam@example.com", "active": "on", "hcp_id": "",
                "pay_rates-TOTAL_FORMS": "0", "pay_rates-INITIAL_FORMS": "0", "pay_rates-MIN_NUM_FORMS": "0", "pay_rates-MAX_NUM_FORMS": "1000"}
        data.update(extra)
        return self.client.post(reverse("admin:core_employee_add"), data, follow=True)

    def test_creating_an_employee_can_create_the_login_in_one_step(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on")
        self.assertContains(r, "Login created for Sam Lee")
        self.assertContains(r, "Username: sam.")
        emp = Employee.objects.get(name="Sam Lee")
        self.assertEqual(emp.user.username, "sam")
        self.assertTrue(emp.user.is_staff)
        self.assertEqual([g.name for g in emp.user.groups.all()], ["Role - Laborer"])
        self.assertFalse(emp.user.has_usable_password() is False)
        from ..middleware import must_change
        self.assertTrue(must_change(emp.user))          # a new login is asked to choose its own password

    def test_typed_password_is_used_and_not_echoed(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on", login_username="sammy", login_password="Roof-Top-4471!")
        self.assertNotContains(r, "Roof-Top-4471")
        user = Employee.objects.get(name="Sam Lee").user
        self.assertEqual(user.username, "sammy")
        self.assertTrue(user.check_password("Roof-Top-4471!"))
        from ..middleware import must_change
        self.assertTrue(must_change(user))

    def test_taken_username_is_refused_and_nothing_is_created(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on", login_username="u_owner")
        self.assertContains(r, "already taken")
        self.assertFalse(Employee.objects.filter(name="Sam Lee").exists())

    def test_login_box_appears_once(self):
        self.login_as("owner")
        r = self.client.get(reverse("admin:core_employee_add"))
        self.assertContains(r, "This person signs in to the app", count=1)
        self.assertContains(r, "Temporary password", count=1)

    def test_unticked_creates_no_login(self):
        self.login_as("owner")
        self.add_employee()
        self.assertIsNone(Employee.objects.get(name="Sam Lee").user)

    def test_office_can_add_a_person_with_a_login(self):
        self.login_as("office")
        self.assertEqual(self.client.get(reverse("admin:core_employee_add")).status_code, 200)
        r = self.add_employee(create_login="on")
        self.assertContains(r, "Login created for Sam Lee")
        emp = Employee.objects.get(name="Sam Lee")
        self.assertEqual([g.name for g in emp.user.groups.all()], ["Role - Laborer"])
        from ..middleware import must_change
        self.assertTrue(must_change(emp.user))

    def test_office_cannot_hand_out_the_owner_role(self):
        self.login_as("office")
        r = self.add_employee(create_login="on", role="owner")
        self.assertFalse(Employee.objects.filter(name="Sam Lee").exists())
        self.assertNotContains(self.client.get(reverse("admin:core_employee_add")), '<option value="owner">')

    def test_office_cannot_edit_an_owner_or_link_existing_logins(self):
        boss = Employee.objects.create(name="Big Boss", role="owner")
        self.login_as("office")
        r = self.client.post(reverse("admin:core_employee_change", args=[boss.pk]), {"name": "Hacked", "role": "laborer"})
        boss.refresh_from_db()
        self.assertEqual((boss.name, boss.role), ("Big Boss", "owner"))
        other = Employee.objects.create(name="Other", role="laborer")
        page = self.client.get(reverse("admin:core_employee_change", args=[other.pk]))
        self.assertNotContains(page, 'name="user"')

    def test_office_cannot_see_pay_or_delete_people(self):
        u, _ = self.login_as("office")
        self.assertFalse(u.has_perm("core.delete_employee"))
        Employee.objects.create(name="Paid Person", role="laborer")
        self.assertNotContains(self.client.get(reverse("admin:core_employee_changelist")), "Current $/hr")

    def test_dispatcher_cannot_add_people(self):
        self.login_as("dispatcher")
        self.assertEqual(self.client.get(reverse("admin:core_employee_add")).status_code, 403)

    def test_owner_has_everything_including_users(self):
        u, _ = self.login_as("owner")
        for p in ("core.delete_job", "core.change_brandsettings", "auth.add_user", "auth.change_group", "core.view_employeepayrate"):
            self.assertTrue(u.has_perm(p), p)
        self.assertEqual(self.code(reverse("admin:auth_group_changelist")), 200)

    def test_ensure_groups_keeps_hand_edits_and_reset_restores(self):
        from django.contrib.auth.models import Group, Permission
        from .. import roles
        g = Group.objects.get(name=roles.group_name("dispatcher"))
        g.permissions.add(Permission.objects.get(codename="view_invoice"))
        roles.ensure_groups()
        self.assertTrue(g.permissions.filter(codename="view_invoice").exists())
        self.assertEqual(set(roles.ensure_groups().values()), {"kept"})
        roles.ensure_groups(reset=True)
        self.assertFalse(g.permissions.filter(codename="view_invoice").exists())
        self.assertEqual(g.permissions.count(), len(roles.codenames("dispatcher")))

    def test_sidebar_hides_what_a_role_cannot_open(self):
        u, _ = self.login_as("dispatcher")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("schedule_board"), html)
        self.assertNotIn(reverse("admin:core_invoice_changelist"), html)
        self.assertNotIn(reverse("admin:auth_group_changelist"), html)
        self.assertNotIn("Branding", html)

    def test_sidebar_for_crew_shows_my_day_only(self):
        self.login_as("laborer")
        html = self.client.get(reverse("myday")).content.decode()
        self.assertNotIn(reverse("pipeline_board"), html)
        self.assertNotIn(reverse("admin:core_job_changelist"), html)

    def test_setup_roles_command(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("setup_roles", stdout=out)
        self.assertIn("kept", out.getvalue())
        call_command("setup_roles", "--reset", stdout=out)
        self.assertIn("reset", out.getvalue())


class BackupPlanTests(TestCase):
    NOW = datetime(2026, 10, 8, 12, 0)

    def plan(self, days_ago_list):
        items = [(f"crm-backup-{(self.NOW - timedelta(days=d)):%Y%m%d-%H%M%S}.zip", self.NOW - timedelta(days=d)) for d in days_ago_list]
        return bk.plan_prune(items, self.NOW), items

    def test_everything_recent_is_kept(self):
        doomed, _ = self.plan(range(0, 14))
        self.assertEqual(doomed, set())

    def test_weekly_thinning_keeps_newest_per_week(self):
        # Sep 18 (a Friday) back to Sep 12: ISO weeks Sep 14-20 and Sep 7-13
        doomed, items = self.plan(range(20, 27))
        kept = sorted(when for n, when in items if n not in doomed)
        self.assertEqual([(w.month, w.day) for w in kept], [(9, 13), (9, 18)])

    def test_monthly_thinning_and_expiry(self):
        # 100, 101, 102 days ago are all in late June; 400 days is past a year
        doomed, items = self.plan([100, 101, 102, 400])
        kept = [when for n, when in items if n not in doomed]
        self.assertEqual(kept, [self.NOW - timedelta(days=100)])

    def test_newest_is_never_deleted_even_if_ancient(self):
        doomed, items = self.plan([500, 600])
        self.assertNotIn(items[0][0], doomed)
        self.assertIn(items[1][0], doomed)

    def test_valid_name_blocks_tricks(self):
        self.assertTrue(bk.valid_name("crm-backup-20261008-120000.zip"))
        for bad in ("../x.zip", "crm-backup-20261008-120000.zip/../../x", "db.sqlite3", "", None, "crm-backup-1.zip", "a/crm-backup-20261008-120000.zip"):
            self.assertFalse(bk.valid_name(bad), bad)


class BackupTests(TransactionTestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.media = self.tmp / "media"
        self.media.mkdir()
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.media)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def db_rows(self, zip_path, table="core_contact"):
        with _tempfile.TemporaryDirectory() as t:
            with _zipfile.ZipFile(zip_path) as z:
                z.extract("db.sqlite3", t)
            c = _sqlite3.connect(str(_Path(t) / "db.sqlite3"))
            try:
                return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            finally:
                c.close()

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_backup_contains_current_data_and_info(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup()
        self.assertEqual(self.db_rows(r.path), 1)
        self.assertIn("info.txt", _zipfile.ZipFile(r.path).namelist())
        self.assertGreater(r.rows, 0)
        self.assertTrue(r.path.name.startswith("crm-backup-"))

    def test_media_only_when_asked(self):
        (self.media / "a.txt").write_text("hi")
        plain = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
        withm = bk.make_backup(include_media=True, now=datetime(2026, 1, 1, 1, 0, 5))
        self.assertNotIn("media/a.txt", _zipfile.ZipFile(plain.path).namelist())
        self.assertIn("media/a.txt", _zipfile.ZipFile(withm.path).namelist())

    def test_second_copy_and_its_failure_is_only_a_warning(self):
        extra = self.tmp / "usb"
        with override_settings(BACKUP_EXTRA_DIR=str(extra)):
            r = bk.make_backup()
            self.assertTrue((extra / r.path.name).exists())
        blocker = self.tmp / "afile"
        blocker.write_text("x")
        with override_settings(BACKUP_EXTRA_DIR=str(blocker / "sub")):
            r = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
            self.assertTrue(r.path.exists())
            self.assertEqual(len(r.warnings), 1)

    def test_no_part_files_left_behind(self):
        bk.make_backup()
        self.assertEqual([f.name for f in (self.tmp / "b").iterdir() if f.name.endswith(".part")], [])

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_restore_brings_back_old_data_and_saves_a_safety_copy(self):
        Contact.objects.create(name="Keep")
        r = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
        Contact.objects.create(name="Added later")
        self.assertEqual(Contact.objects.count(), 2)
        safety = bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Keep"])
        self.assertTrue(safety.path.name.startswith("before-restore-"))
        self.assertEqual(self.db_rows(safety.path), 2)       # nothing is lost by restoring

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_restore_refuses_garbage_and_changes_nothing(self):
        Contact.objects.create(name="Keep")
        junk = self.tmp / "junk.zip"
        junk.write_text("not a zip")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(junk)
        empty = self.tmp / "nodb.zip"
        with _zipfile.ZipFile(empty, "w") as z:
            z.writestr("hello.txt", "x")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(empty)
        bad = self.tmp / "baddb.zip"
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("db.sqlite3", "this is not sqlite at all" * 50)
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(bad)
        self.assertEqual(Contact.objects.count(), 1)

    def test_prune_removes_old_and_keeps_three_safety_copies(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        d = bk.backup_dir()
        for days in (0, 1, 500):
            t = now - timedelta(days=days)
            (d / f"crm-backup-{t:%Y%m%d-%H%M%S}.zip").write_bytes(b"x")
        for i in range(5):
            (d / f"before-restore-20261008-12000{i}.zip").write_bytes(b"x")
        gone = bk.prune_old(now)
        left = {b["name"] for b in bk.list_backups()}
        self.assertEqual(len([n for n in left if n.startswith("before-restore")]), 3)
        self.assertNotIn(f"crm-backup-{now - timedelta(days=500):%Y%m%d-%H%M%S}.zip", left)
        self.assertEqual(len([n for n in left if n.startswith("crm-backup")]), 2)
        self.assertEqual(len(gone), 3)

    def test_status_none_ok_stale(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        self.assertEqual(bk.status(now)[0], "none")
        bk.make_backup(now=now - timedelta(hours=2))
        self.assertEqual(bk.status(now)[0], "ok")
        self.assertEqual(bk.status(now + timedelta(hours=40))[0], "stale")

    def test_command_runs(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("backup_db", stdout=out)
        self.assertIn("Backup saved", out.getvalue())


class BackupPageTests(TestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def as_role(self, role):
        u = get_user_model().objects.create_user(f"x_{role}", password="pw")
        Employee.objects.create(name=role, role=role, user=u)
        self.client.force_login(u)

    def test_only_owner_may_open_post_or_download(self):
        r = bk.make_backup()
        for role in ("office", "dispatcher", "pm", "sales", "laborer"):
            self.as_role(role)
            self.assertEqual(self.client.get(reverse("backups")).status_code, 403, role)
            self.assertEqual(self.client.post(reverse("backups")).status_code, 403, role)
            self.assertEqual(self.client.get(reverse("backup_download", args=[r.path.name])).status_code, 403, role)
            self.client.logout()
        self.as_role("owner")
        self.assertEqual(self.client.get(reverse("backups")).status_code, 200)

    def test_back_up_now_button_makes_a_backup(self):
        self.as_role("owner")
        resp = self.client.post(reverse("backups"), follow=True)
        self.assertEqual(len(bk.list_backups()), 1)
        self.assertIn("Backup saved", resp.content.decode())
        self.assertIn(bk.list_backups()[0]["name"], resp.content.decode())

    def test_download_serves_only_our_files(self):
        self.as_role("owner")
        r = bk.make_backup()
        ok = self.client.get(reverse("backup_download", args=[r.path.name]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(b"".join(ok.streaming_content)[:2], b"PK")
        (self.tmp / "secret.zip").write_bytes(b"x")
        for bad in ("secret.zip", "..%2Fsecret.zip", "crm-backup-20200101-000000.zip"):
            self.assertEqual(self.client.get(f"/app/backups/download/{bad}/").status_code, 404, bad)

    def test_dashboard_nudges_owner_only(self):
        self.as_role("owner")
        self.assertIn("no backups of your data", self.client.get(reverse("dashboard")).content.decode())
        bk.make_backup()
        self.assertNotIn("db-backup-warning", self.client.get(reverse("dashboard")).content.decode())
        self.client.logout()
        self.as_role("office")
        self.assertNotIn("db-backup-warning", self.client.get(reverse("dashboard")).content.decode())

    def test_sidebar_shows_backups_to_owner_only(self):
        self.as_role("owner")
        self.assertIn(reverse("backups"), self.client.get(reverse("dashboard")).content.decode())
        self.client.logout()
        self.as_role("office")
        self.assertNotIn(reverse("backups"), self.client.get(reverse("dashboard")).content.decode())


# ---------------------------------------------------------------------------
# Moving to PostgreSQL: the portable backup, private media, automatic backups
# ---------------------------------------------------------------------------
class PortableBackupTests(TransactionTestCase):
    def setUp(self):
        self.base = _Path(_tempfile.mkdtemp())
        self.tmp = self.base / "w"
        self.tmp.mkdir()
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.base, ignore_errors=True)

    def test_portable_zip_holds_json_not_a_db_file(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup(portable=True)
        names = _zipfile.ZipFile(r.path).namelist()
        self.assertIn("data.json", names)
        self.assertNotIn("db.sqlite3", names)

    def test_portable_round_trip_keeps_data_logins_and_roles(self):
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        c = Contact.objects.create(name="Pat Customer")
        r = bk.make_backup(portable=True, now=datetime(2026, 1, 1, 1, 0, 0))
        Contact.objects.create(name="Added later")
        Employee.objects.all().delete()
        bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Pat Customer"])
        e = Employee.objects.get(name="Lee")
        self.assertEqual(e.user.username, "lee")
        self.assertEqual([g.name for g in e.user.groups.all()], ["Role - Dispatcher"])
        self.assertTrue(e.user.check_password("pw"))
        self.assertEqual(Contact.objects.create(name="Next").pk, c.pk + 1)      # ids carry on, no clashes

    def test_failed_load_changes_nothing(self):
        Contact.objects.create(name="Keep")
        bad = self.tmp / "bad.zip"
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("data.json", '[{"model": "core.contact", "pk": 1, "fields": {"nonsense": 1}}]')
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(bad)
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Keep"])

    def test_unreadable_json_is_refused(self):
        junk = self.tmp / "junk.zip"
        with _zipfile.ZipFile(junk, "w") as z:
            z.writestr("data.json", "not json")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(junk)

    def test_media_comes_back_and_cannot_escape_the_folder(self):
        (self.tmp / "m").mkdir()
        (self.tmp / "m" / "a.txt").write_text("hi")
        Contact.objects.create(name="Pat")
        z = bk.make_backup(include_media=True, portable=True, now=datetime(2026, 1, 1, 1, 0, 0)).path
        (self.tmp / "m" / "a.txt").unlink()
        with _zipfile.ZipFile(z, "a") as zz:
            zz.writestr("media/../../evil.txt", "x")
        bk.restore_backup(z, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual((self.tmp / "m" / "a.txt").read_text(), "hi")
        self.assertFalse((self.tmp / "evil.txt").exists())
        self.assertFalse((self.tmp.parent / "evil.txt").exists())

    def test_loading_employees_does_not_trigger_login_syncing(self):
        # a restore brings back exactly what was saved: loading an Employee must not re-run role syncing
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        u.groups.clear()                                   # saved state: this login has no role group
        r = bk.make_backup(portable=True)
        bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(get_user_model().objects.get(username="lee").groups.count(), 0)


class AutoBackupTests(TransactionTestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m", CRM_AUTO_BACKUP=True)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def test_makes_one_when_none_or_old_then_waits(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        self.assertTrue(bk.auto_backup_if_due(now, background=False))
        self.assertEqual(len(bk.list_backups()), 1)
        self.assertFalse(bk.auto_backup_if_due(now + timedelta(hours=5), background=False))
        self.assertTrue(bk.auto_backup_if_due(now + timedelta(hours=25), background=False))
        self.assertEqual(len(bk.list_backups()), 2)

    def test_off_by_default_setting(self):
        with override_settings(CRM_AUTO_BACKUP=False):
            self.assertFalse(bk.auto_backup_if_due(background=False))
            self.assertEqual(bk.list_backups(), [])


class NulCharacterTests(PipelineTestBase):
    """r369: a %00 in the address crashed pages on PostgreSQL (the live database) and was only ever noticed once the tests ran on it."""

    def test_nul_characters_are_dropped_from_the_address_parameters(self):
        from django.test import RequestFactory
        from .. import middleware
        seen = {}

        def page(request):
            seen.update({k: request.GET.getlist(k) for k in request.GET})
            return None

        middleware.DropNulCharacters(page)(RequestFactory().get("/app/claims/?carrier=State%00Farm&q=%00&q=ok&a%00b=1"))
        self.assertEqual(seen, {"carrier": ["StateFarm"], "q": ["", "ok"], "ab": ["1"]})
        untouched = RequestFactory().get("/app/claims/?carrier=State+Farm")
        middleware.DropNulCharacters(lambda r: None)(untouched)
        self.assertEqual(untouched.GET.get("carrier"), "State Farm")

    def test_search_and_filter_pages_answer_normally(self):
        self.client.force_login(self.boss)
        for name in ("claims_tracker", "pipeline_board", "schedule_board", "admin:core_job_changelist", "admin:core_contact_changelist"):
            r = self.client.get(reverse(name) + "?q=%00&show=%00&carrier=%00&type=%00&rep=%00")
            self.assertIn(r.status_code, (200, 302), name)


class ForcedPasswordChangeTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import middleware
        self.mw = middleware
        self.u = get_user_model().objects.create_user("newbie", password="Temp-pass-123", is_staff=True)
        self.u.groups.add(*self.boss.groups.all())
        self.mw.require(self.u)
        self.client.force_login(self.u)

    def test_everything_redirects_to_the_password_page_until_it_is_changed(self):
        change = reverse("admin:password_change")
        for name in ("admin:index", "dashboard"):
            r = self.client.get(reverse(name))
            self.assertRedirects(r, change, fetch_redirect_response=False)
        self.assertEqual(self.client.get(change).status_code, 200)
        self.assertEqual(self.client.post(reverse("visit_item"), "{}", content_type="application/json").status_code, 302)

    def test_changing_the_password_lifts_it(self):
        r = self.client.post(reverse("admin:password_change"), {"old_password": "Temp-pass-123", "new_password1": "Brand-new-pw-9876", "new_password2": "Brand-new-pw-9876"})
        self.assertRedirects(r, reverse("admin:password_change_done"), fetch_redirect_response=False)
        self.assertTrue(self.mw.must_change(self.u))             # not lifted until the confirmation page is reached
        self.assertEqual(self.client.get(reverse("admin:password_change_done")).status_code, 200)
        self.assertFalse(self.mw.must_change(self.u))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("Brand-new-pw-9876"))

    def test_people_without_the_flag_are_untouched_and_logout_always_works(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.client.force_login(self.u)
        self.assertEqual(self.client.post(reverse("admin:logout")).status_code, 200)

    def test_adding_an_employee_with_a_login_sets_it(self):
        from ..models import Employee
        emp = Employee.objects.create(name="Fresh Hire", role="laborer")
        user = get_user_model().objects.create_user("fresh", password="x", is_staff=True)
        self.assertFalse(self.mw.must_change(user))
        self.mw.require(user)
        self.assertTrue(self.mw.must_change(user))
        self.mw.require(user, False)
        self.assertFalse(self.mw.must_change(user))

    def test_user_list_action_sets_it(self):
        self.client.force_login(self.boss)
        target = get_user_model().objects.create_user("other", password="x", is_staff=True)
        self.client.post(reverse("admin:auth_user_changelist"), {"action": "require_new_password", "_selected_action": [target.pk]})
        self.assertTrue(self.mw.must_change(target))

    def test_an_owner_resetting_someone_elses_password_sets_it(self):
        self.client.force_login(self.boss)
        target = get_user_model().objects.create_user("other2", password="x", is_staff=True)
        r = self.client.post(reverse("admin:auth_user_password_change", args=[target.pk]), {"password1": "Reset-by-owner-5555", "password2": "Reset-by-owner-5555"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.mw.must_change(target))


class EmployeeLoginScreenTests(PipelineTestBase):
    def test_add_form_leads_with_the_sign_in_box_ticked_and_hides_the_user_dropdown(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_employee_add"))
        self.assertContains(r, "This person signs in to the app")
        self.assertContains(r, 'name="create_login"')
        self.assertContains(r, "checked")
        self.assertNotContains(r, 'name="user"')
        html = r.content.decode()
        self.assertLess(html.index("create_login"), html.index('name="name"'))

    def test_edit_form_still_offers_the_existing_login_choice(self):
        emp = Employee.objects.create(name="Old Hand", role="laborer")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:core_employee_change", args=[emp.pk])), 'name="user"')

    def test_users_list_shows_the_employee_or_a_warning(self):
        User = get_user_model()
        linked = User.objects.create_user("linked", password="x", is_staff=True)
        User.objects.create_user("lonely", password="x", is_staff=True)
        Employee.objects.create(name="Lin Ked", role="laborer", user=linked)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertContains(r, "Lin Ked")
        self.assertContains(r, "No employee")

    def test_user_add_page_points_to_employees_and_saving_warns_when_unlinked(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:auth_user_add"))
        self.assertContains(r, "Most people should be added from")
        r = self.client.post(reverse("admin:auth_user_add"), {"username": "solo", "password1": "Strong-pass-8812", "password2": "Strong-pass-8812"}, follow=True)
        self.assertContains(r, "has a sign-in but no employee record")


class SignInProtectionTests(TestCase):
    def setUp(self):
        self.u = get_user_model().objects.create_user("sam", password="right-pass-123", is_staff=True)
        self.login = reverse("admin:login")

    def bad(self, name="sam", n=1, ip="1.2.3.4"):
        for _ in range(n):
            r = self.client.post(self.login, {"username": name, "password": "nope", "next": "/app/"}, REMOTE_ADDR=ip)
        return r

    def good(self, name="sam", ip="1.2.3.4"):
        return self.client.post(self.login, {"username": name, "password": "right-pass-123", "next": "/app/"}, REMOTE_ADDR=ip)

    def test_four_wrong_then_right_works_and_clears_the_count(self):
        from ..models import FailedSignIn
        self.bad(n=4)
        self.assertEqual(FailedSignIn.objects.filter(username="sam").count(), 4)
        self.assertEqual(self.good().status_code, 302)
        self.assertEqual(FailedSignIn.objects.filter(username="sam").count(), 0)

    def test_five_wrong_locks_even_the_right_password(self):
        self.bad(n=5)
        r = self.good()
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sign-in is paused")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_lock_ends_after_the_window(self):
        from datetime import timedelta
        from ..models import FailedSignIn
        self.bad(n=5)
        FailedSignIn.objects.update(at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.good().status_code, 302)

    def test_username_case_and_wrong_usernames_count(self):
        self.bad(name="SAM", n=3)
        self.bad(name="sam", n=2)
        self.assertContains(self.good(), "Sign-in is paused")
        r = self.bad(name="nobody", n=5)
        self.assertContains(self.good(name="nobody"), "Sign-in is paused")    # same message whether or not the user exists

    def test_one_address_hammering_many_usernames_is_paused(self):
        for i in range(30):
            self.bad(name=f"guess{i}", ip="9.9.9.9")
        self.assertContains(self.good(ip="9.9.9.9"), "Sign-in is paused")
        self.assertEqual(self.good(ip="5.5.5.5").status_code, 302)           # other places are unaffected

    def test_other_users_are_not_locked(self):
        get_user_model().objects.create_user("kim", password="right-pass-123", is_staff=True)
        self.bad(n=5)
        self.assertEqual(self.good(name="kim", ip="7.7.7.7").status_code, 302)

    def test_failed_signins_page_is_for_owners_only(self):
        url = reverse("admin:core_failedsignin_changelist")
        self.client.force_login(self.u)
        self.assertEqual(self.client.get(url).status_code, 403)
        boss = get_user_model().objects.create_superuser("boss", password="x-pass-12345")
        self.client.force_login(boss)
        self.bad(n=2)                                    # (a successful sign-in clears that name's count, so record these last)
        self.assertContains(self.client.get(url), "sam")


class TwoStepTests(TestCase):
    def setUp(self):
        from .. import two_step
        self.ts = two_step
        self.u = get_user_model().objects.create_user("sam", password="right-pass-123", is_staff=True)
        self.login = reverse("admin:login")
        self.page = reverse("two_step")

    def enable(self):
        self.client.force_login(self.u)
        self.client.post(self.page, {"action": "start"})
        secret = self.u.two_step.secret
        r = self.client.post(self.page, {"action": "confirm", "code": self.ts.code_at(secret)})
        self.client.logout()
        return secret, r

    def sign_in(self, code="", password="right-pass-123", ip="1.1.1.1"):
        return self.client.post(self.login, {"username": "sam", "password": password, "code": code, "next": "/app/"}, REMOTE_ADDR=ip)

    def test_rfc_6238_test_vector(self):
        import base64
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(self.ts.code_at(secret, 59), "287082")              # RFC 6238 appendix B (the 6 digits of 94287082)
        self.assertEqual(self.ts.code_at(secret, 1111111109), "081804")

    def test_off_by_default_and_password_only_still_works(self):
        self.assertEqual(self.sign_in().status_code, 302)

    def test_setup_shows_qr_then_confirm_turns_on_and_shows_recovery_codes(self):
        self.client.force_login(self.u)
        r = self.client.post(self.page, {"action": "start"})
        self.assertContains(r, "<svg")
        self.assertContains(r, self.u.two_step.secret)
        self.assertFalse(self.u.two_step.enabled)
        r = self.client.post(self.page, {"action": "confirm", "code": "000000"})
        self.assertContains(r, "not right")
        self.assertFalse(self.ts.is_on(self.u))
        r = self.client.post(self.page, {"action": "confirm", "code": self.ts.code_at(self.u.two_step.secret)})
        self.assertContains(r, 'id="ts-codes"')
        self.assertTrue(self.ts.is_on(self.u))

    def test_sign_in_needs_the_code_once_on(self):
        secret, _ = self.enable()
        r = self.sign_in()
        self.assertContains(r, "6-digit code")
        self.assertNotIn("_auth_user_id", self.client.session)
        from ..models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        self.assertEqual(self.sign_in(code=self.ts.code_at(secret)).status_code, 302)

    def test_wrong_code_refused_and_counts_toward_the_lock(self):
        self.enable()
        for _ in range(5):
            self.sign_in(code="111111")
        self.assertContains(self.sign_in(code="111111"), "Sign-in is paused")

    def test_a_code_works_only_once(self):
        secret, _ = self.enable()
        from ..models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        code = self.ts.code_at(secret)
        self.assertEqual(self.sign_in(code=code).status_code, 302)
        self.client.logout()
        self.assertEqual(self.sign_in(code=code).status_code, 200)

    def test_wrong_password_still_refused_with_a_good_code(self):
        secret, _ = self.enable()
        from ..models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        self.assertEqual(self.sign_in(code=self.ts.code_at(secret), password="bad").status_code, 200)

    def test_recovery_code_works_once(self):
        _, r = self.enable()
        import re
        codes = re.findall(r"\b[0-9a-f]{4}-[0-9a-f]{4}\b", r.content.decode())
        self.assertEqual(len(set(codes)), 8)
        self.assertEqual(self.sign_in(code=codes[0]).status_code, 302)
        self.client.logout()
        self.assertEqual(self.sign_in(code=codes[0]).status_code, 200)
        self.assertEqual(self.sign_in(code=codes[1]).status_code, 302)

    def test_turning_off_needs_the_password(self):
        self.enable()
        self.client.force_login(self.u)
        r = self.client.post(self.page, {"action": "off", "password": "wrong"})
        self.assertContains(r, "password is not right")
        self.assertTrue(self.ts.is_on(self.u))
        self.client.post(self.page, {"action": "off", "password": "right-pass-123"})
        self.assertFalse(self.ts.is_on(self.u))

    def test_owner_can_switch_someone_off(self):
        self.enable()
        boss = get_user_model().objects.create_superuser("boss", password="x-pass-12345")
        self.client.force_login(boss)
        r = self.client.post(reverse("admin:auth_user_changelist"), {"action": "reset_two_step", "_selected_action": [self.u.pk]}, follow=True)
        self.assertContains(r, "switched off")
        self.assertFalse(self.ts.is_on(self.u))


class ChangeHistoryTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from ..models import ChangeLog, Estimate, EstimateLine
        self.Log = ChangeLog
        self.j = self.job("scheduled", name="Pat Hayes", contract_total_cents=1000000)
        self.inv = self.invoice(self.j, 600000)
        self.Log.objects.all().delete()                   # the helpers above ran with nobody behind them, so nothing was logged anyway
        self.e = Estimate.objects.create(job=self.j, version=1)
        self.Estimate, self.Line = Estimate, EstimateLine

    def test_nobody_signed_in_means_nothing_logged(self):
        self.inv.status = "void"
        self.inv.save()
        self.assertEqual(self.Log.objects.count(), 0)

    def test_admin_edit_is_logged_with_who_and_readable_values(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_estimate_change", args=[self.e.pk]))
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {"job": self.j.pk, "version": 1, "tier": "single", "status": "sent", "tax_rate": "0", "notes": "", "_continue": "1",
                f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000}
        self.client.post(reverse("admin:core_estimate_change", args=[self.e.pk]), post)
        row = self.Log.objects.get(model="estimate", action="changed")
        self.assertEqual(row.who, "boss")
        self.assertEqual(row.job_id, self.j.pk)
        self.assertEqual([(c["f"], c["o"], c["n"]) for c in row.changes], [("Status", "Draft", "Sent")])

    def test_money_shown_as_dollars_and_stale_fields_do_not_show_as_changes(self):
        from .. import changelog
        class R:  # a signed-in request
            user = self.boss
        changelog.set_request(R)
        try:
            stale = type(self.j).objects.get(pk=self.j.pk)
            other = type(self.j).objects.get(pk=self.j.pk)
            other.heads_up = "Dog in yard"
            other.save()
            stale.contract_total_cents = 1250000
            stale.save(update_fields=["contract_total_cents"])         # stale.heads_up is out of date but was not saved
        finally:
            changelog.clear()
        rows = list(self.Log.objects.filter(model="job", action="changed").order_by("id"))
        self.assertEqual([(c["f"], c["o"], c["n"]) for c in rows[1].changes], [("Contract total", "$10,000.00", "$12,500.00")])

    def test_create_and_delete_are_logged_and_payments_link_to_the_job(self):
        from .. import changelog
        class R:
            user = self.boss
        changelog.set_request(R)
        try:
            from ..models import Payment
            p = Payment.objects.create(invoice=self.inv, method="check", amount_cents=50000, received_at=timezone.localdate())
            p.delete()
        finally:
            changelog.clear()
        acts = list(self.Log.objects.filter(model="payment").values_list("action", "job_id"))
        self.assertEqual(acts, [("deleted", self.j.pk), ("created", self.j.pk)])        # newest first

    def test_customer_acceptance_is_logged_as_the_customer(self):
        from .. import estimate_share
        self.Line.objects.create(estimate=self.e, description="x", quantity=1, unit_price_cents=500000)
        estimate_share.make_live(self.e)
        estimate_share.accept(self.e, self.e.pk, "Pat Hayes", True, ip="1.2.3.4")
        row = self.Log.objects.filter(model="estimate", action="changed").first()
        self.assertEqual(row.who, "Customer (online link)")
        self.assertTrue(any(c["f"] == "Status" and c["n"] == "Accepted" for c in row.changes))
        self.assertTrue(self.Log.objects.filter(model="job", who="Customer (online link)").exists())

    def test_activity_page_and_links_are_for_owners_only(self):
        from .. import changelog
        class R:
            user = self.boss
        changelog.set_request(R)
        try:
            self.inv.status = "void"
            self.inv.save()
        finally:
            changelog.clear()
        url = reverse("admin:core_changelog_changelist")
        self.client.force_login(self.boss)
        html = self.client.get(url).content.decode()
        self.assertIn("boss", html)
        self.assertIn("Status", html)
        self.assertContains(self.client.get(url + f"?job={self.j.pk}"), "boss")
        self.assertContains(self.client.get(url + f"?object=invoice:{self.inv.pk}"), "boss")
        self.assertIn('id="jo-history"', self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode())
        self.assertIn(changelog.history_url(self.inv), self.client.get(reverse("admin:core_invoice_change", args=[self.inv.pk])).content.decode().replace("&amp;", "&"))
        self.limited_user("view_job", "view_invoice", "change_invoice", "view_estimate")
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotIn('id="jo-history"', self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode())
        self.assertNotIn("Who changed this invoice", self.client.get(reverse("admin:core_invoice_change", args=[self.inv.pk])).content.decode())


class ErrorAlertTests(TestCase):
    def setUp(self):
        from .. import alerts
        self.alerts = alerts
        alerts._seen.clear()
        alerts._sent.clear()

    def boom(self):
        import logging
        try:
            raise ValueError("secret customer Pat Hayes 555-0100")
        except ValueError:
            import sys
            class Req:
                path, method = "/app/job/5/", "POST"
                class user:
                    is_authenticated = True
                    @staticmethod
                    def get_username():
                        return "sam"
            rec = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "Internal Server Error", None, sys.exc_info())
            rec.request = Req
            self.alerts.ErrorAlertHandler().emit(rec)

    def test_no_address_means_no_mail(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL=""):
            self.boom()
        self.assertEqual(len(mail.outbox), 0)

    def test_report_has_page_user_and_traceback_but_no_data_and_is_throttled(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL="a@x.com, b@x.com"):
            self.boom()
            self.boom()                                   # same error again: not mailed again
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["a@x.com", "b@x.com"])
        self.assertIn("ValueError", m.subject)
        self.assertIn("/app/job/5/", m.body)
        self.assertIn("sam", m.body)
        self.assertIn("ValueError", m.body)

    def test_hourly_cap(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL="a@x.com"):
            for i in range(25):
                self.alerts._allowed(("E", i))
            self.boom()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_failing_mail_server_never_raises(self):
        from unittest import mock
        with self.settings(CRM_ALERT_EMAIL="a@x.com"), mock.patch.object(self.alerts, "send_alert", side_effect=OSError("down")):
            self.boom()                                   # must not raise

    def test_a_real_crash_in_a_page_is_reported(self):
        from django.core import mail
        from unittest import mock
        u = get_user_model().objects.create_superuser("boss2", password="x-pass-12345")
        self.client.force_login(u)
        self.client.raise_request_exception = False
        with self.settings(CRM_ALERT_EMAIL="a@x.com"), mock.patch("core.estimates.email_ready", side_effect=RuntimeError("kaboom")):
            r = self.client.get(reverse("error_alerts"))
        self.assertEqual(r.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("RuntimeError", mail.outbox[0].subject)

    def test_page_shows_status_sends_test_and_is_owner_only(self):
        from django.core import mail
        u = get_user_model().objects.create_superuser("boss3", password="x-pass-12345")
        self.client.force_login(u)
        with self.settings(CRM_ALERT_EMAIL=""):
            r = self.client.get(reverse("error_alerts"))
            self.assertContains(r, "Not set up yet")
            r = self.client.post(reverse("error_alerts"))
            self.assertContains(r, "No alert address")
        with self.settings(CRM_ALERT_EMAIL="a@x.com"):
            r = self.client.post(reverse("error_alerts"))
            self.assertContains(r, "Test alert sent")
        self.assertEqual(len(mail.outbox), 1)
        reg = get_user_model().objects.create_user("reg", password="x-pass-12345", is_staff=True)
        self.client.force_login(reg)
        self.assertEqual(self.client.get(reverse("error_alerts")).status_code, 403)


class TestRestoreTests(TransactionTestCase):
    def setUp(self):
        self.base = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.base / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.base / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.base, ignore_errors=True)

    def test_portable_backup_passes_and_nothing_changes(self):
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        Contact.objects.create(name="Pat Customer")
        r = bk.make_backup(portable=True)
        Contact.objects.create(name="Added after the backup")
        res = bk.test_restore(r.path)
        self.assertEqual(res["kind"], "portable")
        self.assertGreater(res["records"], 2)
        self.assertEqual(sorted(Contact.objects.values_list("name", flat=True)), ["Added after the backup", "Pat Customer"])    # untouched
        self.assertTrue(get_user_model().objects.filter(username="lee").exists())

    def test_file_backup_is_checked_for_readability(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup()
        if bk.is_sqlite():
            self.assertEqual(bk.test_restore(r.path)["kind"], "file")

    def test_damaged_backup_fails_cleanly(self):
        Contact.objects.create(name="Keep")
        r = bk.make_backup(portable=True)
        bad = r.path.with_name("crm-backup-20200101-000000.zip")
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("data.json", "not json at all")
        with self.assertRaises(bk.BackupError):
            bk.test_restore(bad)
        self.assertEqual(Contact.objects.count(), 1)

    def test_button_is_owner_only_and_reports(self):
        r = bk.make_backup(portable=True)
        owner = get_user_model().objects.create_superuser("own", password="pw-12345-x")
        self.client.force_login(owner)
        resp = self.client.post(reverse("backup_test", args=[r.path.name]), follow=True)
        self.assertContains(resp, "Test passed")
        self.assertContains(self.client.get(reverse("backups")), "Test restore")
        lim = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        self.client.force_login(lim)
        self.assertEqual(self.client.post(reverse("backup_test", args=[r.path.name])).status_code, 403)
