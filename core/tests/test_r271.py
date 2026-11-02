"""Tests: signing online with a drawn signature (core/esign.py)."""
# ruff: noqa
import base64
import io
import shutil
import tempfile

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from .. import esign
from ..models import BrandSettings, Contact, Estimate, JobFile, PaperSignature, SignedPaper
from . import test_change_orders as tco
from .common import ShareBase

TMP = tempfile.mkdtemp()


def sig(w=300, h=100, draw=True):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if draw:
        d = ImageDraw.Draw(im)
        d.line([(10, 80), (80, 20), (150, 80), (240, 30)], fill=(10, 10, 10, 255), width=5)
    b = io.BytesIO()
    im.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


@override_settings(MEDIA_ROOT=TMP, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class EstimateSigning(ShareBase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    def accept(self, **kw):
        d = {"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"}
        d.update(kw)
        return self.post(d, REMOTE_ADDR="203.0.113.9")

    def test_page_has_the_pad(self):
        r = self.get()
        self.assertContains(r, 'class="sigpad"')
        self.assertContains(r, "legal signature")

    def test_signed_accept_files_a_pdf_and_emails_it(self):
        Contact.objects.filter(pk=self.job.primary_contact_id).update(email="pat@example.com")
        self.accept(signature=sig())
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")
        paper = SignedPaper.objects.get()
        self.assertEqual(paper.kind, "estimate")
        self.assertEqual(len(paper.doc_hash), 64)
        self.assertIn(self.est.lines.first().description, paper.doc_text)
        s = paper.signatures.get()
        self.assertEqual((s.name, s.ip, s.role), ("Pat Customer", "203.0.113.9", "customer"))
        f = JobFile.objects.get(pk=paper.pdf_id)
        self.assertEqual(f.kind, "contract")
        data = f.file.read()
        self.assertTrue(data.startswith(b"%PDF"))
        sent = [m for m in mail.outbox if m.attachments]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].to, ["pat@example.com"])
        self.assertIsNotNone(SignedPaper.objects.get().emailed_at)

    def test_unsigned_accept_still_works_when_not_required(self):
        self.accept()
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")
        self.assertEqual(SignedPaper.objects.count(), 0)

    def test_required_blocks_unsigned_and_blank_pads(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"require_signature": True})
        self.assertContains(self.accept(), "draw your signature")
        self.assertContains(self.accept(signature=sig(draw=False)), "draw the signature")
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "sent")
        self.accept(signature=sig())
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")

    def test_junk_signature_data_refused(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"require_signature": True})
        for bad in ("data:text/html;base64,PGI+", "data:image/png;base64,@@@@", "hello"):
            self.assertContains(self.accept(signature=bad), "did not come through")
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "sent")

    def test_second_signer(self):
        self.accept(signature=sig(), cosigner_name="Sam Customer", cosigner_signature=sig())
        names = list(PaperSignature.objects.values_list("name", "role"))
        self.assertEqual(names, [("Pat Customer", "customer"), ("Sam Customer", "cosigner")])

    def test_half_filled_second_signer_refused(self):
        self.assertContains(self.accept(signature=sig(), cosigner_name="Sam"), "second signer")
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "sent")

    def test_pdf_failure_never_undoes_the_acceptance(self):
        from unittest import mock
        with mock.patch("core.esign._pdf", side_effect=RuntimeError("boom")):
            self.accept(signature=sig())
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")

    def test_hash_changes_with_the_wording(self):
        c = esign.estimate_content(self.est)
        a = esign.text_of(c)
        c["total"] = "$1.00"
        self.assertNotEqual(a, esign.text_of(c))


@override_settings(MEDIA_ROOT=TMP, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ChangeOrderSigning(tco.Base):
    def test_customer_signs_a_change_order(self):
        c = self.make(send=True)
        self.client.logout()
        url = reverse("change_order_public", args=[c.share_token])
        self.assertContains(self.client.get(url), 'class="sigpad"')
        self.client.post(url, {"action": "approve", "name": "Pat Smith", "agree": "1", "signature": sig()}, follow=True)
        paper = SignedPaper.objects.get()
        self.assertEqual(paper.kind, "change_order")
        self.assertEqual(paper.signatures.get().name, "Pat Smith")
        self.assertTrue(JobFile.objects.get(pk=paper.pdf_id).file.read().startswith(b"%PDF"))

    def test_required_signature_blocks_approval(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"require_signature": True})
        c = self.make(send=True)
        self.client.logout()
        r = self.client.post(reverse("change_order_public", args=[c.share_token]), {"action": "approve", "name": "Pat Smith", "agree": "1"}, follow=True)
        self.assertContains(r, "draw your signature")
        c.refresh_from_db()
        self.assertEqual(c.status, "sent")

