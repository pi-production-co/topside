"""
QuickBooks names: find Topside customers whose name differs from the customer they are in QuickBooks, and use QuickBooks' name (r409).

QuickBooks is the books of record, so its customer names are taken as right. Housecall Pro sometimes filed a business under the person the office dealt with
("Dee Smith" for Willow Creek Apartments); QuickBooks has the business. Matching by name cannot find those, so a Topside customer is paired with a QuickBooks
customer by what else they share, from the copy of QuickBooks' customer list pulled by core/qbd.py:

  * a link a person already confirmed on the Match page (core/qbd_match.py), or
  * the same phone number, email address or street address, or QuickBooks' contact person being this customer's name or contact person.
    QuickBooks' jobs count too (a job's address is the property). A detail more than one QuickBooks customer has (a property manager's office phone) is
    not used, and a customer whose details point at two different QuickBooks customers is left out as unsure.

Safe by design, like the Housecall Pro name fix (core/business_names.py):
  * Nothing changes until a person ticks the rows and presses the button. Only rows found by a link, phone, email or address are ticked to start with.
  * A customer renamed since the list was shown is skipped. A name another Topside customer already has is not used (that is likely a duplicate to merge),
    and neither is one QuickBooks customer that two Topside customers point at.
  * "Last, First" in QuickBooks becomes "First Last" in Topside. When QuickBooks' name is a business, the old name moves to Contact person (if that is empty),
    so greetings still say "Hi Dee". Every change goes in the change history.
  * "Keep Topside's name" is remembered for that QuickBooks name; if QuickBooks' name changes later, the customer is offered again.
  * Nothing is changed in QuickBooks.
"""
import hashlib
import re
from collections import Counter, defaultdict

from django.db import transaction

from .models import ChangeLog, Contact, Property, QbdMatch, QbdRecord
from .qb_names import _BUSINESS, name_options

SHOW = 300

LINKED, PHONE, EMAIL, ADDRESS, PERSON = "linked", "phone", "email", "address", "person"
HOW_WORDS = {LINKED: "matched on the Match page", PHONE: "same phone", EMAIL: "same email", ADDRESS: "same address", PERSON: "same contact person"}
STRONG = {LINKED, PHONE, EMAIL, ADDRESS}

_STREET_WORDS = {"street": "st", "road": "rd", "drive": "dr", "avenue": "ave", "av": "ave", "lane": "ln", "court": "ct", "circle": "cir", "place": "pl",
                 "boulevard": "blvd", "parkway": "pkwy", "highway": "hwy", "terrace": "ter", "trail": "trl", "cove": "cv", "point": "pt", "square": "sq",
                 "north": "n", "south": "s", "east": "e", "west": "w"}
_UNIT_WORDS = {"apt", "apartment", "ste", "suite", "unit", "bldg", "building", "lot"}


def norm(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def phone_key(text):
    digits = re.sub(r"\D", "", text or "")
    return digits[-10:] if len(digits) >= 10 else ""


def street_key(street):
    words = []
    for w in norm(street).split():
        if w in _UNIT_WORDS:
            break                                  # "12 Main St Apt 4" and "12 Main St" are the same place for this
        words.append(_STREET_WORDS.get(w, w))
    return " ".join(words) if len(words) >= 2 and words[0][:1].isdigit() else ""


def address_keys(street, city, zip_code):
    s = street_key(street)
    if not s:
        return []
    out = []
    z = re.sub(r"\D", "", zip_code or "")[:5]
    if len(z) == 5:
        out.append((ADDRESS, f"{s}|{z}"))
    if norm(city):
        out.append((ADDRESS, f"{s}|{norm(city)}"))
    return out


def person_key(name):
    n = norm(name)
    return (PERSON, n) if len(n.split()) >= 2 else None


def is_person_style(qb_name):
    """'Hayes, Pat and Sam' (one comma, no business word or digits): a person filed last name first."""
    if qb_name.count(",") != 1 or re.search(r"\d", qb_name):
        return False
    return not any(w.strip(".").lower() in _BUSINESS for w in re.split(r"[\s,]+", qb_name) if w)


def topside_name(qb_name):
    """What QuickBooks' name becomes in Topside: 'Hayes, Pat and Sam' -> 'Pat and Sam Hayes'; anything else as QuickBooks has it."""
    name = " ".join((qb_name or "").split())
    if is_person_style(name):
        last, first = (x.strip() for x in name.split(","))
        if last and first:
            return f"{first} {last}"[:200]
    return name[:200]


def _same_name(contact_name, qb_name):
    q = norm(qb_name)
    return q in {norm(x) for x in name_options(_Named(contact_name))} or norm(topside_name(qb_name)) == norm(contact_name)


class _Named:
    def __init__(self, name):
        self.name = name


def _qb_index():
    """{key: set of QuickBooks customer full names} from every customer and job, plus {full name: name} for the customers themselves."""
    tops, index = {}, defaultdict(set)
    rows = QbdRecord.objects.filter(kind="customer").values_list("full_name", "name", "parent_name", "phones", "emails", "contact_name", "addresses")
    for full, name, parent, phones, emails, who, addresses in rows.iterator(chunk_size=5000):
        root = (full or "").split(":")[0].strip()
        if not root:
            continue
        if not parent:
            tops[root] = name or root
        for p in (phones or "").split():
            if phone_key(p):
                index[(PHONE, phone_key(p))].add(root)
        for e in (emails or "").split():
            index[(EMAIL, e.lower())].add(root)
        k = person_key(who)
        if k:
            index[k].add(root)
        for line in (addresses or "").splitlines():
            street, city, zip_code = (line.split("|") + ["", "", ""])[:3]
            for key in address_keys(street, city, zip_code):
                index[key].add(root)
    unique = {k: next(iter(v)) for k, v in index.items() if len(v) == 1}            # a detail several QuickBooks customers share tells nothing
    return tops, unique


def _topside_keys(contact, props):
    keys = []
    if phone_key(contact["phone"]):
        keys.append((PHONE, phone_key(contact["phone"])))
    if "@" in (contact["email"] or ""):
        keys.append((EMAIL, contact["email"].strip().lower()))
    for n in (contact["name"], contact["contact_person"]):
        k = person_key(n)
        if k:
            keys.append(k)
    for street, city, zip_code in props:
        keys.extend(address_keys(street, city, zip_code))
    return keys


def has_details():
    """True once QuickBooks' customer list was pulled with phones, emails and addresses (lists pulled before r409 have names only)."""
    return QbdRecord.objects.filter(kind="customer").exclude(phones="", emails="", addresses="").exists()


def plan():
    """-> (rows, counts). A row: {pk, old, new, qb_name, how: [words], strong, person, blocked: reason or ''}. Every count is present, so the page can say 0."""
    counts = Counter(customers=0, found=0, same=0, differ=0, unsure=0, not_found=0, kept=0, blocked=0)
    tops, unique = _qb_index()
    if not tops:
        return [], dict(counts)
    linked = {}
    for cid, full in QbdMatch.objects.filter(contact__isnull=False, confirmed=True, rejected=False).values_list("contact_id", "record__full_name"):
        linked[cid] = (full or "").split(":")[0].strip()
    props = defaultdict(list)
    for cid, street, city, zip_code in Property.objects.values_list("contact_id", "address", "city", "zip_code").iterator(chunk_size=5000):
        props[cid].append((street, city, zip_code))
    names = Counter(norm(n) for n in Contact.objects.values_list("name", flat=True).iterator(chunk_size=5000))
    found = []
    for c in Contact.objects.values("pk", "name", "contact_person", "phone", "email", "qb_name_kept").order_by("pk").iterator(chunk_size=2000):
        counts["customers"] += 1
        root, how = linked.get(c["pk"]), []
        if root:
            how = [LINKED]
        else:
            votes = defaultdict(list)
            for k in _topside_keys(c, props.get(c["pk"], [])):
                if k in unique:
                    votes[unique[k]].append(k[0])
            if len(votes) > 1:
                counts["unsure"] += 1
                continue
            if votes:
                root, how = next(iter(votes.items()))
        if not root or root not in tops:
            counts["not_found"] += 1
            continue
        counts["found"] += 1
        found.append((c, tops[root], list(dict.fromkeys(how))))
    per_qb = Counter(qb for _, qb, _ in found)
    rows = []
    for c, qb, how in found:
        if _same_name(c["name"], qb):
            counts["same"] += 1
            continue
        if c["qb_name_kept"] and c["qb_name_kept"] == qb:
            counts["kept"] += 1
            continue
        new = topside_name(qb)
        if norm(new) == norm(c["name"]):
            counts["same"] += 1
            continue
        counts["differ"] += 1
        blocked = ""
        if per_qb[qb] > 1:
            blocked = "QuickBooks has one customer for more than one Topside customer: probably a duplicate to merge."
        elif names.get(norm(new), 0) > 0:
            blocked = "Another Topside customer already has this name: probably a duplicate to merge."
        if blocked:
            counts["blocked"] += 1
        business = not is_person_style(qb)
        person = c["name"] if business and not c["contact_person"] and norm(c["name"]) not in norm(new) else ""
        rows.append({"pk": c["pk"], "old": c["name"], "new": new, "qb_name": qb, "how": [HOW_WORDS[h] for h in how], "strong": bool(set(how) & STRONG),
                     "person": person, "contact_person": c["contact_person"], "blocked": blocked})
    rows.sort(key=lambda r: (bool(r["blocked"]), not r["strong"], r["new"].lower()))
    return rows, dict(counts)


def tick_value(row):
    """r410: what a row's tick box sends: its customer and a short fingerprint of the names shown. One field per ticked row, so a full list stays well
    under Django's 1,000-fields-per-form limit (three hidden fields a row went over it and the page answered Bad Request)."""
    sig = hashlib.sha256(f"{row['old']}\x00{row['new']}".encode()).hexdigest()[:12]
    return f"{row['pk']}:{sig}"


def apply_ticked(user, values):
    """values: what the ticked boxes sent (tick_value). A customer is renamed only if the list still shows the same names for them."""
    rows, _ = plan()
    by_value = {tick_value(r): r for r in rows if not r["blocked"]}
    picks = [(r["pk"], r["old"], r["new"]) for v in dict.fromkeys(values) for r in [by_value.get(v)] if r]
    return apply(user, picks, rows=rows)


def apply(user, picks, rows=None):
    """picks: [(pk, old name as shown, new name as shown)]. Renames only customers still in the plan with the same names. Returns how many changed."""
    if rows is None:
        rows, _ = plan()
    ok = {r["pk"]: r for r in rows if not r["blocked"]}
    who = (user.get_full_name() or user.get_username())[:150]
    done, logs = 0, []
    with transaction.atomic():
        for pk, old, new in picks:
            r = ok.get(pk)
            if not r or r["old"] != old or r["new"] != new:
                continue
            ct = Contact.objects.select_for_update().filter(pk=pk, name=old).first()
            if ct is None:
                continue
            ct.name = new
            changes = [{"field": "Name", "old": old, "new": new}]
            if r["person"] and not ct.contact_person:
                ct.contact_person = r["person"][:200]
                changes.append({"field": "Contact person", "old": "", "new": ct.contact_person})
            ct.save(update_fields=["name", "contact_person", "updated_at"])
            logs.append(ChangeLog(user=user, who=who, action=ChangeLog.Action.CHANGED, model="contact", label="Customer", object_id=ct.pk, object_repr=ct.name[:200], changes=changes))
            done += 1
        ChangeLog.objects.bulk_create(logs, batch_size=500)
    return done


def keep(pk, qb_name=None):
    """Keep Topside's name for this customer; offered again only if QuickBooks' name changes. With no name given, the one the list shows now."""
    if qb_name is None:
        qb_name = next((r["qb_name"] for r in plan()[0] if r["pk"] == pk), "")
    if not qb_name:
        return 0
    return Contact.objects.filter(pk=pk).update(qb_name_kept=qb_name[:300])
