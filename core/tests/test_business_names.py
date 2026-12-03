"""Tests: fixing business names on customers imported earlier (core/business_names.py), and Save returning to the customer page."""
# ruff: noqa
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from ..demo import hcp as demo_hcp
from .. import business_names as bn
from ..models import ChangeLog, Contact, HcpImport
from .common import DashboardBase


def csv_of(rows):
    return demo_hcp.to_csv(demo_hcp.CUST_COLS, rows).encode("utf-8")


def cust(i, first, last, company="", kind="homeowner"):
    return {"ID": i, "First Name": first, "Last Name": last, "Display Name": f"{first} {last}".strip(), "Company": company, "Customer Type": kind}


class Base(DashboardBase):
    def make(self, hid, name, person=""):
        return Contact.objects.create(name=name, contact_person=person, hcp_id=hid)

    def upload(self, rows, client=None):
        up = SimpleUploadedFile("customers.csv", csv_of(rows), content_type="text/csv")
        return (client or self.client).post(reverse("hcp_names"), {"customers": up}, follow=True)


class Planning(Base):
    def test_a_business_imported_under_its_contacts_name_is_found(self):
        self.make("c1", "Dee Smith")
        rows, counts = bn.plan(__import__("core.hcp_import", fromlist=["x"]).parse_customers(__import__("io").StringIO(csv_of([cust("c1", "Dee", "Smith", "Willow Creek Apartments", "business")]).decode())))
        self.assertEqual(rows, [{"pk": Contact.objects.get().pk, "old": "Dee Smith", "new": "Willow Creek Apartments", "person": "Dee Smith"}])
        self.assertEqual((counts["matched"], counts["to_fix"]), (1, 1))

    def plan(self, rows):
        import io
        from .. import hcp_import as hcp
        return bn.plan(hcp.parse_customers(io.StringIO(csv_of(rows).decode())))

    def test_everyone_else_is_left_alone_and_counted(self):
        self.make("home", "Pat Jones")                                                  # a homeowner: right already
        self.make("done", "Oak Tower LLC")                                              # already under the business name
        self.make("hand", "Renamed By Hand")                                            # someone renamed it since the import
        self.make("label", "Sam Roe")                                                   # "Repair" is a work category, not a business
        self.make("taken", "Ann Ames")                                                  # the business name is already another customer
        self.make("c-other", "Oak Tower LLC ")
        Contact.objects.create(name="Elm Court")
        rows, c = self.plan([cust("home", "Pat", "Jones"), cust("done", "Lee", "Roe", "Oak Tower LLC", "business"), cust("hand", "Bo", "Peep", "Peep Inc", "business"),
                             cust("label", "Sam", "Roe", "Repair"), cust("taken", "Ann", "Ames", "Elm Court", "business")])
        self.assertEqual(rows, [])
        self.assertEqual((c["person"], c["already"], c["edited"], c["name_taken"]), (2, 1, 1, 1))
        self.assertEqual(c["taken_examples"], ["Elm Court"])

    def test_two_customers_cannot_both_become_the_same_business(self):
        self.make("a", "Kim Lee"); self.make("b", "Raj Rao")
        rows, c = self.plan([cust("a", "Kim", "Lee", "Park View", "business"), cust("b", "Raj", "Rao", "Park View", "business")])
        self.assertEqual((len(rows), c["name_taken"]), (1, 1))

    def test_a_company_with_only_a_first_name_counts_as_a_business_like_in_the_importer(self):
        self.make("x", "Dee")
        rows, _ = self.plan([cust("x", "Dee", "", "Willow Creek")])
        self.assertEqual([(r["old"], r["new"]) for r in rows], [("Dee", "Willow Creek")])


class Applying(Base):
    def preview(self, rows):
        up = SimpleUploadedFile("c.csv", csv_of(rows), content_type="text/csv")
        return bn.build(self.boss, __import__("io").TextIOWrapper(up.file, encoding="utf-8-sig", newline=""))

    def test_names_change_the_person_is_kept_and_the_history_records_it(self):
        a, b = self.make("a", "Dee Smith"), self.make("b", "Raj Rao", person="Raj R.")
        imp = self.preview([cust("a", "Dee", "Smith", "Willow Creek", "business"), cust("b", "Raj", "Rao", "Park View", "business")])
        self.assertEqual(bn.apply(self.boss, imp, 2), 2)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.name, a.contact_person), ("Willow Creek", "Dee Smith"))
        self.assertEqual((b.name, b.contact_person), ("Park View", "Raj R."))          # an existing contact person is not overwritten
        log = ChangeLog.objects.get(model="contact", object_id=a.pk)
        self.assertEqual([c["field"] for c in log.changes], ["Name", "Contact person"])
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.result["changed"]), ("done", 2))

    def test_it_will_not_run_twice_or_with_a_list_that_has_changed(self):
        self.make("a", "Dee Smith")
        imp = self.preview([cust("a", "Dee", "Smith", "Willow Creek", "business")])
        with self.assertRaises(ValueError):
            bn.apply(self.boss, imp, 5)
        bn.apply(self.boss, imp, 1)
        imp.refresh_from_db()
        with self.assertRaises(ValueError):
            bn.apply(self.boss, imp, 1)

    def test_a_customer_renamed_after_the_preview_is_skipped(self):
        a = self.make("a", "Dee Smith")
        imp = self.preview([cust("a", "Dee", "Smith", "Willow Creek", "business")])
        Contact.objects.filter(pk=a.pk).update(name="Dee S.")
        self.assertEqual(bn.apply(self.boss, imp, 1), 0)
        a.refresh_from_db()
        self.assertEqual(a.name, "Dee S.")


class Page(Base):
    def test_upload_preview_and_apply_through_the_pages(self):
        a = self.make("a", "Dee Smith")
        r = self.upload([cust("a", "Dee", "Smith", "Willow Creek", "business")])
        self.assertContains(r, "Willow Creek")
        self.assertContains(r, 'id="hn-apply"')
        self.assertEqual(Contact.objects.get(pk=a.pk).name, "Dee Smith")                # nothing changed yet
        imp = HcpImport.objects.get()
        r = self.client.post(reverse("hcp_names_review", args=[imp.pk]), {"action": "apply", "expect": "1"}, follow=True)
        self.assertContains(r, "1 customer name fixed")
        self.assertEqual(Contact.objects.get(pk=a.pk).name, "Willow Creek")

    def test_throwing_the_list_away_changes_nothing(self):
        a = self.make("a", "Dee Smith")
        self.upload([cust("a", "Dee", "Smith", "Willow Creek", "business")])
        imp = HcpImport.objects.get()
        self.client.post(reverse("hcp_names_review", args=[imp.pk]), {"action": "discard"}, follow=True)
        self.assertEqual((Contact.objects.get(pk=a.pk).name, HcpImport.objects.get().status), ("Dee Smith", "discarded"))

    def test_a_file_with_nobody_found_says_so_and_a_wrong_file_is_refused(self):
        r = self.upload([cust("zzz", "No", "Body", "Nowhere Inc", "business")])
        self.assertContains(r, "None of the customers in the file were found here")
        up = SimpleUploadedFile("jobs.csv", b"Job #,Customer name\n1,Pat\n", content_type="text/csv")
        r = self.client.post(reverse("hcp_names"), {"customers": up}, follow=True)
        self.assertEqual(HcpImport.objects.filter(summary__kind="names").count(), 1)       # only the first upload made a list
        self.assertContains(r, "customer")

    def test_only_the_owner_and_it_is_linked_from_the_import_page(self):
        self.assertContains(self.client.get(reverse("hcp_import")), reverse("hcp_names"))
        self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("hcp_names")).status_code, 403)


class SaveReturnsToTheCustomerPage(Base):
    def post_change(self, extra):
        c = Contact.objects.create(name="Dee Smith", phone="5015550100")
        data = {"name": "Dee Smith", "contact_person": "", "phone": "5015550100", "email": "", "preferred_contact": "sms", "source": "", "hcp_id": "",
                "people-TOTAL_FORMS": "0", "people-INITIAL_FORMS": "0", "properties-TOTAL_FORMS": "0", "properties-INITIAL_FORMS": "0", "properties-MIN_NUM_FORMS": "0", "properties-MAX_NUM_FORMS": "1000", **extra}
        return c, self.client.post(reverse("admin:core_contact_change", args=[c.pk]), data)

    def test_save_goes_back_to_the_customer_page_not_the_customer_list(self):
        c, r = self.post_change({"_save": "Save"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], reverse("customer_page", args=[c.pk]))

    def test_save_and_continue_editing_stays_on_the_form(self):
        c, r = self.post_change({"_continue": "Save and continue editing"})
        self.assertEqual(r["Location"], reverse("admin:core_contact_change", args=[c.pk]))
