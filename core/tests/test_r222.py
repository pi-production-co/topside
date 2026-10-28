from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core import lead_import as li
from core.models import Contact, Employee, Prospect
from core.tests.common import DashboardBase

CSV = "Full Name,Mobile,E-mail,Street,City,State,Looking For,Notes\nAnn Lee,(501) 555-0101,ann@x.com,1 Oak St,Conway,Arkansas,hail storm,call after 5\nBob Ray,501-555-0102,,2 Elm,Conway,AR,leak repair,\n,501-555-0103,,,,,,\nAnn Lee,5015550101,,,,,,\nCy Dee,nope,bad@@,,,,,\n"
GID = "1" * 30


class ParseTests(DashboardBase):
    def test_parse_and_map(self):
        h, rows = li.parse("﻿" + CSV)
        self.assertEqual(len(rows), 5)
        m = li.guess_mapping(h)
        self.assertEqual(sorted(m.values()), sorted(["name", "phone", "email", "address", "city", "state", "interest", "notes"]))

    def test_tab_and_first_last(self):
        h, rows = li.parse("First\tLast\tCell\nJo\tKim\t501 555 0110\n")
        m = li.guess_mapping(h)
        items = li.plan(rows, m)
        self.assertEqual(items[0]["data"]["name"], "Jo Kim")
        self.assertEqual(items[0]["status"], "new")

    def test_plan_rules(self):
        Contact.objects.create(name="Old Cust", phone="501-555-0102")
        h, rows = li.parse(CSV)
        items = li.plan(rows, li.guess_mapping(h))
        self.assertEqual([i["status"] for i in items], ["new", "customer", "invalid", "repeat", "invalid"])
        self.assertEqual(items[0]["data"]["state"], "AR")
        self.assertEqual(items[0]["data"]["interest"], "insurance")

    def test_existing_prospect_skipped(self):
        Prospect.objects.create(name="Ann", email="ANN@x.com")
        h, rows = li.parse(CSV)
        self.assertEqual(li.plan(rows, li.guess_mapping(h))[0]["status"], "prospect")

    def test_errors(self):
        for bad in ("", "Name,Phone\n"):
            with self.assertRaises(li.ImportError_):
                li.parse(bad)
        with self.assertRaises(li.ImportError_):
            li.read_source(SimpleUploadedFile("a.xlsx", b"PK\x03\x04zzz"))


class GoogleTests(DashboardBase):
    def test_urls(self):
        self.assertIn("export?format=csv&gid=7", li.google_export_url(f"https://docs.google.com/spreadsheets/d/{GID}/edit#gid=7"))
        self.assertIn("export?format=txt", li.google_export_url(f"https://docs.google.com/document/d/{GID}/edit"))
        with self.assertRaises(li.ImportError_):
            li.google_export_url("https://evil.example.com/spreadsheets/d/" + GID)

    def test_fetch(self):
        with mock.patch.object(li, "_http_get", return_value=(b"Name,Phone\nA,5015550111\n", "text/csv")):
            self.assertIn("A,5015550111", li.fetch_google(f"https://docs.google.com/spreadsheets/d/{GID}/edit"))
        with mock.patch.object(li, "_http_get", return_value=(b"<!DOCTYPE html><html>", "text/html")):
            with self.assertRaises(li.ImportError_):
                li.fetch_google(f"https://docs.google.com/spreadsheets/d/{GID}/edit")


class FlowTests(DashboardBase):
    url = "import_leads"

    def test_flow_and_undo(self):
        me = Employee.objects.create(name="Rep One", active=True)
        r = self.client.post(reverse(self.url), {"step": "preview", "pasted": CSV})
        self.assertContains(r, "2</b> new")
        r = self.client.post(reverse(self.url), {"step": "import", "mapped": "1", "text": CSV, "label": "pasted rows", "assign_all": me.pk, "source_all": "List A",
                                                 **{f"map_{i}": f for i, f in enumerate(["name", "phone", "email", "address", "city", "state", "interest", "notes"])}})
        self.assertContains(r, "import-done")
        ps = Prospect.objects.order_by("id")
        self.assertEqual(ps.count(), 2)
        a = ps[0]
        self.assertEqual((a.source, a.assigned_to_id, a.sequence_stopped), ("List A", me.pk, True))
        self.assertIn("[import ", a.notes)
        self.assertIn("call after 5", a.notes)
        batch = a.notes.split("[import ")[1].split("]")[0]
        b = ps[1]
        b.first_contact_at = b.created_at
        b.save()
        self.client.post(reverse(self.url), {"step": "undo", "batch": batch})
        self.assertEqual(Prospect.objects.count(), 1)

    def test_link_and_permission(self):
        with mock.patch.object(li, "_http_get", return_value=(b"Name,Phone\nA,5015550111\n", "text/csv")):
            r = self.client.post(reverse(self.url), {"step": "preview", "link": f"https://docs.google.com/spreadsheets/d/{GID}/edit"})
        self.assertContains(r, "1</b> new")
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse(self.url)).status_code, 403)

    def test_button_on_list(self):
        self.assertContains(self.client.get(reverse("admin:core_prospect_changelist")), "import-leads")
