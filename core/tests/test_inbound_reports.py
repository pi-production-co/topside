"""Tests: roof measurement report PDFs arriving at Topside's inbound web address (core/inbox_views.py inbound, core/measurement_inbox.py from_inbound), and the email page's explanation of the options. Made-up addresses only."""
# ruff: noqa
import base64
import json
from email.message import EmailMessage
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from ..models import MeasurementInbox, MeasurementReport
from .test_measurement_inbox import Base, make_pdf


class Inbound(Base):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict("os.environ", {"CRM_INBOUND_SECRET": "s3cret"})
        self.env.start()
        self.url = reverse("inbound_email", args=["s3cret"])
        self.job1 = self.job("estimate", name="Pat", address="100 Example St")

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def post_json(self, payload, **extra):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json", **extra)

    def b64(self, data):
        return base64.b64encode(data).decode()

    def test_a_postmark_style_json_post_with_a_base64_attachment(self):
        payload = {"From": "Roofr <no-reply@roofr.com>", "Subject": "Your report", "MessageID": "<m1>", "TextBody": "Your roof report is ready.",
                   "Attachments": [{"Name": "report.pdf", "Content": self.b64(self.roofr_pdf()), "ContentType": "application/pdf"}]}
        r = self.post_json(payload)
        self.assertEqual((r.status_code, r.json()["ok"], r.json()["reports"]), (200, True, 1))
        item = MeasurementInbox.objects.get()
        self.assertEqual((item.source, item.status, item.provider, item.subject), ("email", "attached", "roofr", "Your report"))
        self.assertEqual(MeasurementReport.objects.get(job=self.job1).provider, "roofr")

    def test_the_same_report_posted_twice_is_taken_once(self):
        payload = {"From": "x@roofr.com", "Subject": "s", "TextBody": "t", "Attachments": [{"Name": "r.pdf", "Content": self.b64(self.roofr_pdf()), "ContentType": "application/pdf"}]}
        self.assertEqual(self.post_json(payload).json()["reports"], 1)
        self.assertNotIn("reports", self.post_json(payload).json())
        self.assertEqual(MeasurementInbox.objects.count(), 1)

    def test_a_form_post_with_the_pdf_as_a_file_sendgrid_and_mailgun_style(self):
        r = self.client.post(self.url, {"from": "Roofr <no-reply@roofr.com>", "subject": "Report", "text": "hi", "attachment1": SimpleUploadedFile("report.pdf", self.roofr_pdf(), content_type="application/pdf")})
        self.assertEqual(r.json()["reports"], 1)
        self.assertEqual(MeasurementReport.objects.get(job=self.job1).provider, "roofr")

    def test_the_whole_email_as_text_sendgrid_raw_or_a_cloudflare_worker(self):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m["Message-ID"] = "RoofOrders <x@rooforders.example>", "info@example.com", "Order done", "<raw1>"
        m.set_content("Your report is attached.")
        m.add_attachment(self.rooforders_pdf(), maintype="application", subtype="pdf", filename="Roof Report.pdf")
        r = self.client.post(self.url, {"email": m.as_string(), "from": "x@rooforders.example", "subject": "Order done"})
        self.assertEqual(r.json().get("reports"), 1)
        self.assertEqual(MeasurementInbox.objects.get().provider, "rooforders")

    def test_only_recognised_pdfs_are_kept_and_nothing_else_is_saved(self):
        payload = {"From": "x@y.example", "Subject": "s", "TextBody": "t", "Attachments": [
            {"Name": "price list.pdf", "Content": self.b64(make_pdf(["Price list"])), "ContentType": "application/pdf"},
            {"Name": "photo.png", "Content": self.b64(b"\x89PNG....."), "ContentType": "image/png"}]}
        r = self.post_json(payload)
        self.assertEqual(r.json(), {"ok": True, "stored": False})
        self.assertFalse(MeasurementInbox.objects.exists())

    def test_odd_attachment_data_never_breaks_taking_in_the_message(self):
        for attachments in ("not a list", [None, 5, {"Name": "a.pdf", "Content": 12}, {"Name": "b.pdf", "Content": "!!!not base64!!!"}, {"Name": "c.pdf"}]):
            r = self.post_json({"From": "x@y.example", "Subject": "s", "TextBody": "t", "Attachments": attachments})
            self.assertEqual((r.status_code, r.json()["ok"]), (200, True))
        self.assertFalse(MeasurementInbox.objects.exists())

    def test_a_post_with_a_big_text_part_is_still_read_because_attachments_make_posts_big(self):
        payload = {"From": "x@roofr.com", "Subject": "s", "TextBody": "x" * 3_000_000,
                   "Attachments": [{"Name": "r.pdf", "Content": self.b64(self.roofr_pdf()), "ContentType": "application/pdf"}]}
        self.assertEqual(self.post_json(payload).json()["reports"], 1)

    def test_an_enormous_post_is_refused_and_a_bad_body_is_a_400(self):
        r = self.client.post(self.url, "{}", content_type="application/json", CONTENT_LENGTH=str(60 * 1024 * 1024))
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self.client.post(self.url, "not json", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(self.url, "[1, 2]", content_type="application/json").status_code, 400)

    def test_the_wrong_secret_still_gets_nothing(self):
        r = self.client.post(reverse("inbound_email", args=["wrong"]), json.dumps({"Attachments": [{"Name": "r.pdf", "Content": self.b64(self.roofr_pdf())}]}), content_type="application/json")
        self.assertEqual(r.status_code, 404)
        self.assertFalse(MeasurementInbox.objects.exists())


class EmailPage(Base):
    def test_the_page_explains_the_options_and_the_one_mailbox_setup_and_the_forwarding_steps(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("email_inbox"))
        self.assertContains(r, 'id="ei-choose"')
        self.assertContains(r, "how much of your email does Topside get")
        self.assertContains(r, "only the company mailbox")
        self.assertContains(r, "Test-ApplicationAccessPolicy")
        self.assertContains(r, 'id="ei-forward"')
        self.assertContains(r, "Add recipients to the Bcc box")
        self.assertContains(r, "no mailbox access at all")
        self.assertContains(r, 'id="ei-graph"')
