"""
Read the numbers off a roof measurement report PDF (r333). Pure Python: no database, no web.

Two services are understood today, each with its own reader because every service lays its report out differently:
  * Roofr          ("Prepared by Roofr"): a summary page with total area, predominant pitch, edge lengths in feet and inches, and a table by pitch.
  * RoofOrders.com ("ROOF SCHEMATIC REPORT"): a cover page with the address and an area table, an edge-length table in decimal feet, and a pitch table.
Anything else comes back with provider "" (the file can still be attached to a job by a person, just without numbers).

parse(pdf_bytes) -> a dict:
  provider        "roofr" | "rooforders" | ""
  address         the street address on the report, as printed ("" when not found)
  street          just the street line ("318 Ellis Drive")
  zip             the zip code when printed
  order_ref       the service's own order id, when it prints one
  report_date     a date or None
  client          the customer name printed on the report (Roofr), when there is one
  total_sqft, total_squares, facets, predominant_pitch ("5/12")
  ridge_ft, hip_ft, valley_ft, eave_ft, rake_ft (feet, decimal), extra_ft {name: feet} for the other edge types
  pitches         [{"pitch": "5/12", "sqft": 2011.0}, ...]
Numbers that are not on the report are None. A page that cannot be read gives provider "" and an "error" word; nothing here ever raises.
"""
import io
import re
from datetime import date, datetime
from decimal import Decimal

ROOFR, ROOFORDERS = "roofr", "rooforders"


def pdf_text(data):
    """-> (list of page texts, metadata dict). Raises nothing: an unreadable file gives ([], {})."""
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "") for p in r.pages[:30]]
        meta = {k: str(v) for k, v in (r.metadata or {}).items()}
        return pages, meta
    except Exception:                                                   # noqa: BLE001 - a damaged or password-protected file is simply "not readable"
        return [], {}


def _num(text):
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def _feet_inches(text):
    """'129ft 7in' -> 129.58  (feet, decimal)."""
    m = re.search(r"(\d[\d,]*)\s*ft\s*(\d+)\s*in", text or "")
    return round(int(m.group(1).replace(",", "")) + int(m.group(2)) / 12, 1) if m else None


def _street(address):
    return (address or "").split(",")[0].strip()


def _zip(address):
    m = re.search(r"\b(\d{5})(?:-\d{4})?\b(?!.*\b\d{5}\b)", address or "")
    return m.group(1) if m else ""


def _blank():
    return {"provider": "", "address": "", "street": "", "zip": "", "order_ref": "", "report_date": None, "client": "", "total_sqft": None, "total_squares": None, "facets": None,
            "predominant_pitch": "", "ridge_ft": None, "hip_ft": None, "valley_ft": None, "eave_ft": None, "rake_ft": None, "extra_ft": {}, "pitches": []}


def _predominant(pitches):
    return max(pitches, key=lambda p: p["sqft"])["pitch"] if pitches else ""


# ---- Roofr ------------------------------------------------------------------------------------------------------------------------------------
def _roofr(pages, meta):
    out = _blank()
    out["provider"] = ROOFR
    text = "\n".join(pages)
    summary = next((p for p in pages if "Report summary" in p and "Total roof area" in p), text)
    lines = [ln.strip() for ln in summary.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        if ln == "Report summary" and i + 1 < len(lines):
            out["address"] = lines[i + 1]
            break
    first = pages[0].splitlines() if pages else []
    addr = next((ln for ln in first if re.search(r"\d+\s+\w.*,\s*\w.*,\s*[A-Z]{2}\s+\d{5}", ln)), "")
    m = re.search(r"(\d+\s+\w.*,\s*\w[\w .'-]*,\s*[A-Z]{2}\s+\d{5})", pages[0] if pages else "")
    out["address"] = out["address"] or (m.group(1).strip() if m else addr)
    for i, ln in enumerate(first):                                          # the customer's name is the line after the address on the cover
        if out["address"] and out["address"] in ln and i + 1 < len(first):
            nxt = first[i + 1].strip()
            if nxt and not re.search(r"\d|Roofr|Nearmap|Prepared", nxt):
                out["client"] = nxt
    out["total_sqft"] = _num((re.search(r"Total roof area\s+([\d,\.]+)\s*sqft", summary) or [None, None])[1])
    out["facets"] = int(re.search(r"Total roof facets\s+(\d+)", summary).group(1)) if re.search(r"Total roof facets\s+(\d+)", summary) else None
    pm = re.search(r"Predominant pitch\s+(\d+/\d+)", summary)
    out["predominant_pitch"] = pm.group(1) if pm else ""
    for key, label in (("eave_ft", "eaves"), ("valley_ft", "valleys"), ("hip_ft", "hips"), ("ridge_ft", "ridges"), ("rake_ft", "rakes")):
        m = re.search(rf"Total {label}\s+(\d[\d,]*ft\s*\d+in)", summary)
        out[key] = _feet_inches(m.group(1)) if m else None
    for key, label in (("wall flashing", "wall flashing"), ("step flashing", "step flashing"), ("curb flashing", "curb flashing"), ("transitions", "transitions"), ("parapet wall", "parapet wall")):
        m = re.search(rf"Total {label}\s+(\d[\d,]*ft\s*\d+in)", summary)
        if m and _feet_inches(m.group(1)):
            out["extra_ft"][key] = _feet_inches(m.group(1))
    pitch_row = re.search(r"^Pitch\s+((?:\d+/\d+\s*)+)$", summary, re.M)
    area_row = re.search(r"^Area \(sqft\)\s+([\d,\.\s]+)$", summary, re.M)
    if pitch_row and area_row:
        for p, a in zip(pitch_row.group(1).split(), area_row.group(1).split()):
            if _num(a) is not None:
                out["pitches"].append({"pitch": p, "sqft": _num(a)})
    if not out["predominant_pitch"]:
        out["predominant_pitch"] = _predominant(out["pitches"])
    if out["total_sqft"] is not None:
        out["total_squares"] = round(out["total_sqft"] / 100, 2)
    m = re.search(r"D:(\d{4})(\d{2})(\d{2})", meta.get("/CreationDate", ""))
    out["report_date"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    return out


# ---- RoofOrders.com ---------------------------------------------------------------------------------------------------------------------------
def _rooforders(pages, meta):
    out = _blank()
    out["provider"] = ROOFORDERS
    text = "\n".join(pages)
    m = re.search(r"Order ID\s*:\s*(\S+)\s*\|\s*(\d{1,2})/([A-Za-z]{3})/(\d{4})", text)
    if m:
        out["order_ref"] = m.group(1)
        try:
            out["report_date"] = datetime.strptime(f"{m.group(2)}/{m.group(3)}/{m.group(4)}", "%d/%b/%Y").date()
        except ValueError:
            pass
    m = re.search(r"Location\s*:\s*(.+)", text)
    out["address"] = re.sub(r",\s*USA\s*$", "", m.group(1).strip()) if m else ""
    m = re.search(r"Roof Facets\s+(\d+)", text)
    out["facets"] = int(m.group(1)) if m else None
    m = re.search(r"^Area\(sq\.ft\.\)\s+([\d,\.]+)", text, re.M)
    out["total_sqft"] = _num(m.group(1)) if m else None
    m = re.search(r"^Squares\s+([\d,\.]+)", text, re.M)
    out["total_squares"] = _num(m.group(1)) if m else (round(out["total_sqft"] / 100, 2) if out["total_sqft"] else None)
    edges = {}
    for name, key in (("Eave", "eave_ft"), ("Rake", "rake_ft"), ("Hip", "hip_ft"), ("Valley", "valley_ft"), ("Ridge", "ridge_ft")):
        m = re.search(rf"^{name}\s+([\d,\.]+)\s*$", text, re.M)
        out[key] = _num(m.group(1)) if m else None
    for name, key in (("StepFlashing", "step flashing"), ("ApronFlashing", "apron flashing"), ("SlopeTransition", "transitions"), ("WallFlashing", "wall flashing")):
        m = re.search(rf"^{name}\s+([\d,\.]+)\s*$", text, re.M)
        if m and _num(m.group(1)):
            edges[key] = _num(m.group(1))
    out["extra_ft"] = edges
    for pitch, area in re.findall(r"^(\d+/\d+)\s+([\d,]+)\s*$", text, re.M)[:40]:
        if not any(p["pitch"] == pitch for p in out["pitches"]):
            out["pitches"].append({"pitch": pitch, "sqft": _num(area)})
    out["predominant_pitch"] = _predominant(out["pitches"])
    out["address"] = out["address"].strip()
    return out


def parse_text(pages, meta=None):
    """The same as parse(), from page texts (what the tests use, and what parse() calls)."""
    meta = meta or {}
    joined = "\n".join(pages)
    if "Prepared by Roofr" in joined or "Roofr.com" in joined:
        out = _roofr(pages, meta)
    elif "rooforders.com" in joined.lower() and ("ROOF SCHEMATIC" in joined.upper() or "rooforders" in meta.get("/Producer", "").lower()):
        out = _rooforders(pages, meta)
    else:
        return {**_blank(), "error": "not a report this system can read" if joined.strip() else "no text in the file"}
    out["street"] = _street(out["address"])
    out["zip"] = _zip(out["address"])
    if not (out["total_squares"] or out["address"]):                            # recognised, but nothing came out: the layout must have changed
        return {**_blank(), "error": "the layout was not what was expected"}
    return out


def parse(data):
    pages, meta = pdf_text(data)
    return parse_text(pages, meta)


def as_json(parsed):
    """The parsed dict in a form that can be stored (dates as text)."""
    out = dict(parsed)
    if isinstance(out.get("report_date"), date):
        out["report_date"] = out["report_date"].isoformat()
    return out


def squares(value):
    """A number of squares as a Decimal with two places (for the model), or None."""
    return None if value is None else Decimal(str(round(value, 2)))
