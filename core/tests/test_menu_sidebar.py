"""Tests: the slim sidebar (core/menu.py). Off until CRM_MENU=slim; doors only for people who may open something behind them."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse

from .. import hubs, menu, tabs
from ..models import Employee
from .common import DashboardBase

OWNER_DOORS = ["Dashboard", "My day", "Field mode", "Sales", "Customers", "Estimates", "Jobs", "Schedule", "Invoices", "Materials",
               "People & time", "Money", "Marketing", "QuickBooks", "Admin"]


def request_for(user, path="/app/"):
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolve(path)
    return request


def titles(user, path="/app/"):
    return [i["title"] for g in menu.navigation(request_for(user, path)) for i in g["items"]]


def doors(user, path="/app/"):
    return {i["title"]: i for g in menu.navigation(request_for(user, path)) for i in g["items"]}


class SlimSidebarBase(DashboardBase):
    def setUp(self):
        super().setUp()
        Employee.objects.create(name="Boss Person", role="owner", user=self.boss)

    def person(self, username, role, **flags):
        user = get_user_model().objects.create_user(username, password="pw", is_staff=True, **flags)
        Employee.objects.create(name=username.title(), role=role, user=user)
        return get_user_model().objects.get(pk=user.pk)


class SlimSidebar(SlimSidebarBase):
    def test_full_menu_is_unchanged_while_the_slim_menu_is_off(self):
        self.assertIs(menu.navigation(request_for(self.boss)), settings.NAVIGATION_FULL)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "Stuck and waiting")
        self.assertContains(r, "Imports &amp; cleanup")

    @override_settings(MENU_SLIM=True)
    def test_the_owner_gets_the_fifteen_doors(self):
        self.assertEqual(titles(self.boss), OWNER_DOORS)

    @override_settings(MENU_SLIM=True)
    def test_the_sidebar_renders_the_doors_instead_of_the_long_list(self):
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        for t in ("Sales", "Estimates", "People & time", "Admin"):
            self.assertContains(r, t)
        self.assertNotContains(r, "Stuck and waiting")
        self.assertNotContains(r, "Imports &amp; cleanup")
        self.assertContains(r, f'href="{reverse("sales_hub")}"')                      # Sales lands on its overview page

    @override_settings(MENU_SLIM=True)
    def test_a_door_lands_on_the_first_page_the_person_may_open(self):
        d = doors(self.boss)
        self.assertEqual(d["Jobs"]["link"], reverse("pipeline_board"))
        self.assertEqual(d["Schedule"]["link"], reverse("schedule_board"))
        self.assertEqual(d["Money"]["link"], reverse("money_hub"))
        self.assertEqual(d["Admin"]["link"], reverse("setup_hub"))

    @override_settings(MENU_SLIM=True)
    def test_the_door_stays_highlighted_on_every_page_of_its_family(self):
        for path, door in (("/app/stuck/", "Jobs"), ("/app/gantt/", "Jobs"), ("/app/change-orders/", "Jobs"), ("/app/calls/", "Money"),
                           ("/app/profit/", "Money"), ("/app/visits/", "Schedule"), ("/app/core/employee/", "People & time"),
                           ("/app/tasks/", "My day"), ("/app/hub/setup/", "Admin"), ("/app/customers/", "Customers")):
            on = [t for t, i in doors(self.boss, path).items() if i["active"]]
            self.assertEqual(on, [door], path)

    @override_settings(MENU_SLIM=True)
    def test_a_laborer_sees_only_the_field_doors(self):
        crew = self.person("crewbie", "laborer")
        shown = titles(crew)
        for hidden in ("Admin", "Money", "Marketing", "People & time", "QuickBooks", "Sales", "Invoices", "Estimates"):
            self.assertNotIn(hidden, shown)
        self.assertIn("My day", shown)
        self.assertLessEqual(len(shown), 5)

    @override_settings(MENU_SLIM=True)
    def test_an_executive_never_gets_the_admin_door(self):
        self.assertNotIn("Admin", titles(self.person("exec", "executive")))

    @override_settings(MENU_SLIM=True)
    def test_the_quickbooks_door_follows_the_accounting_switch_for_now(self):
        with override_settings(ACCOUNTING_SUITE=False):
            self.assertNotIn("QuickBooks", titles(self.boss))

    @override_settings(MENU_SLIM=True)
    def test_every_page_of_the_full_menu_is_still_reachable(self):
        request = request_for(self.boss)
        reachable = {d["link"] for d in doors(self.boss).values()}
        for family in tabs.FAMILIES:
            reachable |= {t["url"] for t in tabs.permitted(family, request)}
        for slug in hubs.HUBS:
            reachable |= {row[4] for row in hubs.sections(request, slug)}
        ledger = {g["title"]: g["items"] for g in settings.NAVIGATION_FULL}.get("Accounting", [])
        hidden_by_design = {str(i["link"]) for i in ledger if i["title"] != "QuickBooks link"}        # the ledger suite is not part of the slim menu
        missing = [(g["title"], i["title"]) for g in settings.NAVIGATION_FULL for i in g["items"]
                   if str(i["link"]) not in reachable and str(i["link"]) not in hidden_by_design]
        self.assertEqual(missing, [], "these pages would have no way in from the slim menu")
