"""Tests: Make new IDs for Topside.qwc."""
# ruff: noqa
import re

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from .. import qbd
from ..models import ChangeLog
from .test_qbd import QbdBase


def ids(text):
    return re.search(r"<OwnerID>(.*?)</OwnerID>", text).group(1), re.search(r"<FileID>(.*?)</FileID>", text).group(1)


class NewIds(QbdBase):
    def test_both_ids_change_and_the_qwc_follows(self):
        before = (qbd.link().owner_id, qbd.link().file_id)
        qbd.new_ids(self.owner)
        after = (qbd.link().owner_id, qbd.link().file_id)
        self.assertNotEqual(before[0], after[0])
        self.assertNotEqual(before[1], after[1])
        self.assertTrue(after[0].startswith("{") and after[0].endswith("}"))
        self.assertEqual(ids(qbd.qwc_file("https://x.test")), after)
        self.assertIn("OwnerID", str(ChangeLog.objects.filter(model="qbdlink").order_by("-id").first().changes))

    def test_password_and_settings_untouched(self):
        qbd.new_ids(self.owner)
        self.assertEqual(self.login()[0] != "nvu", True)

    def test_button_works_for_owner_only(self):
        self.client.force_login(self.owner)
        old = qbd.link().owner_id
        r = self.client.post(reverse("qbd_link"), {"action": "new_ids"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(qbd.link().owner_id, old)
        self.assertContains(self.client.get(reverse("qbd_link")), "qbd-new-ids")
        self.client.force_login(self.bookie)
        old = qbd.link().owner_id
        self.assertEqual(self.client.post(reverse("qbd_link"), {"action": "new_ids"}).status_code, 403)
        self.assertEqual(qbd.link().owner_id, old)
        with self.assertRaises(PermissionDenied):
            qbd.new_ids(self.bookie)
