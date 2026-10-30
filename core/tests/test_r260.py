"""Tests: property managers with many addresses in the Housecall Pro import (r260)."""
# ruff: noqa
from .common import HcpBase, cust, hjob, hcp


class ManyProperties(HcpBase):
    def test_a_customer_with_forty_addresses_keeps_all_of_them(self):
        jobs = [hjob(i + 1, "Hayes, Pat", address=f"{100 + i} Elm St, Conway, AR 72032") for i in range(40)]
        p = self.plan([cust("1", "Pat", "Hayes")], jobs)
        c = p["customers"][0]
        self.assertEqual(len(c["pr"]), 41)                       # their own address plus forty more
        self.assertEqual(len({j["p"] for j in p["jobs"]}), 40)  # every job points at its own address
        self.assertFalse(p["problems"].get("truncated_addresses"))

    def test_the_limit_is_far_above_what_a_property_manager_needs(self):
        self.assertGreaterEqual(hcp.MAX_PROPERTIES_PER_CUSTOMER, 200)
