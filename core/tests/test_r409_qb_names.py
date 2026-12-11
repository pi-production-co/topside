"""Tests (r409): customer names from QuickBooks. A Topside customer is paired with its QuickBooks customer by a Match-page link, or by a phone, email,
address or contact person only one QuickBooks customer has; where the names differ, QuickBooks' name can be used. Nothing changes until someone says so."""
import re
from xml.etree import ElementTree as ET

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse

from core import qb_name_check as qnc
from core import qbd
from core.models import ChangeLog, Contact, Property, QbdMatch, QbdRecord

from .common import EstimateBase


def qb(list_id, full, parent="", **kw):
    return QbdRecord.objects.create(kind="customer", list_id=list_id, full_name=full, name=full.split(":")[-1], parent_name=parent, **kw)


class Base(EstimateBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("qbd_names")

    def rows(self):
        return {r["pk"]: r for r in qnc.plan()[0]}


class Pull(Base):
    def test_the_pull_keeps_phones_emails_contact_and_street_addresses(self):
        rs = ET.fromstring(
            "<CustomerQueryRs>"
            "<CustomerRet><ListID>C1</ListID><EditSequence>1</EditSequence><Name>Willow Creek Apartments</Name><FullName>Willow Creek Apartments</FullName>"
            "<BillAddress><Addr1>Willow Creek Apartments</Addr1><Addr2>400 Main Street</Addr2><City>Conway</City><PostalCode>72032-1234</PostalCode></BillAddress>"
            "<Phone>(501) 555-0177</Phone><AltPhone>501.555.0178</AltPhone><Email>Office@WillowCreek.test; dee@willowcreek.test</Email><Contact>Dee Smith</Contact></CustomerRet>"
            "<CustomerRet><ListID>C2</ListID><EditSequence>1</EditSequence><Name>Re-roof</Name><FullName>Willow Creek Apartments:Re-roof</FullName>"
            "<ParentRef><FullName>Willow Creek Apartments</FullName></ParentRef><ShipAddress><Addr1>12 Pine Rd</Addr1><City>Conway</City></ShipAddress>"
            "<FirstName>Lee</FirstName><LastName>Ortiz</LastName></CustomerRet>"
            "</CustomerQueryRs>")
        self.assertEqual(qbd._store("customers", list(rs)), 2)
        c1, c2 = QbdRecord.objects.get(list_id="C1"), QbdRecord.objects.get(list_id="C2")
        self.assertEqual(c1.phones, "5015550177 5015550178")
        self.assertEqual(c1.emails, "office@willowcreek.test dee@willowcreek.test")
        self.assertEqual(c1.contact_name, "Dee Smith")
        self.assertEqual(c1.addresses, "400 Main Street|Conway|72032-1234")           # the name line is skipped, the street kept
        self.assertEqual(c2.contact_name, "Lee Ortiz")
        self.assertEqual(c2.addresses, "12 Pine Rd|Conway|")
        self.assertTrue(qnc.has_details())


class Pairing(Base):
    def test_found_by_phone_and_quickbooks_name_offered(self):
        qb("C1", "Willow Creek Apartments", phones="5015550100")
        r = self.rows()[self.contact.pk]
        self.assertEqual((r["old"], r["new"], r["how"], r["strong"]), ("Pat Customer", "Willow Creek Apartments", ["same phone"], True))
        self.assertEqual(r["person"], "Pat Customer")                                  # a business: the person becomes the contact person
        self.assertEqual(r["blocked"], "")

    def test_found_by_email_address_or_job_address(self):
        qb("C1", "Oak Holdings LLC")
        qb("C2", "Oak Holdings LLC:Re-roof", parent="Oak Holdings LLC", addresses="12 Oak Street Apt 3|Little Rock|")      # the job's property
        r = self.rows()[self.contact.pk]
        self.assertEqual((r["new"], r["how"]), ("Oak Holdings LLC", ["same address"]))
        QbdRecord.objects.all().delete()
        qb("C3", "Oak Holdings LLC", emails="pat@example.com")
        self.assertEqual(self.rows()[self.contact.pk]["how"], ["same email"])

    def test_a_link_from_the_match_page_wins(self):
        rec = qb("C1", "Customer, Patricia")
        qb("C2", "Someone Else Inc", phones="5015550100")
        QbdMatch.objects.create(contact=self.contact, record=rec, confirmed=True)
        r = self.rows()[self.contact.pk]
        self.assertEqual((r["new"], r["qb_name"], r["how"], r["person"]), ("Patricia Customer", "Customer, Patricia", ["matched on the Match page"], ""))   # last, first flipped; a person: nobody moves

    def test_same_name_in_quickbooks_style_is_not_listed(self):
        qb("C1", "Customer, Pat", phones="5015550100")
        rows, counts = qnc.plan()
        self.assertEqual(rows, [])
        self.assertEqual((counts["found"], counts["same"]), (1, 1))

    def test_a_shared_detail_is_not_used_and_two_answers_are_unsure(self):
        qb("C1", "Lakeside Mgmt One", phones="5015550100")
        qb("C2", "Lakeside Mgmt Two", phones="5015550100")                            # the same office phone on two QuickBooks customers
        rows, counts = qnc.plan()
        self.assertEqual((rows, counts["not_found"]), ([], 1))
        QbdRecord.objects.all().delete()
        qb("C1", "Lakeside Mgmt One", phones="5015550100")
        qb("C2", "Lakeside Mgmt Two", emails="pat@example.com")
        rows, counts = qnc.plan()
        self.assertEqual((rows, counts["unsure"]), ([], 1))

    def test_contact_person_alone_is_listed_but_not_ticked(self):
        qb("C1", "Willow Creek Apartments", contact_name="Pat  Customer")
        r = self.rows()[self.contact.pk]
        self.assertEqual((r["how"], r["strong"]), (["same contact person"], False))

    def test_a_name_already_taken_or_a_shared_quickbooks_customer_is_blocked(self):
        qb("C1", "Willow Creek Apartments", phones="5015550100")
        other = Contact.objects.create(name="Willow Creek Apartments")
        self.assertIn("already has this name", self.rows()[self.contact.pk]["blocked"])
        other.name, other.phone = "Dee Smith", "(501) 555-0100"
        other.save()
        rows = self.rows()
        self.assertIn("one customer for more than one", rows[self.contact.pk]["blocked"])
        self.assertIn("one customer for more than one", rows[other.pk]["blocked"])


class Page(Base):
    def tick(self, contact):
        return qnc.tick_value(self.rows()[contact.pk])

    def setUp(self):
        super().setUp()
        qb("C1", "Willow Creek Apartments", phones="5015550100")
        self.other = Contact.objects.create(name="Lee Ortiz")
        Property.objects.create(contact=self.other, address="9 Elm Street", city="Benton", zip_code="72015")
        qb("C2", "Ortiz, Leland", addresses="9 Elm St|Benton|72015")

    def test_page_lists_both_and_ticks_the_strong_ones(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Willow Creek Apartments")
        self.assertContains(r, "Leland Ortiz")
        self.assertContains(r, f'name="pick" value="{self.tick(self.contact)}" class="qn-pick" checked')

    def test_renames_only_the_ticked_and_logs_it(self):
        r = self.client.post(self.url, {"pick": [self.tick(self.contact)]}, follow=True)
        self.assertContains(r, "Renamed 1 customer")
        self.contact.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual((self.contact.name, self.contact.contact_person), ("Willow Creek Apartments", "Pat Customer"))
        self.assertEqual(self.other.name, "Lee Ortiz")
        log = ChangeLog.objects.get(model="contact", object_id=self.contact.pk)
        self.assertEqual(log.changes[0], {"field": "Name", "old": "Pat Customer", "new": "Willow Creek Apartments"})
        self.assertNotIn(self.contact.pk, self.rows())                                 # same name now: off the list

    def test_a_customer_renamed_since_the_list_was_shown_is_skipped(self):
        shown = self.tick(self.contact)
        Contact.objects.filter(pk=self.contact.pk).update(name="Pat Q. Customer")
        self.client.post(self.url, {"pick": [shown]})
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.name, "Pat Q. Customer")

    def test_keep_topsides_name_until_quickbooks_changes(self):
        self.client.post(self.url, {"keep": str(self.other.pk)})
        self.assertNotIn(self.other.pk, self.rows())
        QbdRecord.objects.filter(list_id="C2").update(full_name="Ortiz, Leland J", name="Ortiz, Leland J")
        self.assertEqual(self.rows()[self.other.pk]["new"], "Leland J Ortiz")

    def test_without_permission_to_change_customers_it_is_look_only(self):
        U = get_user_model()
        viewer = U.objects.create_user("qbviewer", password="pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_qbdjob"))
        self.client.force_login(viewer)
        r = self.client.get(self.url)
        self.assertContains(r, "Willow Creek Apartments")
        self.assertNotContains(r, 'id="qn-apply"')
        self.assertEqual(self.client.post(self.url, {"keep": str(self.other.pk)}).status_code, 403)

    def test_linked_from_the_quickbooks_and_business_names_pages(self):
        self.assertContains(self.client.get(reverse("qbd_link")), reverse("qbd_names"))
        self.assertContains(self.client.get(reverse("business_names")), reverse("qbd_names"))

    def test_no_link_from_business_names_when_the_quickbooks_link_is_off(self):
        with override_settings(ACCOUNTING_SUITE=False, QUICKBOOKS_LINK=False):
            self.assertNotContains(self.client.get(reverse("business_names")), 'id="bn-qb-names"')

    def test_before_the_list_arrives_it_says_so(self):
        QbdRecord.objects.all().delete()
        self.assertContains(self.client.get(self.url), 'id="qn-waiting"')


class FullList(Base):
    """r410: a full page of rows went over Django's 1,000-fields-per-form limit and the button answered Bad Request (400)."""
    def test_a_full_page_posts_as_a_browser_would_and_renames_the_ticked(self):
        for i in range(qnc.SHOW + 20):
            Contact.objects.create(name=f"Person {i:03d} Smith", phone=f"501-777-{i:04d}")
            qb(f"F{i}", f"Complex {i:03d} Apartments", phones=f"501777{i:04d}")
        html = self.client.get(self.url).content.decode()
        form = html[html.index('id="qn-form"'):html.index("</form>", html.index('id="qn-form"'))]
        fields = re.findall(r'<input type="(?:hidden|checkbox)" name="([^"]+)" value="([^"]*)"([^>]*)>', form)
        sent = [(n, v) for n, v, rest in fields if n != "pick" or "checked" in rest]          # a browser sends hidden fields and ticked boxes
        self.assertEqual(len([1 for n, _ in sent if n == "pick"]), qnc.SHOW)
        self.assertLess(len(sent), 1000)
        data = {}
        for n, v in sent:
            data.setdefault(n, []).append(v)
        r = self.client.post(self.url, data)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Contact.objects.filter(name__endswith=" Apartments").count(), qnc.SHOW)
        self.assertEqual(Contact.objects.get(name="Complex 000 Apartments").contact_person, "Person 000 Smith")
