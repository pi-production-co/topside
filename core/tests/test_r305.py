"""Tests: very long QuickBooks lists (r305)."""
# ruff: noqa
import xml.etree.ElementTree as ET
from django.test import SimpleTestCase, TestCase

from .. import qbd
from ..models import QbdRecord


def rows(n, tag="Z"):
    return ET.fromstring("<CustomerQueryRs>" + "".join(
        f"<CustomerRet><ListID>{i}-1</ListID><EditSequence>1</EditSequence><Name>Cust {tag}{i}</Name><FullName>Cust {tag}{i}</FullName><IsActive>true</IsActive></CustomerRet>" for i in range(n)) + "</CustomerQueryRs>")


class LongLists(TestCase):
    def test_a_batch_is_saved_and_a_second_pass_updates_instead_of_duplicating(self):
        self.assertEqual(qbd._store("customers", rows(500)), 500)
        self.assertEqual(QbdRecord.objects.filter(kind="customer").count(), 500)
        self.assertEqual(qbd._store("customers", rows(500, "Y")), 500)
        self.assertEqual(QbdRecord.objects.filter(kind="customer").count(), 500)
        self.assertEqual(QbdRecord.objects.get(kind="customer", list_id="7-1").full_name, "Cust Y7")

    def test_the_batch_limit_allows_a_list_of_ninety_thousand(self):
        self.assertGreaterEqual(qbd.MAX_BATCHES * qbd.BATCH, 100_000)


class OddCharacters(SimpleTestCase):
    def test_a_control_character_in_one_name_does_not_lose_the_batch(self):
        for bad in ("&#x1F;", "&#31;", "&#0;", "\x0b"):
            root = qbd.parse_xml(f"<R><CustomerRet><FullName>Bad{bad}Name &amp; Co &#233; &#x41;</FullName></CustomerRet></R>")
            self.assertEqual(root.findtext(".//FullName"), "Bad Name & Co é A")
