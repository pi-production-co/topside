"""Tests: bookkeeper role, expense accounts and the month lock (accounting A1)."""
# ruff: noqa
from datetime import date

from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import books
from ..models import BrandSettings, ChangeLog, Employee, ExpenseAccount
from .common import PhotoBase


def last_month_end():
    return books.past_month_ends(1)[0]


class BooksBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.owner = self.staffer("owner")
        self.bookie = self.staffer("bookkeeper")


class RoleAndAccountTests(BooksBase):
    def test_bookkeeper_group_exists_with_expense_account_rights(self):
        g = Group.objects.get(name="Role - Bookkeeper")
        codes = set(g.permissions.values_list("codename", flat=True))
        self.assertTrue({"view_expenseaccount", "add_expenseaccount", "change_expenseaccount"} <= codes)
        self.assertNotIn("delete_expenseaccount", codes)
        self.assertIn("add_payment", codes)
        self.assertNotIn("delete_payment", codes)
        self.assertNotIn("change_job", codes)

    def test_owner_can_delete_office_can_only_view(self):
        self.assertTrue(self.owner.has_perm("core.delete_expenseaccount"))
        self.assertTrue(self.office.has_perm("core.view_expenseaccount"))
        self.assertFalse(self.office.has_perm("core.change_expenseaccount"))
        self.assertFalse(self.dispatch.has_perm("core.view_expenseaccount"))

    def test_starter_accounts_were_seeded(self):
        names = set(ExpenseAccount.objects.values_list("name", flat=True))
        self.assertTrue({"Materials", "Fuel", "Insurance", "Miscellaneous"} <= names)
        self.assertEqual(ExpenseAccount.objects.get(name="Materials").kind, "job_cost")

    def test_account_changes_are_logged(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("admin:core_expenseaccount_add"), {"name": "Dump fees", "code": "5900", "kind": "job_cost", "active": "on", "sort_order": 5})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(ChangeLog.objects.filter(model="expenseaccount", object_repr__contains="Dump fees").exists())

    def test_bookkeeper_sees_the_sidebar_link_and_page(self):
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("books_setup")), "Month lock")

    def test_dispatcher_is_refused(self):
        self.client.force_login(self.dispatch)
        self.assertEqual(self.client.get(reverse("books_setup")).status_code, 403)


class LockRuleTests(BooksBase):
    def test_not_locked_by_default(self):
        self.assertIsNone(books.locked_through())
        self.assertFalse(books.is_locked(date(2020, 1, 1)))
        books.check_open(date(2020, 1, 1))

    def test_lock_blocks_on_and_before_the_date(self):
        d = last_month_end()
        books.set_lock(d, self.bookie)
        self.assertTrue(books.is_locked(d))
        self.assertFalse(books.is_locked(date(d.year + 1, 1, 1)))
        with self.assertRaises(ValidationError):
            books.check_open(d, "This bill")

    def test_must_be_month_end_and_a_finished_month(self):
        with self.assertRaises(ValidationError):
            books.set_lock(date(2026, 8, 15), self.owner)
        today = timezone.localdate()
        with self.assertRaises(ValidationError):
            books.set_lock(books.month_end(today), self.owner)

    def test_bookkeeper_may_lock_forward_but_not_reopen(self):
        old, new = books.past_month_ends(3)[2], books.past_month_ends(3)[0]
        books.set_lock(old, self.bookie)
        books.set_lock(new, self.bookie)
        with self.assertRaises(PermissionDenied):
            books.set_lock(old, self.bookie)
        with self.assertRaises(PermissionDenied):
            books.set_lock(None, self.bookie)
        self.assertEqual(books.locked_through(), new)

    def test_owner_can_reopen(self):
        books.set_lock(last_month_end(), self.owner)
        books.set_lock(None, self.owner)
        self.assertIsNone(books.locked_through())

    def test_office_cannot_touch_the_lock(self):
        with self.assertRaises(PermissionDenied):
            books.set_lock(last_month_end(), self.office)

    def test_changes_are_logged(self):
        d = last_month_end()
        books.set_lock(d, self.bookie)
        row = ChangeLog.objects.get(model="books")
        self.assertEqual(row.changes[0]["new"], d.isoformat())
        self.assertEqual(row.changes[0]["old"], "none")
        books.set_lock(d, self.bookie)       # no change, no second row
        self.assertEqual(ChangeLog.objects.filter(model="books").count(), 1)

    def test_past_month_ends_are_month_ends_and_finished(self):
        ends = books.past_month_ends(5)
        self.assertEqual(len(ends), 5)
        self.assertTrue(all(e == books.month_end(e) for e in ends))
        self.assertTrue(all(e < timezone.localdate().replace(day=1) for e in ends))
        self.assertEqual(ends, sorted(ends, reverse=True))


class SetupPageTests(BooksBase):
    def test_saving_the_lock_from_the_page(self):
        d = last_month_end()
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("books_setup"), {"through": d.isoformat()}, follow=True)
        self.assertContains(r, "Books are locked through")
        self.assertEqual(books.locked_through(), d)

    def test_bookkeeper_reopen_is_refused_with_a_message(self):
        books.set_lock(last_month_end(), self.owner)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("books_setup"), {"through": ""}, follow=True)
        self.assertContains(r, "Only the owner can reopen")
        self.assertIsNotNone(books.locked_through())

    def test_office_sees_the_page_but_cannot_save(self):
        self.client.force_login(self.office)
        r = self.client.get(reverse("books_setup"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'name="through"')
        r = self.client.post(reverse("books_setup"), {"through": last_month_end().isoformat()}, follow=True)
        self.assertIsNone(books.locked_through())

    def test_two_step_nudge_hidden_in_demo_mode_and_when_on(self):
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("books_setup")), "books-two-step")
        with override_settings(DEMO_MODE=True):
            self.assertNotContains(self.client.get(reverse("books_setup")), "books-two-step")
