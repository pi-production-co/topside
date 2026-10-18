"""Tests: Prospects, a lighter record that becomes a customer once vetted."""
# ruff: noqa
from django.urls import reverse

from .. import roles
from ..models import Contact, Prospect, Property
from .common import PhotoBase


class ProspectTests(PhotoBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        roles.sync_user(self.office, "office")

    def test_convert_needs_qualified_and_makes_customer(self):
        p = Prospect.objects.create(name="Pat New", phone="501-555-0100", email="pat@example.com", address="9 Elm St", city="Conway", state="AR", zip_code="72032", source="Canvass")
        with self.assertRaises(ValueError):
            p.convert()
        p.status = "qualified"
        p.save()
        c, created = p.convert()
        self.assertTrue(created)
        p.refresh_from_db()
        self.assertEqual((p.status, p.converted_contact_id), ("converted", c.pk))
        self.assertEqual(c.source, "Canvass")
        self.assertEqual(Property.objects.get(contact=c).address, "9 Elm St")
        self.assertEqual(p.convert(), (c, False))                           # doing it twice changes nothing

    def test_matching_customer_is_reused(self):
        c = Contact.objects.create(name="Existing", phone="501-555-0100")
        p = Prospect.objects.create(name="Same Person", phone="501-555-0100", status="qualified")
        got, created = p.convert()
        self.assertEqual((got.pk, created), (c.pk, False))
        self.assertEqual(Contact.objects.filter(phone="501-555-0100").count(), 1)

    def test_admin_list_add_and_make_customer_button(self):
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("admin:core_prospect_changelist")).status_code, 200)
        r = self.client.post(reverse("admin:core_prospect_add"), {
            "name": "Quinn Lead", "phone": "501-555-0111", "email": "", "source": "Referral", "interest": "retail", "address": "", "city": "", "state": "", "zip_code": "",
            "status": "qualified", "assigned_to": "", "follow_up_on": "", "notes": "", "contact_verified": "on", "address_verified": "on", "decision_maker": "on"})
        self.assertEqual(r.status_code, 302)
        p = Prospect.objects.get(name="Quinn Lead")
        self.assertTrue(p.vetted)
        r = self.client.get(reverse("admin:core_prospect_convert_to_customer", args=[p.pk]))
        self.assertEqual(r.status_code, 302)
        p.refresh_from_db()
        self.assertEqual(p.status, "converted")

    def test_roles_and_sidebar_permission(self):
        for role, can_delete in (("office", True), ("sales", False)):
            self.assertIn("prospect", roles.ROLE_TABLE[role])
        self.assertNotIn("prospect", roles.ROLE_TABLE["dispatcher"])
