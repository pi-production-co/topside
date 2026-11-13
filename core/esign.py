"""Signing online (r271): a drawn signature, an optional second signer, and a signed PDF filed on the job.

When a customer accepts an estimate or approves a change order on their link, the page can take a drawn signature as well as the typed name.
Topside keeps: the wording and prices they saw (as text, with a fingerprint), each signature picture, the time, the connection's address and
browser, and a PDF of all of it, filed on the job under Files and emailed to the customer. Not a substitute for a lawyer's review of your terms.
Pure data layer (no HTML); the pad is core/templates/core/_sign_pad.html.
"""
import base64
import hashlib
import io
import logging
import uuid

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.utils import timezone

from . import branding, estimates
from .models import Estimate, JobFile, PaperSignature, SignedPaper


def _signed_text(d):
    """March 4, 2026 at 3:05 PM CST (no %-d / %-I: those crash on Windows)."""
    return f"{d:%B} {d.day}, {d.year} at {d.hour % 12 or 12}:{d:%M} {d:%p} {d:%Z}"


log = logging.getLogger(__name__)

MAX_BYTES = 400_000
MAX_W, MAX_H = 1600, 700
CONSENT = "I agree that my drawn signature and typed name are my legal signature, and that I can keep or print a copy of this document."


class SignError(Exception):
    pass


def _png(data_url, label):
    """data URL -> clean PNG bytes (on white). None when empty. Raises SignError for anything that is not a drawn picture."""
    data_url = (data_url or "").strip()
    if not data_url:
        return None
    if not data_url.startswith("data:image/png;base64,") or len(data_url) > MAX_BYTES * 1.4:
        raise SignError(f"The {label} did not come through. Please draw it again.")
    from PIL import Image, UnidentifiedImageError
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (ValueError, UnidentifiedImageError, OSError):
        raise SignError(f"The {label} did not come through. Please draw it again.")
    if img.format != "PNG" or img.width > MAX_W or img.height > MAX_H or img.width < 20 or img.height < 10:
        raise SignError(f"The {label} did not come through. Please draw it again.")
    rgba = img.convert("RGBA")
    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.split()[-1])
    ink = sum(1 for px in flat.convert("L").getdata() if px < 200)
    if ink < 40:
        raise SignError(f"Please draw the {label} in the box.")
    out = io.BytesIO()
    flat.save(out, "PNG", optimize=True)
    return out.getvalue()


def read_post(post, request, required):
    """What the page sent: {"png", "cosigner_name", "cosigner_png", "ua"} or None when nothing was drawn. Raises SignError when signing is required but missing or half done."""
    main = _png(post.get("signature"), "signature")
    cname = " ".join(str(post.get("cosigner_name") or "").split())[:120]
    cpng = _png(post.get("cosigner_signature"), "second signature")
    if (cname or cpng) and not (cname and cpng):
        raise SignError("For a second signer, enter their name and have them sign in the second box (or clear that part).")
    if cpng and not main:
        raise SignError("Please sign in the first box too.")
    if required and not main:
        raise SignError("Please draw your signature in the box to continue.")
    if not main:
        return None
    return {"png": main, "cosigner_name": cname, "cosigner_png": cpng, "ua": (request.META.get("HTTP_USER_AGENT") or "")[:300]}


# ---- what was signed ---------------------------------------------------------------------------
def _lines(rows):
    return [(r.description, f"{r.quantity.normalize():f}", estimates.money(r.unit_price_cents), estimates.money(r.total_cents)) for r in rows]


def estimate_content(est):
    brand = branding.current()
    return {"title": f"Estimate {estimates.number(est)}" + (f" ({est.get_tier_display()} option)" if est.tier != Estimate.Tier.SINGLE else ""),
            "lines": _lines(est.lines.all()), "subtotal": estimates.money(est.subtotal_cents), "tax": estimates.money(est.tax_cents) if est.tax_cents else "",
            "total": estimates.money(est.accepted_total_cents or est.total_cents), "notes": est.notes or "", "terms": brand.estimate_terms or ""}


def change_order_content(co):
    return {"title": f"Change order #{co.number}: {co.title}", "lines": _lines(co.lines.all()), "subtotal": estimates.money(sum(x.total_cents for x in co.lines.all())),
            "tax": "", "total": estimates.money(co.approved_total_cents or co.total_cents), "notes": co.reason or "",
            "terms": f"Adds {co.days_added} working day(s) to the schedule." if co.days_added else ""}


def text_of(c):
    out = [c["title"], ""]
    out += [f"{d} | qty {q} | {u} each | {t}" for d, q, u, t in c["lines"]]
    out += ["", f"Subtotal: {c['subtotal']}"] + ([f"Tax: {c['tax']}"] if c["tax"] else []) + [f"Total: {c['total']}"]
    if c["notes"]:
        out += ["", c["notes"]]
    if c["terms"]:
        out += ["", "Terms:", c["terms"]]
    return "\n".join(out)


# ---- the PDF -----------------------------------------------------------------------------------
def _pdf(paper, content, sigs, brand):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    ss = getSampleStyleSheet()
    body, small = ss["BodyText"], ParagraphStyle("s", parent=ss["BodyText"], fontSize=8.5, leading=11, textColor=colors.HexColor("#444444"))
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=18, alignment=0)

    def P(t, st=body):
        return Paragraph(escape(str(t)).replace("\n", "<br/>"), st)

    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    job = paper.job
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.7 * inch, bottomMargin=0.7 * inch, title=content["title"], author=company or "Topside")
    s = []
    if company:
        s.append(P(company, ParagraphStyle("c", parent=ss["Heading2"], spaceAfter=0)))
        s.append(P(" · ".join(x for x in (brand.company_phone, brand.company_email, brand.license_number and f"License {brand.license_number}") if x), small))
    s += [Spacer(1, 8), P(content["title"], h1), P(f"{job.primary_contact.name}\n{job.site.address}, {job.site.city} {job.site.state} {job.site.zip_code}".strip(), body), Spacer(1, 10)]
    rows = [["Description", "Qty", "Each", "Total"]] + [[P(d, small), q, u, t] for d, q, u, t in content["lines"]]
    rows.append(["", "", "Subtotal", content["subtotal"]])
    if content["tax"]:
        rows.append(["", "", "Tax", content["tax"]])
    rows.append(["", "", "Total", content["total"]])
    t = Table(rows, colWidths=[3.9 * inch, 0.6 * inch, 1.1 * inch, 1.1 * inch], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")), ("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                           ("LINEBELOW", (0, 0), (-1, len(content["lines"])), 0.25, colors.HexColor("#cccccc")), ("FONTNAME", (2, -1), (-1, -1), "Helvetica-Bold"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    s += [t, Spacer(1, 10)]
    if content["notes"]:
        s += [P(content["notes"], small), Spacer(1, 8)]
    if content["terms"]:
        s += [P("Terms", ParagraphStyle("th", parent=body, fontName="Helvetica-Bold")), P(content["terms"], small), Spacer(1, 8)]
    blocks = []
    for sg in sigs:
        img = Image(io.BytesIO(sg._png), width=2.4 * inch, height=0.9 * inch, kind="proportional")
        blocks.append([img, P(f"{sg.name}\nSigned {_signed_text(timezone.localtime(sg.signed_at))}", small)])
    if blocks:
        sig_table = Table(blocks, colWidths=[2.8 * inch, 3.9 * inch])
        sig_table.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        s.append(KeepTogether([P("Signed", ParagraphStyle("sh", parent=body, fontName="Helvetica-Bold")), Spacer(1, 6), sig_table]))
    s += [PageBreak(), P("Electronic signature record", h1)]
    audit = [["Document", content["title"]], ["Job", f"{job.primary_contact.name}, {job.site.address}"], ["Document fingerprint (SHA-256)", paper.doc_hash],
             ["Agreed to", paper.consent_text]]
    for sg in sigs:
        audit += [[f"Signer: {sg.name}", f"{timezone.localtime(sg.signed_at):%Y-%m-%d %H:%M:%S %Z}\nIP address: {sg.ip or 'not recorded'}\nBrowser: {sg.user_agent or 'not recorded'}"]]
    audit.append(["Record created by", "Topside, at the time of signing. The fingerprint changes if even one character of the document text changes."])
    at = Table([[P(a, small), P(b, small)] for a, b in audit], colWidths=[1.9 * inch, 4.8 * inch])
    at.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc"))]))
    s.append(at)
    doc.build(s)
    return buf.getvalue()


# ---- recording ---------------------------------------------------------------------------------
def record(obj, name, sign, ip=None, brand=None, now=None):
    """File the signed paper for an accepted estimate or approved change order. Never raises: the acceptance already happened, so a problem here is logged."""
    try:
        return _record(obj, name, sign, ip, brand or branding.current(), now or timezone.now())
    except Exception:                                         # noqa: BLE001
        log.exception("Could not file the signed paper")
        return None


def _record(obj, name, sign, ip, brand, now):
    is_est = isinstance(obj, Estimate)
    content = estimate_content(obj) if is_est else change_order_content(obj)
    text = text_of(content)
    paper = SignedPaper.objects.create(job=obj.job, kind="estimate" if is_est else "change_order", estimate=obj if is_est else None, change_order=None if is_est else obj,
                                       title=content["title"], doc_text=text, doc_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(), consent_text=CONSENT)
    people = [("customer", name, sign["png"])] + ([("cosigner", sign["cosigner_name"], sign["cosigner_png"])] if sign.get("cosigner_png") else [])
    sigs = []
    for role, who, png in people:
        sg = PaperSignature(paper=paper, name=who, role=role, signed_at=now, ip=ip or None, user_agent=sign.get("ua", ""))
        sg._png = png
        sg.image.save(uuid.uuid4().hex + ".png", ContentFile(png), save=True)
        sigs.append(sg)
    pdf = _pdf(paper, content, sigs, brand)
    fname = f"Signed {content['title'].split(':')[0]}.pdf".replace("/", "-")
    jf = JobFile(job=obj.job, kind=JobFile.Kind.CONTRACT, caption=f"Signed: {content['title']}"[:300], taken_at=now)
    jf.file.save(fname, ContentFile(pdf), save=False)
    jf.save()
    paper.pdf = jf
    paper.save(update_fields=["pdf", "updated_at"])
    _email(paper, pdf, fname, name, brand)
    return paper


def _email(paper, pdf, fname, name, brand):
    to = (paper.job.primary_contact.email or "").strip()
    if not to or not estimates.email_ready():
        return False
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    msg = EmailMessage(f"Your signed copy: {paper.title}" + (f" - {company}" if company else ""),
                       f"Hi {name.split(' ')[0]},\n\nAttached is your signed copy of {paper.title}. Please keep it for your records."
                       + (f"\n\nQuestions? Call {brand.company_phone}." if brand.company_phone else "") + (f"\n\n{company}" if company else ""),
                       settings.DEFAULT_FROM_EMAIL, [to])
    msg.attach(fname, pdf, "application/pdf")
    try:
        msg.send(fail_silently=False)
    except Exception:                                         # noqa: BLE001
        log.exception("Could not email the signed copy")
        return False
    paper.emailed_at = timezone.now()
    paper.save(update_fields=["emailed_at", "updated_at"])
    return True
