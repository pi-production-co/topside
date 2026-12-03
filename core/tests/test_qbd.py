"""Tests: QuickBooks Desktop link, read-only stage (the Web Connector conversation, the queue, safety rules, the setup page)."""
# ruff: noqa
import re
from datetime import timedelta
from xml.sax.saxutils import escape

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd
from ..models import ChangeLog, QbdJob, QbdRecord, QbdSession
from .common import *      # noqa
from .test_posting_customers import CustomerBase

NSURI = "http://developer.intuit.com/"


def soap(method, **args):
    inner = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
    return f'<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><{method} xmlns="{NSURI}">{inner}</{method}></soap:Body></soap:Envelope>'


HCP = '<?xml version="1.0"?><QBXML><QBXMLMsgsRs><HostQueryRs statusCode="0"><HostRet><ProductName>QuickBooks Enterprise Solutions: Contractor 24.0</ProductName><MajorVersion>34</MajorVersion><MinorVersion>0</MinorVersion><SupportedQBXMLVersion>15.0</SupportedQBXMLVersion><SupportedQBXMLVersion>16.0</SupportedQBXMLVersion></HostRet></HostQueryRs></QBXMLMsgsRs></QBXML>'


def rs(tag, rows="", code="0", msg="Status OK", extra=""):
    return f'<?xml version="1.0" ?><QBXML><QBXMLMsgsRs><{tag}Rs requestID="1" statusCode="{code}" statusSeverity="Info" statusMessage="{msg}"{extra}>{rows}</{tag}Rs></QBXMLMsgsRs></QBXML>'


def acct(i, name, typ="Bank", num=""):
    return f"<AccountRet><ListID>80000{i}-1</ListID><EditSequence>1{i}</EditSequence><Name>{name}</Name><FullName>{name}</FullName><IsActive>true</IsActive><AccountType>{typ}</AccountType><AccountNumber>{num}</AccountNumber></AccountRet>"


class QbdBase(CustomerBase):
    def setUp(self):
        super().setUp()
        self.pw = qbd.reset_password(self.owner)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, company_file="", refresh_hours=0)

    def call(self, method, **args):
        r = self.client.post(reverse("qbd_service"), soap(method, **args), content_type="text/xml")
        self.assertEqual(r.status_code, 200, r.content)
        return r.content.decode()

    def result(self, text):
        return re.findall(r"<(?:string|\w+Result)[^>]*>(.*?)</", text)

    def login(self):
        out = self.call("authenticate", strUserName="topside", strPassword=self.pw)
        return re.findall(r"<string>(.*?)</string>", out)

    def send(self, ticket, hcp=""):
        out = self.call("sendRequestXML", ticket=ticket, strHCPResponse=hcp, strCompanyFileName="", qbXMLCountry="US", qbXMLMajorVers="16", qbXMLMinorVers="0")
        m = re.search(r"<sendRequestXMLResult>(.*?)</sendRequestXMLResult>", out, re.S)
        return (m.group(1) if m else "").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')

    def reply(self, ticket, xml, hresult="", message=""):
        out = self.call("receiveResponseXML", ticket=ticket, response=xml, hresult=hresult, message=message)
        return int(re.search(r"<receiveResponseXMLResult>(-?\d+)<", out).group(1))


class AuthTests(QbdBase):
    def test_no_work_means_none_and_wrong_passwords_are_refused(self):
        t, flag = self.login()
        self.assertEqual(flag, "none")
        self.assertTrue(t)
        out = self.call("authenticate", strUserName="topside", strPassword="nope")
        self.assertEqual(re.findall(r"<string>(.*?)</string>", out), ["", "nvu"])
        out = self.call("authenticate", strUserName="other", strPassword=self.pw)
        self.assertIn("nvu", out)

    def test_lockout_after_repeated_failures_then_right_password_is_also_refused(self):
        for _ in range(qbd.LOCKOUT_AFTER):
            self.call("authenticate", strUserName="topside", strPassword="bad")
        self.assertEqual(self.login()[1], "nvu")
        lk = qbd.link()
        lk.last_failed_signin = timezone.now() - qbd.LOCKOUT_FOR - timedelta(minutes=1)
        lk.save()
        self.assertTrue(self.login()[0])

    def test_off_means_turned_away(self):
        qbd.save_settings(self.owner, username="topside", enabled=False, read_only=True, company_file="")
        self.assertEqual(self.login()[1], "nvu")

    def test_password_is_stored_hashed(self):
        self.assertNotIn(self.pw, qbd.link().password_hash)
        self.assertNotIn(self.pw, qbd.qwc_file("https://x.example"))

    def test_only_owner_changes_setup(self):
        with self.assertRaises(PermissionDenied):
            qbd.reset_password(self.bookie)
        with self.assertRaises(PermissionDenied):
            qbd.save_settings(self.bookie, username="x" * 5, enabled=False, read_only=True, company_file="")
        with self.assertRaises(ValidationError):
            qbd.save_settings(self.owner, username="bad name!", enabled=False, read_only=True, company_file="")


class ConversationTests(QbdBase):
    def test_full_read_run_with_iterator(self):
        qbd.enqueue_reads(self.owner)
        t, flag = self.login()
        self.assertEqual(flag, "")
        req = self.send(t, HCP)
        self.assertIn('<?qbxml version="16.0"?>', req)
        self.assertIn("CompanyQueryRq", req)
        self.assertEqual(qbd.link().qb_product, "QuickBooks Enterprise Solutions: Contractor 24.0 34.0")
        self.assertIn("16.0", qbd.link().qbxml_supported)
        pct = self.reply(t, rs("CompanyQuery", "<CompanyRet><CompanyName>P.I. Roofing</CompanyName></CompanyRet>"))
        self.assertTrue(0 < pct < 100)
        self.assertEqual(qbd.link().qb_company, "P.I. Roofing")
        req = self.send(t)
        self.assertIn('AccountQueryRq', req)
        self.assertNotIn("iterator", req)                    # QuickBooks answers "error parsing the XML" (0x80040400) to an iterator on the chart of accounts
        self.assertNotIn("MaxReturned", req)
        self.assertIn("<ActiveStatus>All</ActiveStatus>", req)
        self.reply(t, rs("AccountQuery", acct(1, "Arvest Checking") + acct(2, "Sales", "Income", "4001") + acct(3, "Fuel", "Expense")))
        self.assertEqual(QbdRecord.objects.filter(kind="account").count(), 3)
        self.assertEqual(QbdRecord.objects.get(full_name="Sales").number, "4001")
        self.assertEqual(QbdRecord.objects.get(full_name="Sales").detail, "Income")
        # customers (a job has a parent), vendors, items of mixed types
        self.send(t)
        self.reply(t, rs("CustomerQuery", "<CustomerRet><ListID>C1</ListID><EditSequence>1</EditSequence><Name>Smith</Name><FullName>Smith</FullName></CustomerRet>"
                                       "<CustomerRet><ListID>C2</ListID><EditSequence>1</EditSequence><Name>Re-roof</Name><FullName>Smith:Re-roof</FullName><ParentRef><FullName>Smith</FullName></ParentRef><SalesRepRef><FullName>SR</FullName></SalesRepRef></CustomerRet>"))
        self.assertEqual(QbdRecord.objects.get(list_id="C2").rep, "SR")                       # r395: each job's Rep is kept
        req = self.send(t)
        self.assertIn("SalesRepQueryRq", req)
        self.assertNotIn("iterator", req)
        self.reply(t, rs("SalesRepQuery", "<SalesRepRet><ListID>R1</ListID><EditSequence>1</EditSequence><Initial>SR</Initial><IsActive>true</IsActive><SalesRepEntityRef><FullName>Sam Reyes</FullName></SalesRepEntityRef></SalesRepRet>"))
        self.assertEqual((QbdRecord.objects.get(kind="salesrep").full_name, QbdRecord.objects.get(kind="salesrep").detail), ("SR", "Sam Reyes"))
        self.send(t)
        self.reply(t, rs("VendorQuery", "<VendorRet><ListID>V1</ListID><EditSequence>1</EditSequence><Name>ABC Supply</Name><IsActive>false</IsActive></VendorRet>"))
        self.send(t)
        self.reply(t, rs("UnitOfMeasureSetQuery", "<UnitOfMeasureSetRet><ListID>US1</ListID><Name>Roofing</Name><BaseUnit><Name>Each</Name><Abbreviation>ea</Abbreviation></BaseUnit></UnitOfMeasureSetRet>"))
        self.assertEqual(QbdRecord.objects.get(kind="unitset").units, "Each|ea")
        self.send(t)
        last = self.reply(t, rs("ItemQuery", "<ItemServiceRet><ListID>I1</ListID><EditSequence>1</EditSequence><Name>Labor</Name><FullName>Labor</FullName></ItemServiceRet>"
                                              "<ItemInventoryRet><ListID>I2</ListID><EditSequence>1</EditSequence><Name>Shingle</Name><FullName>Shingle</FullName></ItemInventoryRet>"))
        self.assertEqual(last, 100)
        self.assertEqual(self.send(t), "")
        self.assertEqual(QbdRecord.objects.get(list_id="C2").parent_name, "Smith")
        self.assertFalse(QbdRecord.objects.get(list_id="V1").active)
        self.assertEqual(sorted(QbdRecord.objects.filter(kind="item").values_list("detail", flat=True)), ["Inventory", "Service"])
        self.assertIn("OK", self.call("closeConnection", ticket=t))
        self.assertFalse(QbdSession.objects.filter(ticket=t).exists())
        self.assertFalse(QbdJob.objects.exclude(status="done").exists())
        # running it again updates rather than duplicates
        qbd.enqueue_reads(self.owner)
        t, _ = self.login()
        self.send(t)
        self.reply(t, rs("CompanyQuery", "<CompanyRet><CompanyName>P.I. Roofing</CompanyName></CompanyRet>"))
        self.send(t)
        self.reply(t, rs("AccountQuery", acct(1, "Arvest Checking"), extra=' iteratorRemainingCount="0"'))
        self.assertEqual(QbdRecord.objects.filter(kind="account").count(), 3)

    def test_quickbooks_error_fails_that_job_and_goes_on(self):
        qbd.enqueue_reads(self.owner)
        t, _ = self.login()
        self.send(t)
        self.reply(t, rs("CompanyQuery", code="3250", msg="This feature is not enabled"))
        j = QbdJob.objects.get(kind="company")
        self.assertEqual(j.status, "failed")
        self.assertIn("3250", j.error)
        self.assertIn("AccountQueryRq", self.send(t))

    def test_hresult_stops_the_session_and_getlasterror_says_why(self):
        qbd.enqueue_reads(self.owner)
        t, _ = self.login()
        self.send(t)
        self.assertEqual(self.reply(t, "", hresult="0x80040408", message="Could not start QuickBooks"), -1)
        self.assertIn("Could not start QuickBooks", self.call("getLastError", ticket=t))
        self.assertEqual(QbdJob.objects.get(kind="company").status, "failed")

    def test_unknown_ticket_gets_nothing(self):
        self.assertEqual(self.send("bogus"), "")
        self.assertEqual(self.reply("bogus", rs("CompanyQuery")), -1)

    def test_a_request_goes_out_once_and_a_dead_session_is_retried_for_reads(self):
        qbd.enqueue_reads(self.owner)
        t, _ = self.login()
        first = self.send(t)
        self.assertIn("CompanyQueryRq", first)
        self.assertNotIn("CompanyQueryRq", self.send(t))       # not handed out twice
        QbdJob.objects.filter(kind="company").update(sent_at=timezone.now() - timedelta(hours=1))
        self.login()
        self.assertEqual(QbdJob.objects.get(kind="company").status, "queued")

    def test_cannot_queue_twice_while_work_is_waiting(self):
        qbd.enqueue_reads(self.owner)
        with self.assertRaises(ValidationError):
            qbd.enqueue_reads(self.owner)


class SafetyAndPageTests(QbdBase):
    def test_document_type_declarations_are_refused(self):
        bad = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><serverVersion xmlns="http://developer.intuit.com/"/></soap:Body></soap:Envelope>'
        r = self.client.post(reverse("qbd_service"), bad, content_type="text/xml")
        self.assertEqual(r.status_code, 400)
        r = self.client.post(reverse("qbd_service"), "not xml", content_type="text/xml")
        self.assertEqual(r.status_code, 400)
        r = self.client.get(reverse("qbd_service"))           # the Web Connector checks the certificate with a plain GET, which must succeed
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(qbd.link().owner_id, r.content.decode())
        self.assertEqual(self.client.put(reverse("qbd_service")).status_code, 405)

    def test_hostile_response_does_not_break_the_job(self):
        qbd.enqueue_reads(self.owner)
        t, _ = self.login()
        self.send(t)
        self.reply(t, '<!DOCTYPE x [<!ENTITY a "b">]><QBXML/>')
        self.assertEqual(QbdJob.objects.get(kind="company").status, "failed")

    def test_qwc_file(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_qwc"))
        text = r.content.decode()
        self.assertIn("<IsReadOnly>true</IsReadOnly>", text)
        self.assertIn("https://testserver/qbd/service/", text)
        self.assertIn("<UserName>topside</UserName>", text)
        self.assertIn("<QBType>QBFS</QBType>", text)
        self.assertIn("<CertURL>https://testserver/qbd/service/</CertURL>", text)
        self.assertIn("<AppID></AppID>", text)                  # the Web Connector refuses a file without an AppID, even an empty one
        names = re.findall(r"<(\w+)>", text)
        for need in ("AppName", "AppID", "AppURL", "AppDescription", "AppSupport", "UserName", "OwnerID", "FileID", "QBType"):
            self.assertIn(need, names)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, company_file="")
        self.assertNotIn("IsReadOnly", qbd.qwc_file("https://x.example"))

    def test_page_and_permissions(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_link")), "Run the read-only check")
        r = self.client.post(reverse("qbd_link"), {"action": "password"}, follow=True)
        self.assertContains(r, "shown once")
        r = self.client.post(reverse("qbd_link"), {"action": "check"}, follow=True)
        self.assertTrue(QbdJob.objects.filter(kind="accounts").exists())
        self.assertTrue(ChangeLog.objects.filter(model="qbdlink").exists())
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.get(reverse("qbd_link")).status_code, 200)
        self.assertEqual(self.client.post(reverse("qbd_link"), {"action": "password"}).status_code, 403)
        self.client.force_login(self.staffer("accountant"))
        self.assertEqual(self.client.get(reverse("qbd_link")).status_code, 200)
        self.client.force_login(self.staffer("laborer"))
        self.assertEqual(self.client.get(reverse("qbd_link")).status_code, 403)
        self.assertEqual(self.client.get(reverse("qbd_qwc")).status_code, 403)


def crow(i, name):
    return f"<CustomerRet><ListID>90000{i}-1</ListID><EditSequence>1</EditSequence><Name>{name}</Name><FullName>{name}</FullName><IsActive>true</IsActive></CustomerRet>"


class RepeatingListTests(QbdBase):
    """r296: a list that QuickBooks keeps repeating is stopped, and the rest of the queue gets its turn."""

    def start(self):
        qbd.enqueue_reads(None)
        t, _ = self.login()
        return t

    def test_same_batch_stops_the_list_and_the_other_lists_still_arrive(self):
        t = self.start()
        self.send(t, HCP)
        self.reply(t, rs("CompanyQuery", "<CompanyRet><CompanyName>X</CompanyName></CompanyRet>"))
        self.send(t)
        self.reply(t, rs("AccountQuery", acct(1, "Checking"), extra=' iteratorRemainingCount="0"'))
        same = rs("CustomerQuery", crow(1, "Pat") + crow(2, "Lee"), extra=' iteratorRemainingCount="5" iteratorID="{LOOP}"')
        for _ in range(6):
            if not self.send(t):
                break
            self.reply(t, same)
            if QbdJob.objects.filter(kind="customers", error__startswith="Stopped:").exists():
                break                                       # the list has stopped; the rest of the lists are not part of this test
        stopped = QbdJob.objects.filter(kind="customers", error__startswith="Stopped:")
        self.assertEqual(stopped.count(), 1)
        self.assertIn("same 2 customers", stopped.first().error)
        self.assertEqual(QbdJob.objects.filter(kind="customers").count(), 2)          # the start and one repeat, then it stops
        self.assertFalse(QbdJob.objects.filter(status="queued", body__contains="Continue").exists())
        self.assertEqual(QbdRecord.objects.filter(kind="account").count(), 1)

    def test_a_count_that_does_not_fall_stops_the_list(self):
        t = self.start()
        self.send(t, HCP)
        self.reply(t, rs("CompanyQuery", "<CompanyRet><CompanyName>X</CompanyName></CompanyRet>"))
        self.send(t)
        self.reply(t, rs("AccountQuery", acct(1, "Checking"), extra=' iteratorRemainingCount="0"'))
        for i in range(4):                                  # new records each time, but 9 still to come every time
            if not self.send(t):
                break
            self.reply(t, rs("CustomerQuery", crow(10 + i * 2, f"A{i}") + crow(11 + i * 2, f"B{i}"), extra=' iteratorRemainingCount="9" iteratorID="{R}"'))
        self.assertTrue(QbdJob.objects.filter(kind="customers", error__contains="stopped going down").exists())

    def test_a_list_that_ends_normally_is_untouched(self):
        t = self.start()
        self.send(t, HCP)
        self.reply(t, rs("CompanyQuery", "<CompanyRet><CompanyName>X</CompanyName></CompanyRet>"))
        self.send(t)
        self.reply(t, rs("AccountQuery", acct(1, "Checking"), extra=' iteratorRemainingCount="0"'))
        self.send(t)
        self.reply(t, rs("CustomerQuery", crow(1, "Pat"), extra=' iteratorRemainingCount="1" iteratorID="{OK}"'))
        self.send(t)
        self.reply(t, rs("CustomerQuery", crow(2, "Lee"), extra=' iteratorRemainingCount="0" iteratorID="{OK}"'))
        self.assertFalse(QbdJob.objects.filter(error__startswith="Stopped:").exists())
        self.assertEqual(QbdRecord.objects.filter(kind="customer").count(), 2)

    def test_owner_can_clear_what_is_waiting(self):
        qbd.enqueue_reads(None)
        n = qbd.clear_waiting(self.owner)
        self.assertEqual(n, len(qbd.READ_ORDER))
        self.assertFalse(QbdJob.objects.filter(status="queued").exists())
        self.assertTrue(QbdJob.objects.filter(error="Cleared by hand.").count() == len(qbd.READ_ORDER))
        self.client.force_login(self.owner)
        qbd.enqueue_reads(None)
        self.client.post(reverse("qbd_link"), {"action": "clear"})
        self.assertFalse(QbdJob.objects.filter(status="queued").exists())
