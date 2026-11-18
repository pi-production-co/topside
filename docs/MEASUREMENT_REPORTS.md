# Roof measurement reports from Roofr and RoofOrders (r333)

Roofr and RoofOrders email each finished report as a **PDF attachment**. Topside reads the PDF, finds the job by the address printed on it, and files it.

## What happens to a report
1. **It arrives** by email at the company mailbox (Topside already reads it for leads: Microsoft 365 or IMAP, Setup > Email inbox), **or the report emails are forwarded to Topside's inbound web address** (no mailbox access at all, see below), or someone adds it by hand on **Paperwork > Report inbox**.
2. **Its numbers are read** (`core/measurement_pdf.py`): total squares, predominant pitch, ridge, hip, valley, eave and rake lengths, other edge lengths, and the area by pitch. Roofr's feet-and-inches become decimal feet.
3. **The job is found by address** (`core/measurement_inbox.py`). The street is compared loosely (Drive = Dr, West = W, no unit numbers) and the zip must agree when both have one. Lost jobs are never offered.
4. **Exactly one open job** (not Paid, not Lost) at that address: the report is attached by itself. The PDF becomes a **file on the job** (kind Report) and the job gets a **measurement report** with those numbers and a roof section per pitch (a pitch with under 1% of the roof is kept in the stored numbers but not made into a section).
5. **Anything less certain** (no job there, two or more open jobs, only a finished job, or a PDF whose layout is not read) waits on the Report inbox page for a person to pick the job or type its job number.
6. **Wrong match?** "Wrong job? Take it back" removes the file and the report from the job and puts it back to waiting.

## Details
- Only PDFs this system recognises are kept from email, so ordinary attachments never clutter the inbox. A PDF added by hand is always kept; if its layout is not read it is attached as a file only.
- The same PDF (by checksum) is never taken twice.
- The mailbox is read about every hour (the hourly job), and when the Report inbox page is opened. **Check the mailbox now** does it on the spot.
- Nothing is stored in the email itself; the PDF is kept in the file storage (Cloudflare R2 when it is on).
- Adding another service (EagleView, Hover...) means adding one reader to `core/measurement_pdf.py` (it needs a sample PDF); everything else is shared.
- EagleView has a REST API for ordering reports from inside Topside. Not built; not needed for reports that arrive by email.

## Code
`core/measurement_pdf.py` (reading), `core/measurement_inbox.py` (matching, attaching, mail), `core/measurement_inbox_views.py` and `core/templates/core/measurement_inbox.html` (the page), `MeasurementInbox` model (migration 0155), hooks in `core/lead_inbox.py`; tests in `core/tests/test_measurement_inbox.py` (made-up addresses and generated PDFs only).

## Getting the emails in with the least access (r340)
Setup > Email inbox lists the choices from least to most access: by hand; **forwarding** (Topside only receives what is forwarded, nothing else); Microsoft 365 limited to **one shared mailbox** (Microsoft itself stops the app opening any other, checked with `Test-ApplicationAccessPolicy`); Microsoft 365 with several mailboxes.
- **Forwarding:** a mail-receiving service (Postmark, Mailgun, SendGrid Inbound Parse, or Zapier/Make/Cloudflare Email Worker) posts each forwarded email to `/inbound/email/<CRM_INBOUND_SECRET>/`. IT adds an Exchange mail flow rule on the company mailbox (sender is Roofr/RoofOrders, action: add the service's address to Bcc). The address takes the PDF as an uploaded file (SendGrid, Mailgun), as a list of base64 attachments `Attachments`/`attachments` with `Name`/`Content`/`ContentType` (Postmark, Zapier), or inside the whole email in a field `raw`, `RawEmail`, `raw_email` or `email`. Same rules as any other door: only recognised PDFs, never twice, nothing else saved. Posts up to 40 MB are read; a bigger one gets a 413.
- Code: `from_inbound` in `core/measurement_inbox.py`, `inbound` in `core/inbox_views.py`; tests in `core/tests/test_inbound_reports.py`.
