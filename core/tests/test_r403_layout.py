"""Tests (r403): street view and the roof sit side by side in the job page's wide column; the Add contact form is compact, addresses first."""
from decimal import Decimal

from django.urls import reverse

from core.models import Contact, Property

from .common import EstimateBase


class JobPage(EstimateBase):
    def test_property_card_is_in_the_wide_column_not_beside_money(self):
        Property.objects.filter(pk=self.job.site.pk).update(latitude=Decimal("34.75"), longitude=Decimal("-92.29"))
        html = self.client.get(reverse("job_overview", args=[self.job.pk])).content.decode()
        place, street = html.index('id="jo-place"'), html.index('id="jo-street"')
        self.assertLess(place, street)
        self.assertLess(street, html.index('<aside class="jo-side"'))          # before the Money column, not inside it
        self.assertIn('class="jo-place-row"', html)


class AddContact(EstimateBase):
    def test_compact_with_an_address_row_ready_under_the_details(self):
        html = self.client.get(reverse("admin:core_contact_add")).content.decode()
        self.assertLess(html.index('name="name"'), html.index('name="properties-0-address"'))
        self.assertLess(html.index('name="properties-0-address"'), html.index('name="people-TOTAL_FORMS"') if 'name="people-TOTAL_FORMS"' in html else len(html))
        self.assertLess(html.index('name="properties-0-address"'), html.index('name="no_review"'))       # message settings last
        self.assertNotIn('name="properties-0-latitude"', html)                   # filled in by itself for a new customer
        self.assertIn("grid-template-columns: 1fr 1fr", html)

    def test_saving_without_an_address_still_works(self):
        from .test_return_to import form_data
        r = self.client.get(reverse("admin:core_contact_add"))
        data = form_data(r)
        data.update({"name": "Dana Fox", "phone": "501-555-0199", "preferred_contact": "call", "_save": "Save"})
        r = self.client.post(reverse("admin:core_contact_add"), data)
        self.assertEqual(r.status_code, 302, r.content[:3000])
        c = Contact.objects.get(name="Dana Fox")
        self.assertEqual(c.properties.count(), 0)

    def test_edit_form_keeps_the_map_position(self):
        html = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk])).content.decode()
        self.assertIn("-latitude", html)
