"""
Importing leads: a spreadsheet (CSV), pasted rows, or a Google Sheet or Doc, into the Prospects list.

  read_source(...)      turn what the person gave us into text (a CSV file, pasted rows, or a Google link)
  parse(text)           text -> (headers, rows)           comma, tab, semicolon or pipe separated; first row is the headers
  guess_mapping(h)      which column is the name, phone, email...
  plan(...)             decide what would happen to every row, without saving anything
  commit(...)           save the new ones as Prospects, tagged with a batch so the import can be undone

Business lists (r377): a business column (Company, Business name, Opportunity...) is the Name and the person is the Contact person, as on customers;
Title, Type, Value and Priority have their own fields. A Rep column is matched to a salesperson by name, first name or initials (JJ).

Rules: a row needs a name and a phone or an email. People already on the Prospects list, already customers, or repeated in the file are skipped,
never duplicated. Imported people are NOT put on the automatic new-lead emails unless asked, and never get texts (texts need their own consent).
Pure data layer (no HTML) so it can be unit-tested. Reading a Google link is the only thing that goes out to the internet, and only to Google.
"""
import csv
import io
import re
import secrets
import urllib.error
import urllib.request

from django.db import transaction
from django.utils import timezone

from . import sms
from .models import Contact, Employee, Prospect, SequenceSend

MAX_BYTES = 2_000_000
MAX_ROWS = 5000
FIELDS = [
    ("name", "Business name (or the person's name)"), ("contact_person", "Contact person"), ("first_name", "Contact first name"), ("last_name", "Contact last name"),
    ("contact_title", "Title"), ("phone", "Phone"), ("email", "Email"), ("address", "Address"),
    ("city", "City"), ("state", "State"), ("zip_code", "Zip"), ("customer_type", "Type"), ("deal_value", "Value"), ("priority", "Priority"),
    ("source", "Source"), ("interest", "Looking for"), ("notes", "Notes"), ("assigned_to", "Rep (assigned to)"), ("follow_up_on", "Follow up on"),
]
FIELD_KEYS = [k for k, _ in FIELDS]
ALIASES = {
    "name": ["name", "full name", "fullname", "customer", "customer name", "lead", "lead name", "homeowner", "prospect",
             "business", "business name", "company", "company name", "opportunity", "organization", "organisation", "account", "account name"],
    "contact_person": ["contact", "contact name", "contact person", "point of contact", "poc", "attention", "attn"],
    "contact_title": ["title", "job title", "position", "role", "contact title"],
    "first_name": ["first name", "firstname", "first", "given name"],
    "last_name": ["last name", "lastname", "last", "surname", "family name"],
    "phone": ["phone", "phone number", "mobile", "mobile phone", "cell", "cell phone", "telephone", "tel", "primary phone", "contact number"],
    "email": ["email", "e-mail", "email address", "e mail"],
    "address": ["address", "addressee", "street", "street address", "property address", "site address", "job address", "location", "address 1", "address line 1"],
    "city": ["city", "town"],
    "state": ["state", "st", "province"],
    "zip_code": ["zip", "zip code", "zipcode", "postal", "postal code", "postcode"],
    "source": ["source", "lead source", "referral", "referred by", "how did you hear", "channel"],
    "interest": ["interest", "need", "looking for", "service", "job type", "project type", "request"],
    "customer_type": ["type", "customer type", "client type", "account type", "lead type", "company type", "category"],
    "deal_value": ["value", "deal value", "lead value", "job value", "estimated value", "size", "job size"],
    "priority": ["priority", "urgency", "rank", "temperature"],
    "notes": ["notes", "note", "comments", "comment", "details", "message", "description", "remarks"],
    "assigned_to": ["assigned", "assigned to", "rep", "sales rep", "estimator", "salesperson"],
    "follow_up_on": ["follow up", "follow-up", "follow up date", "follow-up date", "followup", "call back", "callback date", "next contact"],
}
STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL",
          "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME",
          "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
          "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
          "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
          "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC"}
BUSINESS = {"business", "business name", "company", "company name", "opportunity", "organization", "organisation", "account", "account name"}
LEVELS = (("high", ("high", "hot", "urgent", "top")), ("medium", ("medium", "med", "mid", "warm", "normal")), ("low", ("low", "cold")))
GOOGLE = re.compile(r"^https://docs\.google\.com/(spreadsheets|document)/d/([A-Za-z0-9_-]{20,})", re.I)
GID = re.compile(r"[#&?]gid=(\d{1,12})")
ALLOWED_HOST = re.compile(r"(^|\.)(google\.com|googleusercontent\.com)$")


class ImportError_(Exception):
    """Something the person can fix; the message is shown as-is."""


# --------------------------------------------------------------------------
# Getting the text
# --------------------------------------------------------------------------
def _decode(data):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class _SameGoogle(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlparse
        u = urlparse(newurl)
        if u.scheme != "https" or not ALLOWED_HOST.search(u.hostname or ""):
            raise urllib.error.URLError("redirected away from Google")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_get(url):
    """Bytes from a Google export address. Tests replace this."""
    opener = urllib.request.build_opener(_SameGoogle)
    req = urllib.request.Request(url, headers={"User-Agent": "Topside lead import"})
    with opener.open(req, timeout=20) as resp:
        return resp.read(MAX_BYTES + 1), resp.headers.get("Content-Type", "")


def google_export_url(link):
    m = GOOGLE.match((link or "").strip())
    if not m:
        raise ImportError_("That is not a Google Sheets or Google Docs link. It should start with https://docs.google.com/spreadsheets/ or https://docs.google.com/document/.")
    kind, doc_id = m.group(1).lower(), m.group(2)
    if kind == "spreadsheets":
        gid = GID.search(link)
        return f"https://docs.google.com/spreadsheets/d/{doc_id}/export?format=csv" + (f"&gid={gid.group(1)}" if gid else "")
    return f"https://docs.google.com/document/d/{doc_id}/export?format=txt"


def fetch_google(link):
    url = google_export_url(link)
    try:
        data, ctype = _http_get(url)
    except urllib.error.HTTPError:
        raise ImportError_(_PRIVATE)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ImportError_("Topside could not reach Google just now. Try again, or copy the rows and paste them in the box instead.")
    if len(data) > MAX_BYTES:
        raise ImportError_("That is too big to import in one go (over 2 MB). Split it into smaller files.")
    if "html" in (ctype or "").lower() or data[:15].lower().startswith((b"<!doctype html", b"<html")):
        raise ImportError_(_PRIVATE)
    return _decode(data)


_PRIVATE = ("Topside could not open that link. In Google, press Share and set General access to \"Anyone with the link\" (Viewer), then try again. "
            "Or, if it is private, select the rows, copy them, and paste them into the box below instead.")


def read_source(upload=None, pasted="", link=""):
    """Returns (text, label). Exactly one of the three is used, in this order: file, pasted, link."""
    if upload is not None:
        if getattr(upload, "size", 0) > MAX_BYTES:
            raise ImportError_("That file is too big to import in one go (over 2 MB). Split it into smaller files.")
        data = upload.read(MAX_BYTES + 1)
        if data[:2] == b"PK":
            raise ImportError_("That looks like an Excel file. In Excel choose Save As, CSV, then upload that. Or copy the rows and paste them in the box.")
        return _decode(data), getattr(upload, "name", "") or "a file"
    if (pasted or "").strip():
        if len(pasted) > MAX_BYTES:
            raise ImportError_("That is too much to paste in one go. Split it into smaller pieces.")
        return pasted, "pasted rows"
    if (link or "").strip():
        kind = "Google Sheet" if "/spreadsheets/" in link else "Google Doc"
        return fetch_google(link), kind
    raise ImportError_("Choose a file, paste some rows, or paste a Google link first.")


# --------------------------------------------------------------------------
# Reading the rows
# --------------------------------------------------------------------------
def parse(text):
    """-> (headers, rows) where rows are lists of strings. Raises ImportError_."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n ")
    if not text.strip():
        raise ImportError_("There is nothing to import: it is empty.")
    sample = "\n".join(text.split("\n")[:10])
    counts = {d: sample.count(d) for d in (",", "\t", ";", "|")}
    delim = max(counts, key=counts.get) if max(counts.values()) else ","
    if counts["\t"] and counts["\t"] >= counts[","]:
        delim = "\t"
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ImportError_("Only one row found. The first row should be the column names (like Name, Phone, Email) and the people go underneath.")
    headers = rows[0]
    width = len(headers)
    body = [(r + [""] * width)[:width] for r in rows[1:]]
    if len(body) > MAX_ROWS:
        raise ImportError_(f"That has {len(body):,} rows. Import up to {MAX_ROWS:,} at a time.")
    return headers, body


def _key(h):
    return re.sub(r"[^a-z0-9 ]+", " ", (h or "").lower()).strip()


def guess_mapping(headers):
    """{column index: field key} for the columns we recognise. Each field is used once."""
    used, out = set(), {}
    keys = [_key(h) for h in headers]
    for field, names in ALIASES.items():
        for i, k in enumerate(keys):
            if i not in out and field not in used and k in names:
                out[i] = field
                used.add(field)
                break
    if "name" in used and ("first_name" in used or "last_name" in used):
        for i, f in list(out.items()):
            if f == "name" and keys[i] not in BUSINESS:
                del out[i]                                    # first + last columns are clearer than a vague "name"; a business column stays the Name
    return out


# --------------------------------------------------------------------------
# Cleaning one value
# --------------------------------------------------------------------------
def clean_interest(value):
    v = (value or "").lower()
    if not v.strip():
        return ""
    for key, words in (("insurance", ("insurance", "storm", "hail", "claim", "wind")), ("repair", ("repair", "leak", "patch", "fix")),
                       ("commercial", ("commercial", "business", "flat", "tpo")), ("retail", ("replace", "new roof", "retail", "reroof", "re-roof", "roof"))):
        if any(w in v for w in words):
            return key
    return ""


def clean_level(value):
    """'High value', 'HOT', 'med' -> high / medium / low; '' when it says none of those."""
    words = set(re.findall(r"[a-z]+", (value or "").lower()))
    for key, names in LEVELS:
        if words & set(names):
            return key
    return ""


def staff_lookup(staff):
    """{lower-case name, unique first name or unique initials: employee} so a Rep column of 'Joel Jones', 'Joel' or 'JJ' finds the same person."""
    out, first, initials = {}, {}, {}
    for e in staff:
        words = e.name.lower().split()
        if not words:
            continue
        out[" ".join(words)] = e
        first.setdefault(words[0], []).append(e)
        initials.setdefault("".join(w[0] for w in words), []).append(e)
    for table in (first, initials):
        for k, es in table.items():
            if len(es) == 1:
                out.setdefault(k, es[0])
    return out


def clean_state(value):
    v = (value or "").strip()
    if len(v) == 2 and v.isalpha():
        return v.upper()
    return STATES.get(v.lower(), "")


def clean_date(value):
    v = (value or "").strip()
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return timezone.datetime.strptime(v, pattern).date()
        except ValueError:
            continue
    return None


def _row_dict(row, mapping):
    d = {}
    for i, field in mapping.items():
        if field in FIELD_KEYS and i < len(row):
            d[field] = row[i]
    first, last = d.pop("first_name", "").strip(), d.pop("last_name", "").strip()
    person = (first + " " + last).strip()
    if person:
        if (d.get("name") or "").strip():                  # a business with a named person: the person is who to ask for
            d["contact_person"] = (d.get("contact_person") or "").strip() or person
        else:
            d["name"] = person
    if not (d.get("name") or "").strip() and (d.get("contact_person") or "").strip():
        d["name"], d["contact_person"] = d["contact_person"], ""       # only a person: they are the lead
    return d


# --------------------------------------------------------------------------
# Deciding what happens
# --------------------------------------------------------------------------
def _existing():
    phones, emails = {}, {}
    for pk, phone, email in Prospect.objects.values_list("pk", "phone", "email"):
        if phone and sms.normalize(phone):
            phones.setdefault(sms.normalize(phone), "prospect")
        if email:
            emails.setdefault(email.lower(), "prospect")
    for phone, email in Contact.objects.values_list("phone", "email"):
        if phone and sms.normalize(phone):
            phones[sms.normalize(phone)] = "customer"
        if email:
            emails[email.lower()] = "customer"
    return phones, emails


def plan(rows, mapping, assign_all=None, source_all="", follow_up=None):
    """Every row's fate, saving nothing. -> list of {'n','data','status','reason'}; status is new, prospect, customer, repeat or invalid."""
    phones, emails = _existing()
    seen_p, seen_e = set(), set()
    staff = staff_lookup(Employee.objects.filter(active=True))
    out = []
    for n, row in enumerate(rows, start=2):                       # row 1 is the headers
        d = _row_dict(row, mapping)
        name = " ".join((d.get("name") or "").split())
        phone_raw, email = (d.get("phone") or "").strip(), (d.get("email") or "").strip()
        phone = sms.normalize(phone_raw) if phone_raw else ""
        bad_email = bool(email) and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email)
        if bad_email:
            email = ""
        extra = []                                                 # a Value or Priority the list words its own way is kept in the notes, not lost
        for key, label in (("deal_value", "Value"), ("priority", "Priority")):
            raw = " ".join((d.get(key) or "").split())
            if raw and not clean_level(raw):
                extra.append(f"{label}: {raw}")
        notes = "\n".join([x for x in [(d.get("notes") or "").strip()] if x] + extra)
        rep = " ".join((d.get("assigned_to") or "").lower().split())
        item = {"n": n, "status": "new", "reason": "", "data": {
            "name": name[:200], "contact_person": " ".join((d.get("contact_person") or "").split())[:200], "contact_title": " ".join((d.get("contact_title") or "").split())[:100],
            "customer_type": " ".join((d.get("customer_type") or "").split())[:60], "deal_value": clean_level(d.get("deal_value")), "priority": clean_level(d.get("priority")),
            "phone": phone_raw[:40] if phone else "", "email": email[:254], "address": (d.get("address") or "").strip()[:200],
            "city": (d.get("city") or "").strip()[:100], "state": clean_state(d.get("state")), "zip_code": (d.get("zip_code") or "").strip()[:10],
            "source": ((d.get("source") or "").strip() or source_all)[:100], "interest": clean_interest(d.get("interest")), "notes": notes[:2000],
            "assigned_to": assign_all.pk if assign_all else (staff[rep].pk if rep in staff else None),
            "follow_up_on": clean_date(d.get("follow_up_on")) or follow_up}}
        out.append(item)
        if not name:
            item.update(status="invalid", reason="No name")
            continue
        if not phone and not email:
            item.update(status="invalid", reason="No usable phone or email" + (" (the phone number looks wrong)" if phone_raw else (" (the email looks wrong)" if bad_email else "")))
            continue
        hit = (phones.get(phone) if phone else None) or (emails.get(email.lower()) if email else None)
        if hit:
            item.update(status=hit, reason="Already a customer" if hit == "customer" else "Already on the Prospects list")
            continue
        if (phone and phone in seen_p) or (email and email.lower() in seen_e):
            item.update(status="repeat", reason="Repeated in this file")
            continue
        if phone:
            seen_p.add(phone)
        if email:
            seen_e.add(email.lower())
        if phone_raw and not phone:
            item["reason"] = "Phone number looks wrong; imported with the email only"
    return out


def summary(items):
    c = {k: 0 for k in ("new", "prospect", "customer", "repeat", "invalid")}
    for i in items:
        c[i["status"]] += 1
    return c


def commit(items, label, emails_on=False, now=None):
    """Save the 'new' rows. Returns {'batch','created','skipped'}."""
    now = now or timezone.now()
    batch = secrets.token_hex(3)
    tag = f"Imported {timezone.localtime(now):%b} {timezone.localtime(now).day} from {label} [import {batch}]"
    new = [i for i in items if i["status"] == "new"]
    with transaction.atomic():
        for i in new:
            d = i["data"]
            Prospect.objects.create(
                name=d["name"], contact_person=d.get("contact_person", ""), contact_title=d.get("contact_title", ""), customer_type=d.get("customer_type", ""),
                deal_value=d.get("deal_value", ""), priority=d.get("priority", ""), phone=d["phone"], email=d["email"], address=d["address"], city=d["city"], state=d["state"], zip_code=d["zip_code"],
                source=d["source"] or "Import", interest=d["interest"], assigned_to_id=d["assigned_to"], follow_up_on=d["follow_up_on"],
                notes=tag + (("\n" + d["notes"]) if d["notes"] else ""), sequence_stopped=not emails_on)
    return {"batch": batch, "created": len(new), "skipped": len(items) - len(new)}


def undo(batch, now=None):
    """Remove the people from one import who have not been touched since. -> (removed, kept)."""
    tag = f"[import {batch}]"
    removed = kept = 0
    for p in Prospect.objects.filter(notes__contains=tag):
        first_line = p.notes.split("\n", 1)[0]
        untouched = (p.status == Prospect.Status.NEW and not p.first_contact_at and tag in first_line
                     and not SequenceSend.objects.filter(prospect=p).exists())
        if untouched:
            p.delete()
            removed += 1
        else:
            kept += 1
    return removed, kept
