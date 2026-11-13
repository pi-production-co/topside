"""Tests: more than one role per person (Employee.extra_roles): permissions are combined, and only an owner can hand out Owner or Executive."""
from types import SimpleNamespace

from django.contrib import admin as dj_admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from .. import after_hours, menu, roles
from ..admin import EmployeeAdmin
from ..models import Employee
from .common import DashboardBase
from .test_menu_sidebar import request_for


def make(username, role, extra="", **kw):
    user = get_user_model().objects.create_user(username, password="pw", is_staff=True)
    emp = Employee.objects.create(name=username.title(), role=role, extra_roles=extra, user=user, **kw)
    return get_user_model().objects.get(pk=user.pk), emp


def group_names(user):
    return sorted(g.name.replace(roles.PREFIX, "") for g in user.groups.all())


class ExtraRolesModel(TestCase):
    def test_the_list_ignores_blanks_duplicates_unknown_roles_and_the_main_role(self):
        e = Employee(name="X", role="office", extra_roles=" bookkeeper, bookkeeper,office,nonsense,, sales ")
        self.assertEqual(e.extra_role_list, ["bookkeeper", "sales"])
        self.assertEqual(e.all_roles, ["office", "bookkeeper", "sales"])
        self.assertTrue(e.has_role("sales"))
        self.assertFalse(e.has_role("owner"))
        self.assertEqual(e.roles_label, "Office, Bookkeeper, Sales")

    def test_a_person_with_no_extras_is_unchanged(self):
        e = Employee(name="X", role="laborer")
        self.assertEqual(e.all_roles, ["laborer"])
        self.assertEqual(e.roles_label, "Laborer")

    def test_with_role_finds_main_and_extra_but_not_look_alikes(self):
        a = Employee.objects.create(name="A", role="owner")
        b = Employee.objects.create(name="B", role="office", extra_roles="bookkeeper,owner")
        Employee.objects.create(name="C", role="office", extra_roles="bookkeeper")
        Employee.objects.create(name="D", role="pm", extra_roles="sales")
        self.assertEqual(set(Employee.with_role("owner")), {a, b})
        self.assertEqual(set(Employee.with_role("sales")), {Employee.objects.get(name="D")})
        self.assertEqual(list(Employee.with_role("book")), [])


class ExtraRolesPermissions(TestCase):
    def test_a_login_is_in_every_role_group_and_changes_follow_the_employee(self):
        user, emp = make("pat", "office", "bookkeeper")
        self.assertEqual(group_names(user), ["Bookkeeper", "Office"])
        emp.extra_roles = ""
        emp.save()
        self.assertEqual(group_names(get_user_model().objects.get(pk=user.pk)), ["Office"])
        emp.extra_roles = "accountant"
        emp.role = "sales"
        emp.save()
        self.assertEqual(group_names(get_user_model().objects.get(pk=user.pk)), ["Accountant", "Sales"])

    def test_an_inactive_person_has_no_role_groups(self):
        user, emp = make("pat", "office", "bookkeeper")
        emp.active = False
        emp.save()
        self.assertEqual(group_names(get_user_model().objects.get(pk=user.pk)), [])

    def test_permissions_are_the_two_roles_combined(self):
        user, _ = make("pat", "office", "bookkeeper")
        have = user.get_all_permissions()
        office_only = {f"{a}.{c}" for a, c in roles.codenames("office")}
        books_only = {f"{a}.{c}" for a, c in roles.codenames("bookkeeper")}
        self.assertTrue(books_only - office_only, "the test needs a permission only the bookkeeper has")
        self.assertTrue(office_only | books_only <= have)

    def test_an_owner_who_is_also_an_executive_is_not_held_back_like_an_executive(self):
        both, _ = make("both", "owner", "executive")
        exec_only, _ = make("execonly", "executive")
        self.assertFalse(roles.is_executive(both))
        self.assertTrue(roles.is_executive(exec_only))

    def test_alerts_meant_for_owners_include_an_owner_by_extra_role(self):
        _, boss = make("boss", "owner")
        _, other = make("other", "office", "owner")
        _, plain = make("plain", "office")
        self.assertEqual(set(after_hours.owners()), {boss, other})
        self.assertNotIn(plain, after_hours.owners())

    @override_settings(MENU_SLIM=True)
    def test_the_slim_menu_shows_the_doors_of_both_roles(self):
        office, _ = make("office1", "office")
        books, _ = make("books1", "bookkeeper")
        both, _ = make("both1", "office", "bookkeeper")

        def doors(user):
            return {i["title"] for g in menu.navigation(request_for(user)) for i in g["items"]}
        self.assertTrue(doors(both) >= doors(office) | doors(books))


class EmployeeAdminGuards(DashboardBase):
    def setUp(self):
        super().setUp()
        self.ma = EmployeeAdmin(Employee, dj_admin.site)

    def request(self, user):
        request = RequestFactory().get("/app/core/employee/")
        request.user = user
        return request

    def office_user(self):
        user, _ = make("officer", "office")
        return user

    def test_an_owner_may_hand_out_any_extra_role(self):
        choices = {c[0] for c in self.ma.get_form(self.request(self.boss)).base_fields["also_roles"].choices}
        self.assertIn("owner", choices)
        self.assertIn("executive", choices)

    def test_office_cannot_hand_out_owner_or_executive_and_the_shared_field_is_untouched(self):
        office = self.office_user()
        choices = {c[0] for c in self.ma.get_form(self.request(office)).base_fields["also_roles"].choices}
        self.assertNotIn("owner", choices)
        self.assertNotIn("executive", choices)
        self.assertIn("bookkeeper", choices)
        after = {c[0] for c in self.ma.get_form(self.request(self.boss)).base_fields["also_roles"].choices}     # a later owner request still sees them
        self.assertIn("owner", after)

    def test_a_forged_owner_choice_from_office_is_rejected_by_the_form(self):
        office = self.office_user()
        form_class = self.ma.get_form(self.request(office))
        form = form_class(data={"name": "Eve", "role": "laborer", "also_roles": ["owner"], "active": "on", "task_email": "on"})
        self.assertFalse(form.is_valid())
        self.assertIn("also_roles", form.errors)

    def test_office_cannot_edit_someone_who_is_an_owner_only_by_extra_role(self):
        _, hidden_owner = make("hidden", "office", "owner")
        _, ordinary = make("ordinary", "office")
        office = self.office_user()
        self.assertFalse(self.ma.has_change_permission(self.request(office), hidden_owner))
        self.assertTrue(self.ma.has_change_permission(self.request(office), ordinary))
        self.assertTrue(self.ma.has_change_permission(self.request(self.boss), hidden_owner))

    def test_an_office_save_keeps_the_extra_roles_it_could_not_see(self):
        _, target = make("target", "sales", "executive,bookkeeper")
        form = SimpleNamespace(cleaned_data={"also_roles": ["office"], "create_login": False})
        self.ma.save_model(self.request(self.office_user()), target, form, change=True)
        target.refresh_from_db()
        self.assertEqual(set(target.extra_role_list), {"executive", "office"})                      # executive kept, bookkeeper replaced by what was ticked

    def test_an_owner_save_replaces_the_whole_list_and_drops_the_main_role(self):
        _, target = make("target2", "sales", "executive")
        form = SimpleNamespace(cleaned_data={"also_roles": ["sales", "pm"], "create_login": False})
        self.ma.save_model(self.request(self.boss), target, form, change=True)
        target.refresh_from_db()
        self.assertEqual(target.extra_role_list, ["pm"])
        self.assertEqual(group_names(target.user), ["Project manager", "Sales"])

    def test_the_list_and_the_edit_page_show_the_roles(self):
        _, emp = make("dual", "office", "bookkeeper")
        r = self.client.get(reverse("admin:core_employee_changelist"))
        self.assertContains(r, "Office, Bookkeeper")
        r = self.client.get(reverse("admin:core_employee_change", args=[emp.pk]))
        self.assertContains(r, "Also has these roles")
        self.assertRegex(r.content.decode(), r'value="bookkeeper"[^>]*checked|checked[^>]*value="bookkeeper"')
