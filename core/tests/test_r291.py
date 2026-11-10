"""Tests: choosing which QuickBooks items and accounts Topside will use."""
# ruff: noqa
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import qbd, qbd_settings
from ..models import ChangeLog, QbdRecord
from .test_qbd import QbdBase


def rec(i, kind, name, detail, active=True):
    return QbdRecord.objects.create(kind=kind, list_id=f"7{i}-1", full_name=name, name=name, detail=detail, active=active)


class Settings(QbdBase):
    def setUp(self):
        super().setUp()
        self.svc = rec(1, "item", "Services", "Service")
        self.dep = rec(2, "item", "Deposit", "NonInventory")
        self.disc = rec(3, "item", "Discount", "Discount")
        self.ar = rec(4, "account", "Accounts Receivable", "AccountsReceivable")
        self.und = rec(5, "account", "Undeposited Funds", "OtherCurrentAsset")
        self.fee = rec(6, "account", "Stripe Fees", "Expense")
        self.bank = rec(7, "account", "Operating Checking", "Bank")
        self.old = rec(8, "account", "Old Bank", "Bank", active=False)

    def test_each_choice_offers_only_the_right_kind_of_record(self):
        opts = {o["field"]: [r.full_name for r in o["choices"]] for o in qbd_settings.options()}
        self.assertEqual(opts["invoice_item"], ["Deposit", "Services"])               # no discount item
        self.assertEqual(opts["ar_account"], ["Accounts Receivable"])
        self.assertEqual(opts["fee_account"], ["Stripe Fees"])
        self.assertEqual(opts["bank_account"], ["Operating Checking"])                 # not the inactive one, not an expense account
        self.assertIn("Undeposited Funds", opts["undeposited_account"])

    def test_suggestions_come_from_names_until_something_is_chosen(self):
        sug = {o["field"]: o["suggested"] for o in qbd_settings.options()}
        self.assertEqual(sug["invoice_item"], self.svc)
        self.assertEqual(sug["deposit_item"], self.dep)
        self.assertEqual(sug["ar_account"], self.ar)
        self.assertEqual(sug["fee_account"], self.fee)
        qbd_settings.save(self.owner, {"invoice_item": str(self.dep.pk)})
        self.assertIsNone({o["field"]: o["suggested"] for o in qbd_settings.options()}["invoice_item"])

    def test_save_stores_the_records_and_logs_it(self):
        n = qbd_settings.save(self.owner, {"invoice_item": str(self.svc.pk), "ar_account": str(self.ar.pk), "bank_account": str(self.bank.pk)})
        self.assertEqual(n, 3)
        lk = qbd.link()
        self.assertEqual((lk.invoice_item, lk.ar_account, lk.bank_account), (self.svc, self.ar, self.bank))
        self.assertTrue(any("Services" in str(c.changes) for c in ChangeLog.objects.filter(model="qbdlink")))
        self.assertEqual(qbd_settings.save(self.owner, {"invoice_item": str(self.svc.pk), "ar_account": str(self.ar.pk), "bank_account": str(self.bank.pk)}), 0)

    def test_a_wrong_kind_of_record_is_refused(self):
        with self.assertRaises(ValidationError):
            qbd_settings.save(self.owner, {"fee_account": str(self.bank.pk)})
        with self.assertRaises(ValidationError):
            qbd_settings.save(self.owner, {"invoice_item": str(self.disc.pk)})
        with self.assertRaises(ValidationError):
            qbd_settings.save(self.owner, {"bank_account": str(self.old.pk)})
        with self.assertRaises(ValidationError):
            qbd_settings.save(self.owner, {"invoice_item": "abc"})
        self.assertIsNone(qbd.link().invoice_item)

    def test_blank_clears_a_choice(self):
        qbd_settings.save(self.owner, {"invoice_item": str(self.svc.pk)})
        qbd_settings.save(self.owner, {"invoice_item": ""})
        self.assertIsNone(qbd.link().invoice_item)

    def test_only_owner_saves(self):
        with self.assertRaises(PermissionDenied):
            qbd_settings.save(self.bookie, {"invoice_item": str(self.svc.pk)})

    def test_missing_lists_what_is_not_chosen_and_deposit_item_is_optional(self):
        self.assertEqual(len(qbd_settings.missing()), 5)
        qbd_settings.save(self.owner, {"invoice_item": str(self.svc.pk), "ar_account": str(self.ar.pk), "undeposited_account": str(self.und.pk),
                                       "fee_account": str(self.fee.pk), "bank_account": str(self.bank.pk)})
        self.assertEqual(qbd_settings.missing(), [])

    def test_a_deleted_quickbooks_record_just_unsets_the_choice(self):
        qbd_settings.save(self.owner, {"invoice_item": str(self.svc.pk)})
        self.svc.delete()
        self.assertIsNone(qbd.link().invoice_item)

    def test_page_shows_choices_and_saves(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_settings"))
        self.assertContains(r, "Stripe fees")
        self.assertContains(r, "(suggested)")
        self.assertContains(r, "Still to choose")
        r = self.client.post(reverse("qbd_settings"), {"invoice_item": self.svc.pk, "ar_account": self.ar.pk}, follow=True)
        self.assertContains(r, "Saved (2 changes)")
        self.assertEqual(qbd.link().ar_account, self.ar)

    def test_page_refuses_a_bad_pick_and_non_owners(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_settings"), {"fee_account": self.bank.pk}, follow=True)
        self.assertContains(r, "not one of QuickBooks")
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.get(reverse("qbd_settings")).status_code, 200)
        self.assertEqual(self.client.post(reverse("qbd_settings"), {"invoice_item": self.svc.pk}).status_code, 403)
        self.client.force_login(self.staffer("laborer"))
        self.assertEqual(self.client.get(reverse("qbd_settings")).status_code, 403)

    def test_page_explains_when_the_lists_have_not_arrived(self):
        QbdRecord.objects.all().delete()
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_settings")), "has not sent its items and accounts yet")

    def test_the_link_page_points_here(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_link")), reverse("qbd_settings"))
