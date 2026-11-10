"""Tests: Housecall Pro customer import fills in blank phone numbers and emails for customers already in Topside, accepts other column names, and says when a column is missing."""
# ruff: noqa
from .common import CUST_COLS, Contact, HcpBase, JOB_COLS, csv_text, cust, hcp, hjob, stream


class FillBlanks(HcpBase):
    def first_import(self, **kw):
        self.run_import([cust("C1", "Pat", "Hayes", **kw)], [hjob("100", "Pat Hayes")])
        return Contact.objects.get(hcp_id="C1")

    def test_reimport_fills_a_missing_phone_and_email(self):
        c = self.first_import(**{"Mobile Number": "", "Email": ""})
        self.assertEqual((c.phone, c.email), ("", ""))
        self.run_import([cust("C1", "Pat", "Hayes", **{"Mobile Number": "(501) 555-0199", "Email": "pat@example.com"})], [hjob("100", "Pat Hayes")])
        c.refresh_from_db()
        self.assertEqual((c.phone, c.email), ("501-555-0199", "pat@example.com"))

    def test_nothing_already_filled_in_is_overwritten(self):
        c = self.first_import(**{"Mobile Number": "5015550101", "Email": "old@example.com"})
        self.run_import([cust("C1", "Pat", "Hayes", **{"Mobile Number": "5015559999", "Email": "new@example.com"})], [hjob("100", "Pat Hayes")])
        c.refresh_from_db()
        self.assertEqual((c.phone, c.email), ("501-555-0101", "old@example.com"))

    def test_a_blank_in_the_file_does_not_blank_anything(self):
        c = self.first_import(**{"Email": "keep@example.com"})
        self.run_import([cust("C1", "Pat", "Hayes", **{"Mobile Number": "", "Email": ""})], [hjob("100", "Pat Hayes")])
        c.refresh_from_db()
        self.assertEqual((c.phone, c.email), ("501-555-0101", "keep@example.com"))

    def test_only_the_missing_one_is_filled(self):
        c = self.first_import(**{"Email": ""})
        self.run_import([cust("C1", "Pat", "Hayes", **{"Mobile Number": "5015550101", "Email": "pat@example.com"})], [hjob("100", "Pat Hayes")])
        c.refresh_from_db()
        self.assertEqual(c.email, "pat@example.com")

    def test_the_review_page_counts_what_would_be_filled_and_the_result_says_what_was(self):
        self.first_import(**{"Mobile Number": "", "Email": ""})
        imp = self.imp([cust("C1", "Pat", "Hayes", **{"Mobile Number": "5015550199", "Email": "pat@example.com"})], [hjob("100", "Pat Hayes")])
        self.assertEqual((imp.summary["fill_phone"], imp.summary["fill_email"]), (1, 1))
        from django.test import override_settings
        with override_settings(HCP_IMPORT_SYNC=True):
            hcp.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.result["phones_filled"], imp.result["emails_filled"]), (1, 1))

    def test_a_customer_linked_by_phone_gets_a_missing_email(self):
        existing = Contact.objects.create(name="Pat Hayes", phone="501-555-0101")
        self.run_import([cust("C1", "Pat", "Hayes", **{"Email": "pat@example.com"})], [hjob("100", "Pat Hayes")])
        existing.refresh_from_db()
        self.assertEqual((existing.hcp_id, existing.email), ("C1", "pat@example.com"))


class ColumnNames(HcpBase):
    def parsed(self, cols, rows):
        return hcp.parse_customers(stream(csv_text(cols, rows)))

    def test_other_column_names_are_read(self):
        cols = [c for c in CUST_COLS if c not in ("Mobile Number", "Email")] + ["Mobile Phone", "E-mail"]
        out = self.parsed(cols, [cust("C1", "Pat", "Hayes", **{"Mobile Phone": "5015550101", "E-mail": "pat@example.com"})])
        self.assertEqual((out[0]["mobile"], out[0]["email"]), ("5015550101", "pat@example.com"))

    def test_the_first_column_with_something_in_it_wins(self):
        cols = CUST_COLS + ["Work Phone"]
        out = self.parsed(cols, [cust("C1", "Pat", "Hayes", **{"Mobile Number": "", "Work Phone": "5015550111"})])
        self.assertEqual(out[0]["work"], "5015550111")

    def test_found_columns_are_reported(self):
        out = self.parsed(CUST_COLS, [cust("C1", "Pat", "Hayes")])
        self.assertEqual(out.columns, {"mobile", "home", "email", "company"})

    def test_a_file_with_no_phone_or_email_column_is_called_out_on_review(self):
        cols = [c for c in CUST_COLS if c not in ("Mobile Number", "Home Number", "Email")]
        imp = hcp.build_import(self.boss, stream(csv_text(cols, [cust("C1", "Pat", "Hayes")])), stream(csv_text(JOB_COLS, [hjob("100", "Pat Hayes")])))
        self.assertTrue(imp.summary["no_phone_column"])
        self.assertTrue(imp.summary["no_email_column"])
        from django.urls import reverse
        self.client.force_login(self.boss)
        html = self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode()
        self.assertIn("No phone column found", html)
        self.assertIn("No email column found", html)

    def test_a_normal_file_has_no_missing_column_warning(self):
        imp = self.imp([cust("C1", "Pat", "Hayes")], [hjob("100", "Pat Hayes")])
        from django.urls import reverse
        self.client.force_login(self.boss)
        self.assertNotIn("column found", self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode())
        self.assertFalse(imp.summary["no_phone_column"])
        self.assertFalse(imp.summary["no_email_column"])


class HeaderStyle(HcpBase):
    def test_capitals_spaces_and_underscores_do_not_matter(self):
        cols = ["First Name", "Last Name", "Display Name", "mobile number", "EMAIL", "Additional Email", "Company Name", "ID", "Customer Type",
                "Address 1 Street line 1", "Address 1 City", "Address 1 State", "Address 1 Postal Code"]
        row = {"ID": "C9", "First Name": "Pat", "Last Name": "Hayes", "Display Name": "Pat Hayes", "mobile number": "5015550101", "EMAIL": "",
               "Additional Email": "extra@example.com", "Company Name": "Hayes Roofing", "Customer Type": "business",
               "Address 1 Street line 1": "12 Oak St", "Address 1 City": "Little Rock", "Address 1 State": "AR", "Address 1 Postal Code": "72205"}
        out = hcp.parse_customers(stream(csv_text(cols, [row])))
        self.assertEqual((out[0]["mobile"], out[0]["email"], out[0]["company"]), ("5015550101", "extra@example.com", "Hayes Roofing"))
        self.assertEqual(out[0]["addresses"][0]["s"], "12 Oak St")

    def test_the_main_email_wins_over_the_additional_one(self):
        cols = CUST_COLS + ["Additional Email"]
        out = hcp.parse_customers(stream(csv_text(cols, [cust("C1", "Pat", "Hayes", **{"Email": "main@example.com", "Additional Email": "extra@example.com"})])))
        self.assertEqual(out[0]["email"], "main@example.com")

    def test_a_missing_required_column_still_fails_clearly(self):
        with self.assertRaises(hcp.ImportFileError):
            hcp.parse_customers(stream(csv_text(["First Name"], [{"First Name": "Pat"}])))
