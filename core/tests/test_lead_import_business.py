"""Tests: importing a business lead list laid out like Joel's (r377): business name, contact person, title, rep, type, value and priority."""
from django.urls import reverse

from core import lead_import as li
from core import lead_sequence
from core.models import Employee, Prospect
from core.tests.common import DashboardBase

JOEL = ("Opportunity,Addressee,Phone,Contact,Title,Email,Rep,Customer,Type,Value,Priority,Notes\n"
        "A Lot by Marriott,3300 W 12th LR,219-407-2645,Ben Temple,Estimating Coordinator,FHubbard@baileyConstruction.us,JJ,Prospect,Direct Customer,Low value,High value,Hot Springs renovation\n"
        "Delta Storage,1 Main St,501-555-0199,Kim Ray,,kim@delta.example,Joel,Prospect,General Contractor,Big job,,\n")


class Guessing(DashboardBase):
    def test_joels_columns_go_to_the_right_fields(self):
        headers, _rows = li.parse(JOEL)
        m = {headers[i]: f for i, f in li.guess_mapping(headers).items()}
        self.assertEqual(m, {"Opportunity": "name", "Addressee": "address", "Phone": "phone", "Contact": "contact_person", "Title": "contact_title", "Email": "email",
                             "Rep": "assigned_to", "Type": "customer_type", "Value": "deal_value", "Priority": "priority", "Notes": "notes"})

    def test_a_company_column_stays_the_name_next_to_first_and_last(self):
        headers, rows = li.parse("Company,First Name,Last Name,Phone\nAcme Roofing Supply,Pat,Lee,5015550100\n")
        m = li.guess_mapping(headers)
        self.assertEqual(sorted(m.values()), ["first_name", "last_name", "name", "phone"])
        d = li.plan(rows, m)[0]["data"]
        self.assertEqual((d["name"], d["contact_person"]), ("Acme Roofing Supply", "Pat Lee"))

    def test_a_vague_name_column_still_gives_way_to_first_and_last(self):
        headers, rows = li.parse("Name,First Name,Last Name,Phone\nx,Pat,Lee,5015550100\n")
        m = li.guess_mapping(headers)
        self.assertNotIn("name", m.values())
        self.assertEqual(li.plan(rows, m)[0]["data"]["name"], "Pat Lee")

    def test_only_a_contact_person_makes_them_the_lead(self):
        rows = [["Ben Temple", "5015550100"]]
        d = li.plan(rows, {0: "contact_person", 1: "phone"})[0]
        self.assertEqual((d["status"], d["data"]["name"], d["data"]["contact_person"]), ("new", "Ben Temple", ""))

    def test_levels(self):
        self.assertEqual([li.clean_level(v) for v in ("High value", "HOT", "med", "Low", "Big job", "")], ["high", "high", "medium", "low", "", ""])

    def test_rep_by_full_name_first_name_or_initials(self):
        joel = Employee.objects.create(name="Joel Jones", active=True)
        Employee.objects.create(name="Jamie Smith", active=True)
        look = li.staff_lookup(Employee.objects.filter(active=True))
        self.assertEqual((look["joel jones"], look["joel"], look["jj"]), (joel, joel, joel))
        Employee.objects.create(name="Jill James", active=True)                 # now JJ could be two people: not guessed
        self.assertNotIn("jj", li.staff_lookup(Employee.objects.filter(active=True)))


class Importing(DashboardBase):
    url = "import_leads"

    def test_preview_and_import_of_joels_list(self):
        joel = Employee.objects.create(name="Joel Jones", active=True)
        r = self.client.post(reverse(self.url), {"step": "preview", "pasted": JOEL})
        self.assertContains(r, "2</b> new")
        self.assertContains(r, "Business name (or the person&#x27;s name)")
        self.assertContains(r, "Estimating Coordinator")
        headers, _ = li.parse(JOEL)
        mapping = {f"map_{i}": f for i, f in li.guess_mapping(headers).items()}
        r = self.client.post(reverse(self.url), {"step": "import", "mapped": "1", "text": JOEL, "label": "pasted rows", **mapping})
        self.assertContains(r, "import-done")
        a = Prospect.objects.get(name="A Lot by Marriott")
        self.assertEqual((a.contact_person, a.contact_title, a.customer_type, a.deal_value, a.priority, a.address, a.assigned_to),
                         ("Ben Temple", "Estimating Coordinator", "Direct Customer", "low", "high", "3300 W 12th LR", joel))
        self.assertEqual(a.greeting_name(), "Ben")
        self.assertIn("Hi Ben,", lead_sequence.merge("Hi {first_name},", a, type("B", (), {"company_name": "", "company_phone": ""})()))
        d = Prospect.objects.get(name="Delta Storage")
        self.assertEqual((d.deal_value, d.priority, d.assigned_to), ("", "", joel))
        self.assertIn("Value: Big job", d.notes)                                  # worded its own way: kept, not lost

    def test_the_contact_person_carries_over_to_the_customer(self):
        p = Prospect.objects.create(name="Delta Storage", contact_person="Kim Ray", phone="5015550199", status=Prospect.Status.QUALIFIED)
        contact, created = p.convert()
        self.assertTrue(created)
        self.assertEqual((contact.name, contact.contact_person), ("Delta Storage", "Kim Ray"))

    def test_the_call_queue_says_who_to_ask_for(self):
        Prospect.objects.create(name="Delta Storage", contact_person="Kim Ray", contact_title="Facilities Manager", phone="5015550199", priority="high", customer_type="General Contractor")
        r = self.client.get(reverse("call_queue") + "?scope=all")
        self.assertContains(r, "Ask for <b>Kim Ray</b>, Facilities Manager")
        self.assertContains(r, "Priority: High.")
