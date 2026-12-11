# Topside changelog

What changed, round by round (r-numbers match the commit messages). How the features work today is in README.md.

## r79 - Estimates made straightforward

- **Job page now has an Estimates card** (between Money and Schedule): every estimate with version, status and total, an **Open and edit lines** link, **Print / email**, and **+ New estimate** (pre-filled with the job and the next version number).
- **Estimates list** shows the job number, customer, address, tier, status and total, with an obvious "open" link and a Print / email link on each row. You can search by job number, customer or address.
- **Saving**: a brand new estimate stays open after Save so lines can be added right away. Saving an existing estimate goes back to the job. "Save and continue editing" stays put.
- The estimate page has a **Back to the job** link beside Print or email.
- The job form's Estimates tab is now a read-only list with an "Open estimate" link on each row (it no longer creates empty estimates). New estimates start from the job page or the Estimates list.
- Links only appear for pages the login is allowed to open. No migration.

## r80 - Estimates list is a dashboard

The Estimates page now opens with cards: **Out for an answer** (count and dollars; click for the list), **Won this month**, **Win rate** (last 90 days), **Average won**, and **Drafts**, plus a **By salesperson** table (out now and won this month). Good / Better / Best options of one version count as one proposal, valued at the biggest option (or the accepted one). The list, filters and saved views are underneath as before. No migration.

## r81 - Monthly sales trend on the Estimates page

A **Sales by month** card (last 12 months, accepted estimates) sits under the cards with a bar chart, a "See the numbers" table (proposals sent and won per month, with dollars), and a **Download for Excel** link that saves a CSV for accounting. No migration.

## r82 - Demo estimates

For the demo copy only: `python manage.py demo_add_estimates` (also run by `demo_reset --load`) adds three fictional salespeople, an accepted estimate for every priced job spread over the last 11 months, and new jobs with estimates still out (one with Good / Better / Best), drafts and declined ones, so the Estimates dashboard has something to show. Safe to run twice; refuses unless CRM_DEMO=1. No migration.

## r83 - Click a month in Sales by month

Each bar (and month in "See the numbers", and the "Won this month" card) opens the Estimates list filtered to the estimates accepted in that month. It is a normal list filter ("Won in" in the side panel), so it can be combined with other filters and saved as a view. No migration.

## r84 - Sign-in protection (step 1 of the hardening plan)

- Five wrong passwords for the same username within 15 minutes pauses that sign-in for about 15 minutes, even for the right password. A successful sign-in clears the count. The message is the same whether or not the username exists.
- Thirty wrong attempts from one address in 15 minutes pauses that address.
- **Setup > Failed sign-ins** (owners and admins only) lists the attempts. Deleting a row gives the person an attempt back, which unlocks them early. Records older than 30 days are tidied away automatically.
- Counts are kept in the database (migration 0026), so they hold across restarts and all web workers. Code: `core/lockout.py`, `core/signin.py`.

## r85 - Optional two-step sign-in (step 2 of the hardening plan)

- **Two-step sign-in** in the sidebar (Setup group; every login can open it): scan a picture with an authenticator app (Microsoft Authenticator, Google Authenticator, 1Password...), type the 6-digit code to switch it on, and save the 8 one-time recovery codes (shown once). Optional for everyone; nobody is forced.
- Once on, the sign-in page's **Two-step code** box must hold the app's current code (or a recovery code). The box is on every sign-in page; people without two-step leave it empty. Each code works once. A wrong or missing code counts toward the r84 lockout like a wrong password.
- Turning it off, or making new recovery codes, asks for the person's password.
- **Lost phone:** an owner opens Users, ticks the person and picks "Switch off two-step sign-in (lost phone)". The Users list has a Two-step column.
- Standard time-based codes (RFC 6238, tested against the standard's test values). New package `qrcode` (in requirements.txt) draws the picture. Migration 0027. The sign-in page is a copy of Unfold's with the code box added (`core/templates/core/login.html`); compare it with Unfold's `admin/login.html` after upgrading Unfold.

## r86 - Change history (step 3 of the hardening plan)

- **Setup > Activity** (owners and admins only) lists who changed what and when, on jobs and on the money records: invoices and their lines, payments, estimates and their lines, contracts. Each row shows the readable change ("Status: Draft -> Sent", "Contract total: $10,000.00 -> $12,500.00"); open a row for the full list. Search by person, job number, customer or address; filter by action, record type and date.
- **History links:** a History button on a job's overview, and "Who changed this invoice / estimate" on those pages, open Activity filtered to that job or record. Visible to owners and admins only.
- A customer accepting or declining online is logged as "Customer (online link)".
- Only changes made by someone signed in are logged. Background imports, management commands and tests are not. Only fields that really changed are kept. The log is written automatically (`core/changelog.py`, `RememberWho` middleware) and can't be edited or deleted from the app. Migration 0028.

## r87 - Error alerts (step 4 of the hardening plan)

- When a page crashes (a 500 error), Topside emails a short report to the address in the environment setting **CRM_ALERT_EMAIL** (one address, or several separated by commas), through the same mail account as estimates. The report has the time, the page address (nothing after a `?`), who was signed in, and the error with the lines of code it passed through. It leaves out form data, cookies and variable values.
- The same error is mailed at most once an hour, and no more than 20 alerts go out in an hour, so a broken page cannot flood the inbox. A failure to send an alert never makes the crash worse.
- **Setup > Error alerts** (owners and admins) shows where alerts go and has a "Send a test alert" button.
- To turn on: on Render, open the live service's Environment tab, add `CRM_ALERT_EMAIL` (for example `office@topsidecrm.com`), save, then use the test button. No migration, no new package. Code: `core/alerts.py`, `LOGGING` in settings.
- Crashes in background work (imports, backups) are not mailed yet; they still appear in Render's logs.

## r88 - Test restore and pinned packages (step 5 of the hardening plan)

- **Setup > Backups > Test restore** (next to each backup, owners only): loads that backup inside a database transaction that is always undone, then checks the record counts match. It changes nothing. A SQLite file backup is checked for readability. Run it monthly, at a quiet time (other users wait a few seconds while it runs). No migration.
- **requirements.txt** now pins exact versions (the ones the tests ran on), and `UPGRADING.md` describes how to upgrade one package at a time, including re-checking the copied sign-in page after an Unfold upgrade.

## r89: search finds more

The search box (Ctrl+K from any page, or the search field in the sidebar) already found customers and jobs. It now also finds:

- **Estimates** by number (for example `J-1042-2`), customer or address
- **Invoices** by number (`INV-0012`, or the QuickBooks number once imported), customer or address
- **Notes** by what they say (a gate code, "dog in back yard"), shown as a short piece of the note with a link to the job

Each group appears only for people whose login can see it, so a crew login never sees invoices. The last item in the list, "See all results", opens a full results page (up to 25 per group) at `/app/find/?q=...`. No database change.

## r90: estimates workflow

On any estimate page, three new things:

- **Copy as new version**: makes the next version (all Good/Better/Best options if there are several) as drafts with the same lines, prices, costs, notes and tax. Nothing is sent, and the old version stays as it was. Use it when a customer wants changes.
- **Mark as accepted**: for customers who said yes on paper, by phone, by email or in person (online acceptance already did all of this by itself). It marks the estimate accepted (other options of that version are declined), sets the job's price and sold date, records a contract and a note naming who did it, and moves the job to Contracted if it is earlier in the pipeline. You can also have it draft a deposit invoice for a percent of the total (only for logins that may create invoices). It will not accept an estimate with no lines, a $0 total, or one already accepted.
- **Cost and margin**: people who can see job costs (the same people who see Profit) see cost and margin on the estimate page and a Margin column in the estimates list. Everyone else sees neither.

Also: choosing a price-book item on an estimate line now fills in the description, price and cost right away, instead of only after saving. You can still change them. No database change.

## r91: estimate follow-ups

A new **Estimate follow-ups** page (sidebar, under Estimates) lists estimates that went out and have had no answer. Pick how long they have been quiet (3, 5, 7 or 14 days; 5 is the default). Each row shows the customer, address, total, how long ago it was sent, whether the customer opened it, and how many reminders have gone out. **Email a reminder** sends a short friendly email with the link to the estimate (the customer can accept or ask a question from it), saves it on the job's communications, and starts the quiet count over, so the estimate drops off the list until it has been quiet again.

- Good/Better/Best options count as one estimate and get one reminder.
- Estimates that were accepted, declined, still drafts, or on lost jobs are not listed.
- A second reminder inside 2 days is refused (stops double-clicks and two people reminding the same customer).
- No email on file means no button; the row shows the phone number instead.
- The Estimates list has a "Need a follow-up" card linking here when anything is waiting.
- People who can only view estimates see the list but not the button. No database change.

## r92: My work

A new **My work** page (sidebar, top) for salespeople and project managers. It shows only the jobs where the signed-in person is the **sales rep** or the **project manager** (set on the job), so nobody has to filter the big lists:

- **Open jobs**, with stage chips, role (Sales / PM), price and the next scheduled visit
- **Visits in the next 7 days** on their jobs
- **Estimates waiting on an answer** (jobs where they are the sales rep; late ones are red) with a link to Estimate follow-ups, and **Sold this month**
- **Invoices still owed** on their jobs

Each part shows only if that login may see that kind of record, so a PM never sees money they should not. The page needs the login to be linked to an employee (Setup > Users); otherwise it says so. Crew leads and laborers, who have no job access, are sent to My day. No database change.

## r93: QuickBooks import fixed for the real reports

Tested against real QuickBooks exports (Sales by Product/Service Detail and Purchase Order Detail). Changes:

- Section rows and "Total for ..." rows are skipped. Before, they were added to the invoice above them as extra lines and inflated totals.
- The Balance column in Sales by Product/Service Detail is a running subtotal, not what a customer owes, so it is no longer read as an open balance. If a report has no open balance, the preview now warns that every invoice will import as unpaid.
- Customer names like `Williams, Anne and Drew:Gutters 2026.07.16` now match a Topside customer in any word order, and the date in the job part (the Housecall Pro job's created date) picks the right job when a customer has several. These matches import without ticking the box; name-only matches still need it. Two jobs with the same date are left unmatched, never guessed.
- Purchase Order Detail: the vendor is read from Source Name and the customer/job from Name. Windows-encoded files (curly quotes) now upload.
- Line descriptions are one tidy line (the "Company will complete the following:" lead-in is dropped) and start with the report's section name (for example "Fasteners - Clamp"). Zero-dollar invoices and empty $0 lines are ignored.

No database change.

## r94 - QuickBooks: Open Invoices report (paid / partly paid / unpaid)

Setup > Import from QuickBooks > Invoices now has an optional second file box for the QuickBooks **Open Invoices** report (CSV).
- An invoice **not** on the open list is recorded as paid in full; one that is listed with less than its total owed gets a payment for the difference; a listed one owing the full amount stays unpaid. Missing due dates are filled from the report.
- Payments are dated the invoice date and marked "Imported from QuickBooks (date and method unknown)" (the report does not say when or how they were paid).
- The preview shows paid / partly paid / still unpaid counts, owed invoices that could not be attached to a job, and payments or credits QuickBooks has not applied to any invoice (never imported; ask the accountant to apply them).
- Running the import again with the open report adds the missing payments to invoices that were already brought in without any (nothing is duplicated).

## r95 - QuickBooks: job costs, and purchase orders as Placed

- **Job costs.** Setup > Import from QuickBooks has a third report kind, *Job costs (Job Profitability Summary)*. Each QuickBooks job row (customer, job label with its date) is matched to a Topside job the same way as invoices (customer plus the date in the label; customer name alone only if you tick the box). The job's actual cost is saved as one lump figure. It **replaces** what Topside adds up for that job (materials, labor, subs) on the job's cost summary, the overview and the Job profit report, and the job form says so. Importing again replaces the figures, never adds. Jobs with a $0 cost are ignored.
- **Job profit report** now includes Housecall Pro-imported jobs that have a QuickBooks cost (before, only jobs created in Topside appeared).
- **Purchase orders come in as Placed** (planned materials), not Delivered, because the accountant only prices a PO when the vendor's invoice arrives. Priced lines still count toward a job's cost until a QuickBooks job cost replaces them, so nothing is counted twice.
- Splitting the cost into categories (materials, subs and so on) would need the per-job Detail report and is not built yet.

## r96 - QuickBooks: per-job detail report (split a job's cost)

- On a job's page, *Costs > Add the QuickBooks detail report for this job* (or `/app/jobs/<id>/qbo-detail/`) takes that one job's **Job Profitability Detail** CSV. It shows the split first, and nothing is saved until you confirm.
- The report's sections are sorted into: materials (P.O. ITEMS, with tax and delivery), subcontractors (Parts > Labor), in-house payroll (Service > Payroll), credit card fees, and other. The pieces always add up to the report's TOTAL; anything unexplained shows as Other.
- The job's cost becomes the QuickBooks total, and the job page, overview and Job profit report show the split. *Remove the QuickBooks cost* on the same page goes back to what Topside adds up.
- **Branding > Job costs > Count credit card fees** (off by default): the customer's card surcharge is revenue in QuickBooks but not part of the contract total, so counting the fee makes card-paid jobs look about 3% worse than they are. With it off the fee is left out of margin; the job page still shows it. Jobs with only the lump-sum import are unaffected.

## r97 - The test file is split into pieces

`core/tests.py` (10,000+ lines) is now the folder `core/tests/`, one file per area. Nothing about the tests changed; the same ones run.

| File | What it covers |
|---|---|
| `common.py` | Shared imports, helper functions, sample report text and the base classes the tests build on |
| `test_board.py` | Schedule board lanes, placement, conflicts, moves, rain-outs, crew matching, split days |
| `test_visits.py` | Visit lists, job work items, crew-lead view |
| `test_reminders_places.py` | Reminder and review texts, SMS, weather, geocoding, map, places, people sorting |
| `test_pipeline.py` | The job pipeline board, entry details, stage changes, whole-dollar display |
| `test_claims_corrections.py` | Insurance claims, insurance detection, correction requests |
| `test_job_numbers_merge.py` | Job numbers, merging jobs, the job overview page |
| `test_customers_search.py` | Customer pages and directory, search, quick links, needs-attention, saved filters, change log entries |
| `test_dashboard.py` | Dashboard, My day, My work |
| `test_money.py` | Unpaid invoices, invoice printing, day sheets, the Job profit report |
| `test_estimates.py` | Estimates, sharing and accepting, follow-ups, estimate dashboard, mail settings |
| `test_reviews.py` | Review requests |
| `test_photos_cloud.py` | Photos, cloud storage, video, offline use, field mode |
| `test_backup_security.py` | Backups and restore, sign-in protection, two-step, roles, change history, error alerts |
| `test_branding.py` | Branding, app icon, landing and sign-in pages, demo package |
| `test_hcp_import.py` | Housecall Pro import |
| `test_quickbooks.py` | QuickBooks import (invoices, open invoices, purchase orders, job costs, job detail) |

Run everything with `python manage.py test --parallel 4`, or one area with, for example, `python manage.py test core.tests.test_quickbooks`.

**Upgrading from r96:** the old `core/tests.py` must be removed, or the old and new tests would both run. With git: `git rm core/tests.py`, then `git add .` and commit.

## r98 - Demo: QuickBooks numbers and sample report files (demo copy only)

- `python manage.py demo_add_quickbooks` (also run by `demo_reset --load`) gives most of the demo's finished jobs a fictional QuickBooks cost (margins from 22% to 44%, one job that lost money, a few with the full materials / subs / payroll / card-fee split) and puts planned purchase orders (status Placed, some lines unpriced) on some in-progress jobs. The six newest finished jobs are held back on purpose. Safe to run twice; refuses unless `CRM_DEMO=1`.
- On the demo only, **Setup > Import from QuickBooks** shows a "Demo: sample QuickBooks files" box with five downloads in QuickBooks' own layouts, built from the demo's jobs: Sales by Product/Service Detail, Open Invoices, Job Profitability Summary, Job Profitability Detail (one job) and Purchase Order Detail. Upload one live to show the preview, then import. They do not exist on the real site (404).
- Suggested demo path: Job profit report (costs and margins, the job that lost money) > open a job (Costs, with the split) > Import from QuickBooks > upload the invoices file plus the Open Invoices file (paid / partly paid / unpaid in the preview) > import > the job's Money card.
- On an existing demo copy run `python manage.py demo_add_quickbooks` in the Render Shell after deploying; no reset is needed.

## r99 - QuickBooks: Estimates by Job

Setup > Import from QuickBooks has a fourth report kind, *Estimates (Estimates by Job)*. The report gives one total per estimate (number, date, total) under a customer and job heading; it has no line items and no accepted or declined status, so Topside works those out:

- Estimates are matched to jobs like invoices (customer plus the date in the job name; customer name alone only if you tick the box).
- On a **sold** job (it has a price or a sold date), the estimate whose total equals the job's price is **Accepted** (the latest, if two match) and the job's other estimates are **Declined**, dated the day the winner was written.
- On an **unsold** job, an estimate up to 60 days old is **Sent** (it shows in Estimate follow-ups and "Out for an answer"); an older one is the new status **No answer**, which is not counted as waiting, won or lost. A sold job where no estimate equals the price also gets No answer.
- Each estimate comes in as its own version with one line for its total ("QuickBooks estimate 44002 (total only)") and a note saying only the total came across. The job's price, sold date and stage are not changed. Running the import again skips estimates already brought in.
- The win rate now dates a declined estimate by the day it was declined (before, by its last edit), so a big import does not look like a burst of recent losses.
- Migration 0031 (`Estimate.source_ref`, the No answer status).

## r100 - Public privacy policy and terms of use

`/privacy/` and `/terms/` are public pages (no sign-in), linked from the sign-in landing page. They use the company name, email and phone from Branding and say what Topside keeps, who sees it, how the QuickBooks connection is used (read-only accounting records, keys kept on the server, disconnect any time) and which services help run it. They exist because Intuit's developer app setup asks for a privacy policy address and an end-user agreement address. The wording is a plain-language draft; have the lawyer read it. The date is `LEGAL_UPDATED` in `core/views.py`. No migration.

Addresses for the Intuit app form: host domain `app.topsidecrm.com`; privacy `https://app.topsidecrm.com/privacy/`; terms `https://app.topsidecrm.com/terms/`; launch, redirect and disconnect addresses (`/app/quickbooks/`, `/callback/`, `/disconnect/`) come with the connection itself, a later release.

## r101 - Live QuickBooks connection

**Setup > QuickBooks connection** (owners) connects Topside to the company's QuickBooks (Intuit Enterprise Suite / QuickBooks Online) so estimates and invoices can be pulled in with one button. It only reads. Nothing runs by itself: QuickBooks is contacted only when an owner presses Connect, an import button or Disconnect.

- **Server settings** (Render > Environment): `QBO_CLIENT_ID`, `QBO_CLIENT_SECRET` (from your app at developer.intuit.com), `QBO_ENVIRONMENT` = `sandbox` (Intuit's fake companies, the default) or `production`. Optional `QBO_REDIRECT_URI` (normally blank; it is `https://app.topsidecrm.com/app/quickbooks/callback/` and must be listed in the Intuit app). New package `cryptography`.
- **Connecting** needs two-step sign-in on the owner's own login. The demo copy never connects. A random `state` value is kept in the session and checked on return (CSRF).
- **Tokens** are stored encrypted in the database (key derived from `DJANGO_SECRET_KEY`; changing that key means reconnecting) and never appear on a page, in the log or in an error. The access token (about an hour) is refreshed just before a request when it has under 5 minutes left, and the new refresh token Intuit returns is saved at once. Endpoints come from Intuit's discovery document (cached a day; built-in fallbacks).
- **Failures:** temporary ones (network, 429, 5xx) are retried twice with a short wait; an expired access token is refreshed and the call repeated once; a refused login (invalid_grant), an expired refresh token or a second 401 marks the connection **Needs to be reconnected** with a Reconnect button; validation (400) and refusal (403, e.g. a feature the company's plan lacks) are explained in plain words and not retried. Every failure goes in **QuickBooks log** with Intuit's `intuit_tid` (kept 90 days).
- **Pull from QuickBooks** on the Import page (shown when connected): Estimates (with lines and QuickBooks' own Accepted / Rejected status; Closed counts as accepted on a sold job; Pending uses the r99 rules) or Invoices (with lines and the real balance, so no Open Invoices file is needed), from a start date. Same preview, matching and confirm step as a file. Job costs still come from the report files.
- Migration 0032 (`QboConnection`, `QboLog`). Code: `core/qbo_api.py`, `core/qbo_connect_views.py`; tests use a simulated Intuit (`core/tests/test_quickbooks_connect.py`).

## r102 - Customer invoice link (slice 1 of paying online)

Every invoice can now have a private link the customer opens on a phone (`/i/<long random token>/`), like the estimate link. It shows the branded invoice, payments received, the balance and, while online payment is not live, **How to pay** (call, or mail a check). Cost and margin never appear. Design: the Claude doc "Topside: paying online with QuickBooks Payments (design)"; this is its slice 1 and needs nothing from Intuit.

- **Office side:** the invoice's print page (Print this invoice, or the Print link in the invoice list) has a **Customer link** panel: *Make link live* (a draft becomes Sent), *Copy link*, *Text it* (opens your phone's text app with the link filled in), *Email the link to the customer* (a short branded email with the balance and a button; saved on the job's communications; a failed send changes nothing), and *Replace link* (the old address stops working at once). It also says how many times the customer opened it. Needs permission to change invoices; a void invoice has no link.
- **Rules:** the link works only while the invoice is Sent (not draft, not void). Opens by staff and by link-preview robots are not counted. Change history never shows the link secret. Nothing the customer can do on the live site changes any record.
- **Pay switch:** `invoice_share.pay_online_ready()` is the one place a later release turns on a Pay button for the real site (after the QuickBooks pieces are built). Today only the **demo** site shows **Pay $X now**, which records a fictional card payment for the whole balance (reference "Demo online payment (no real money)") so the whole flow can be shown. It refuses outside the demo.
- Migration 0033 (`Invoice.share_token`, `first_viewed_at`, `last_viewed_at`, `view_count`). Code: `core/invoice_share.py`, `core/invoice_share_views.py`, templates `invoice_public.html`, `invoice_email.html`; tests `core/tests/test_invoice_link.py` (28).
- Next slices from the design: 2 Payment fields and Pull payments from QuickBooks; 3 Invoice push (Topside creates the invoice in QuickBooks and the Pay button goes live); 4 card fee (parked).

## r103 - Pull payments from QuickBooks (slice 2 of paying online)

**Setup > QuickBooks connection > Pull payments** (also linked from the Import page) reads the payments in the connected QuickBooks and saves each one on the Topside invoice it paid, so the invoice, its balance and the customer's page stay right without typing. Owners only; QuickBooks is contacted only when you press Pull; it reads, never writes.

- **Preview first.** Pick a start date (default 90 days back), see every payment with its result (will save / already there / left alone / not matched), then press Save.
- **Matching** uses QuickBooks' own invoice id (remembered on the invoice once seen), else the invoice number (`Invoice.source_ref`). Never the customer name. A number shared by two Topside invoices is not guessed; a void invoice is never paid.
- **One QuickBooks payment can pay several invoices:** each invoice's share is one Topside Payment. Its `provider_ref` (`<payment id>:<invoice id>`) is unique, so pulling again, or saving a stale preview twice, never counts a payment twice.
- **Method and reference:** QuickBooks' payment method name maps to Card / Check / ACH / Cash / Insurance check (unknown = Check); the check number or card reference comes across, else "QuickBooks payment <id>".
- **Open Invoices estimates:** invoices imported with the Open Invoices report carry an estimated payment ("date and method unknown"). Real payments that add up to at least that amount replace it (the preview says so); smaller ones leave it alone, because the pull may not reach back far enough. Payments typed by hand are never replaced.
- **Not pulled:** money not applied to an invoice (unapplied amounts, deposits), payments with no invoice link, and refund receipts. The preview counts what it skipped. Refunds still go in by hand as a negative Payment. The 3% card fee is still parked (`Payment.fee_cents` exists, always 0 for now).
- Migration 0034: `Payment.provider`, `provider_ref` (unique together when set), `fee_cents`; `Invoice.qbo_id`. None of these show on forms. Code: `core/qbo_payments.py`, `core/qbo_payment_views.py`, template `qbo_payments.html`; tests `core/tests/test_quickbooks_payments.py` (20, with Intuit simulated; nothing here was run against a real QuickBooks).

## r104 - Invoice push to QuickBooks (slice 3 of paying online)

Topside can now create the invoice in QuickBooks itself, so the accountant no longer keys each one in, and the customer's page gets a **Pay online** button that opens QuickBooks' own payment page. **Off until an owner turns it on** (Setup > QuickBooks connection > *Invoices to QuickBooks*), and it never runs on the demo site. Nothing here has been run against a real QuickBooks yet; see "Check in the sandbox" below.

- **When:** the first time an invoice goes to the customer (*Make link live* or *Email the link*). If QuickBooks is down or refuses, the customer still gets the invoice; the invoice page says **Not in QuickBooks yet** with the reason, and a **Send to QuickBooks** button tries again. An unchanged invoice is never sent twice; after an edit the button reads **Update in QuickBooks** (the status line says "Changed since it was sent").
- **Customer:** found by name in QuickBooks, else created, with the accountant's naming: `Hayes, Pat and Sam` (last word moved first; names with a comma, digits or a business word such as LLC, Church or Holdings stay as typed; the typed order is also searched before creating). Each job is a **sub-customer** under them named `Roofing 2026.07.16` (label is a setting; date is the job's sold date, else its created date). The ids are remembered (`Contact.qbo_id`, `Job.qbo_id`); if QuickBooks says one no longer exists, Topside looks again.
- **Lines:** every line uses one QuickBooks item (setting, default `Services`) with its own words and price; sales tax is its own last line using a second item (default `Sales tax`), so the QuickBooks total equals the customer's. Both items must already exist with those exact names; a missing one is reported by name. DocNumber is the Topside number (`INV-0004`, also saved as `source_ref`, which is how slice 2 matches payments). `EmailStatus` is NotSet, so QuickBooks never emails the customer on its own.
- **Safe repeats:** every create/update carries a request id, so a repeated send gets the first result instead of a second invoice. A stale SyncToken (someone edited it in QuickBooks) is refreshed and retried once.
- **Void:** a void invoice shows **Void in QuickBooks** when it is still open there (QuickBooks voids rather than deletes). Topside never deletes anything in QuickBooks and never records payments there; payments still come back through Pull payments.
- **Pay button:** after the invoice is created Topside asks QuickBooks for its payment page (`include=invoiceLink`) and saves it. The customer page shows **Pay $X online** only while that address exists, online paying is on, and the invoice is open. If the company has not enabled QuickBooks Payments, Topside retries without the online-payment switches so the invoice still arrives; the customer sees the phone/check instructions.
- **Settings** (owners): on/off, online paying on/off, the two item names, the job name label.
- **Wording:** the connection page, import page and the public privacy policy and terms no longer say Topside only reads.
- Migration 0035: `QboConnection.push_invoices/item_name/tax_item_name/job_label/online_pay`, `Contact.qbo_id`, `Job.qbo_id`, `Invoice.qbo_sync_token/qbo_hash/qbo_synced_at/qbo_error/qbo_pay_url`. Code: `core/qbo_invoices.py`, `core/qbo_api.py` (new `post`), hooks in `invoice_share.make_live`, `invoice_share_views.py`, `qbo_connect_views.py`; tests `core/tests/test_quickbooks_invoices.py` (50, with a simulated QuickBooks company).
- **Check in the sandbox before the real company (these are my reading of Intuit's docs, not confirmed):** (1) sub-customer lookup and creation (`Job`, `ParentRef`, `BillWithParent`); (2) the `NON` tax code on every line when the company uses automatic sales tax; (3) that `AllowOnlineCreditCardPayment` / `AllowOnlineACHPayment` and `include=invoiceLink` return a payment page (QuickBooks Payments must be on for the company, and the invoice needs the customer's email); (4) item lookup by exact name. Intuit's production app questionnaire may also need to say the app now writes invoices.

## r105/r106 - One way to start an invoice: from the job (r106 = 50% deposit on jobs over $1,000)

Entering an invoice on the Invoices page meant picking the job from a list and filling in a header, then lines and payments in separate boxes below. Now an invoice is started in one place.

- **Job overview > Money > Invoices > + New invoice** opens one page with the job already filled in: pick Deposit / Progress / Final / Supplement / Depreciation release, and the lines are suggested from the contract. *Deposit* = a percent of the contract (50%, the usual deposit; change the percent and the amount follows). A job's first invoice defaults to a deposit only when the contract is over $1,000; smaller jobs default to one Final invoice for the whole contract. *Final* = the contract minus everything already invoiced (void invoices do not count). Progress, supplement and depreciation start as one blank line. Edit anything, add lines, set the due date (a week out to start) and press **Save draft invoice**. It lands on the invoice page with the usual Make link live / Email buttons; nothing goes to the customer or QuickBooks until sent.
- **Tax:** the contract total already includes sales tax, so suggested invoices carry 0% tax. The tax box is for a supplement or hand-priced invoice whose amounts do not include tax.
- **Invoices sidebar page:** still the place to find, filter, print, edit lines and record payments on an existing invoice. Its **Add invoice** button is gone (the old add page is refused) and the job on an existing invoice can no longer be changed.
- **Job edit page > Invoices tab:** now a read-only list (kind, status, due, total, balance) with Open and Print/send links, instead of editable header boxes with an "add another" row that made an empty invoice.
- Estimate acceptance still drafts a deposit invoice as before. No migration. Code: `core/invoice_new.py`, `core/invoice_new_views.py`, `invoice_new.html`; tests `core/tests/test_invoice_new.py` (21).

## r107 - Progress billing (AIA-style applications for payment)

Larger jobs can now be billed in applications for payment instead of a deposit and a final invoice. Either way is chosen on the job's **New invoice** page: the standard form for a deposit/final, or the **Progress billing** box at the top for applications.

- **Setup** (`Progress billing` on the New invoice page, or *Items and retainage* on the application page): the job's **schedule of values** (the work items and what each is worth) and the **retainage percent** (10 suggested, 0 for none). The items start from the accepted estimate's lines scaled to add up to the contract total (the contract total includes tax), else one "Contract work" item; rename, split or change them freely until the first application exists, after which they lock. Work added later goes in as **change order** items (they raise the contract sum to date).
- **Application for payment** (`+ Next application for payment` on the job overview, or the same box): for each item enter the work done this period (dollars, or type the total % complete and the dollars fill in) and any materials presently stored. A running total shows completed and stored, retainage held, billed before and **this application**. Optional **Release all retainage** (normally on the last one). It saves a **draft** invoice; nothing goes to the customer or QuickBooks until sent. Claiming more than an item is worth, or nothing new, is refused; only one draft application can exist at a time; voiding an application frees its number and its work.
- **The math** (follows G702/G703): C scheduled value; D previous work; E work this period; F materials presently stored; G = D+E+F; % = G/C; H = C-G. Retainage = the percent of total completed and stored (0 when released). This application = (completed and stored - retainage) minus the total earlier applications billed. Summary lines 1 to 9 (original sum, change orders, contract sum to date, completed and stored, retainage, earned less retainage, previous applications, **current payment due**, balance to finish incl. retainage) print with the continuation sheet under the invoice, on the office print page and on the customer's page (`id="pay-application"`).
- **It is an ordinary invoice underneath:** one line, "Application for Payment No. 2, work completed through October 31, 2026 (less 10% retainage)", for the amount due, kind Progress. So payments, balance, the customer link, the emailed link, Who owes us money and the QuickBooks push all work unchanged (QuickBooks gets that one line). The figures are saved with the application when it is made and never change afterwards, even if a later change order or retainage change is made. Deposits or other standard invoices on the same job are separate and are not part of the applications' totals.
- **Not AIA's own forms.** AIA Documents G702 and G703 are copyrighted and licensed. This is a layout with the same columns and calculations under the heading "Application for Payment" and "Continuation sheet". If a contract requires the actual AIA forms (or an architect's certification and signatures), they have to come from AIA or its software; ask the contract holder whether this layout is accepted.
- Migration 0036: `Job.retainage_pct`, `SovLine`, `PayAppLine`, `Invoice.application_no/period_to/app_data`. Code: `core/pay_apps.py`, `core/pay_app_views.py`, templates `progress_setup.html`, `pay_app_new.html`, `_pay_app.html`; tests `core/tests/test_pay_apps.py` (32).
- Not built: editing a draft application (void it and make it again), per-item retainage columns, architect certification and signature blocks, a separate retainage percent for stored materials.

## r108 - Edit a draft application for payment

A draft progress-billing application can now be changed instead of voided and redone. **Edit this application** (top bar of the invoice page; also *Edit it* in the "still a draft" notice on the next-application page) opens the same form filled with what was saved: work this period, stored materials, dates and the release-retainage box. Saving keeps the same invoice and number and recalculates everything (earlier applications are counted once, never the draft itself). The same checks apply (over-claiming, nothing new), and a refused edit changes nothing. Once an application is sent it cannot be edited; void it and make a new one (the page says so). Retainage uses the job's current percent when a draft is re-saved.

- Because an application's amount comes from its figures, the general invoice form no longer lets you change its line, kind or tax rate; use Edit this application. Due date, status and payments still work there.
- No migration. Code: `pay_apps.update`, `pay_apps.can_edit`, `pay_app_views.pay_app_edit`; 12 more tests in `core/tests/test_pay_apps.py` (44 total).

## r109 - "Add an invoice" button
- Invoices list (sidebar): **+ Add an invoice** button at the top. It opens a short "find the job" page (search by job number, customer or address), then the job's New invoice page.
- Job overview: the Invoices section is now open by default (for people who may add invoices) and shows a blue **+ Add an invoice** button, even when the job has no invoices yet.
- Job edit form, Invoices tab: same **+ Add an invoice** button under the list, with "This job has no invoices yet." when empty.
- Both go to the job's New invoice page (suggested deposit/final lines already filled in).

## r110 - 50% deposit pre-filled when marking an estimate accepted
- On "Mark as accepted", the deposit box now starts at **50** when the estimate total is over $1,000 (0 otherwise), with a note saying why. Change it or set 0 for none.
- Stays at 0 if the job already has an invoice or uses progress billing (so a deposit isn't drafted twice).
- Nothing is created until you press Mark as accepted; the percent is still yours to change.

## r111 - Record a payment, with a card fee for phone payments
- New **Record a payment** page, opened from the invoice's print page (it replaces the old "Edit invoice / record a payment" link; **Edit invoice** is still there). Pick how they paid, the amount toward the invoice, the date and a reference.
- **Branding > Card payments > Card fee percent** (0 by default = no fee). When it is above 0 and you pick **Card**, the page fills in the fee and shows "Charge the customer $X ($A for the invoice + $F card fee)". Change the fee box only if the card terminal shows a different figure.
- The fee is kept on the payment (`fee_cents`), never on the invoice: the invoice total, balance and the job's margin do not change. The printed invoice shows "+ $F card fee" under that payment. Check and Cash payments never carry a fee.
- You cannot record more than the balance still owed, and a void invoice takes no payments. Each payment is noted in the invoice's change history.
- The Payments rows on the invoice edit form still work for corrections; they now show the card fee as read-only.
- Migration 0037. Rules in `core/card_fee.py`, page in `core/payment_new_views.py`. This does the sums only; whether and how a surcharge may be charged (Arkansas rules) is a question for the lawyer, which is why it is off until you set a percent.

## r112 - Left-side menu regrouped
- The menu now has eight sections: **Home**, **Jobs & schedule** (Pipeline, Jobs, Schedule, Visit list, Crew day sheet), **Customers** (Customers, Contacts, Properties, Review requests, Reminder texts), **Sales & money**, **Crews & labor** (now with Sort employees and subs), **Materials**, **Setup** (people, roles, sign-in, Branding, Backups, Job stages, Activity, Failed sign-ins, Error alerts) and **Imports & cleanup** (the Housecall Pro and QuickBooks tools, Merge job segments, Job numbers, Find insurance jobs, Map locations).
- Nothing was removed or renamed and every link keeps its permission, so each person still sees only the links they could see before. Menu is defined in `config/settings.py` (UNFOLD > SIDEBAR). No migration.

## r113 - Sign-in lands on the right page
- Going straight to the sign-in page (a bookmark, or a link that is not tied to a page) used to end on a "page not found" screen after signing in. The sign-in form was missing its hidden "where next" field and the site had no default landing page. Now you land on the dashboard, or on the page you asked for.
- Only addresses on this site are followed after sign-in. No migration.

## r114 - Unpaid invoices: Record payment button
- On **Unpaid invoices**, each row's last button used to open the invoice edit form. It is now **Record payment** (opens the Record a payment page from r111; only shown to people allowed to record payments) next to **Open invoice**.

## r115 - Lists open on the records you work with
- **Jobs** now opens with a **Show** filter set to *Active jobs*, which hides jobs in the Lost stage. Choose *All jobs* to see everything. Picking a stage, searching, or using a link to a specific stage shows everything automatically.
- **Estimates** opens on *Active*, which hides declined and no-answer estimates. Choose *All estimates* for the full list. Picking a status or searching shows everything.
- **Invoices** list: new **Customer** and **Payment** columns (Unpaid / Part paid / Paid), newest first.
- The "Core" heading in breadcrumbs and the app list is now **Records**.
- No migration.

## r116 - Pipeline starts at the first stage with jobs; dashboard cards 3 by 2
- **Pipeline board:** stages with no jobs now shrink to a narrow header (still valid drop targets), and the board opens scrolled to the first stage that has jobs, so you no longer see a screen of empty columns first (especially on a phone).
- **Dashboard:** the six Results cards sit three across in two rows (two across on a phone) instead of leaving "New customers" alone.
- No migration.

## r117 - Phone-friendly Jobs list, collapsible menu groups, unique icons
- **Jobs list on a phone** (screens up to tablet width): each job shows as a small card with job number, stage, address, customer and phone (the heads-up line only when the job has one). Job type, rep, contract total and sold date stay on the desktop view and on the job itself. Column sorting is a desktop feature.
- **Left menu:** Materials, Setup and Imports & cleanup are collapsible and start closed (they open by themselves when you are on one of their pages). The five daily groups stay open.
- **Menu icons:** every link now has its own icon (Crew days, Customers, Job stages, Import from QuickBooks and Find insurance jobs were sharing icons).
- No migration.

## r118 - Every menu group can be folded
- All eight headings in the left menu now fold and unfold (arrow on the right). Home to Crews & labor start open; Materials, Setup and Imports & cleanup start folded. The group holding the page you are on always opens.
- The browser remembers what you fold, per heading, on that device (this replaces the r117 setting; the three folded-by-default groups are marked `"start_closed": True` in `config/settings.py`).
- Our own copy of Unfold's menu template is in `templates/unfold/helpers/app_list.html`. No migration.

## r119 - Phone card layout for more lists
- On a phone (up to tablet width) the **Estimates**, **Invoices**, **Contacts** and **Properties** lists now show each row as a small card, like the Jobs list: Estimates (estimate, status, customer, address, total, margin if you may see it, Print / email); Invoices (job and address, customer, status, payment, balance, due date); Contacts (name, phone, email, Customer page link); Properties (address, city, contact).
- On Estimates the phone view keeps the four top cards (Out for an answer, Won, Need a follow-up, Drafts) and hides the win rate, average, salesperson table and monthly chart so the list is on screen sooner; those stay on the desktop view.
- Column sorting and the Kind/Total/Tier columns are desktop features. The Customers directory, Unpaid invoices and other pages already fit a phone and are unchanged.
- Shared CSS: `core/templates/core/_phone_cards_base.html`; each list adds its own field order (`_phone_est.html`, `_phone_inv.html`, `_phone_con.html`, `_phone_prop.html`, `_job_list_top.html`). No migration.

## r120 - Pipeline stages fold and unfold
- Tap or click a stage's heading on the Pipeline board to fold it down to just its heading and count (small arrow shows the state); tap again to open it. Press Enter or Space on the heading with the keyboard too.
- A folded stage still accepts dropped cards. The browser remembers which stages you folded on that device, and the choice survives the board's automatic refresh. No migration.

## r121 - Phone-width audit fixes
- Checked about 50 pages at phone width (390 px). Most already fit. Fixed:
  - **Estimate edit page:** the "Customer copy" links showed the text `&middot;` between them; now a real dot.
  - **Branding:** the "Your shades" colour strip ran off the right edge of a phone and pushed the page wider; it now fits.
  - **Find insurance jobs:** the three-column table is now one card per job on a phone.
  - **Employees, Users, Material orders and Job stages** lists use the phone card layout (`_phone_generic.html`).
- Left as they are on purpose (they scroll sideways inside their own box): the Schedule board, the Job profit tables, and the line-item grids on estimate and invoice edit pages. No migration.

## r122 - Customer page fits a phone
- On a phone the customer page was a little wider than the screen, and the Jobs and Invoices boxes were cut off at the right edge once they had entries (the wide table was stretching the page and the box hid the overflow). The page now stays the width of the screen, and those two tables scroll sideways inside their own boxes. Template-only change in `core/templates/core/customer_page.html`. No migration.

## r123 - Estimate and invoice lines on a phone
- On a phone (under 768 px) each line on the estimate and invoice edit pages is now a small labelled card (From the price book, What it is, Quantity, Price each, Our cost each, Order, Remove) instead of one wide row that scrolled sideways. Payments on the invoice page do the same (How paid, Amount, Received, Reference, Card fee on top). Computers still show the normal table.
- New stylesheet `core/static/core/phone_lines.css`, loaded by the Estimate and Invoice admins (`class Media`). No migration.

## r124 - Add buttons in a customer's empty boxes
- On a customer page, a customer with no jobs now has a **+ Add a job** button in the Jobs box (the new job starts with that customer already picked). In the Invoices box:
  - a customer with one job and no invoices gets **+ Add an invoice**, straight to that job's New invoice page;
  - a customer with several jobs gets the same button, which opens the "find the job" page already searched for their name;
  - a customer with no jobs sees a note that invoices start from a job, so add a job first.
- The buttons only show to people allowed to add jobs or invoices, and disappear once the box has entries. No migration.

## r125 - Job checklists
Crew (and the office) can now tick off a list of things on a job, for example a roof inspection or a final walkthrough.
- **Templates:** Setup > Checklist templates. Write a list once (what to check, which items need a photo, optionally "finish before this stage"). Adding a template to a job copies it, so editing the template later never changes jobs already started. A template can be switched off without deleting it.
- **Adding to a job:** Job overview > Checklists > "+ Add checklist", or on a visit card in My day. Crew on the job can add one themselves.
- **Filling in (phone first):** big tap boxes, a progress bar, an optional note per item, and a camera button. An item marked "photo required" can't be ticked until it has a picture; the picture also lands in the job's photos with the checklist and item in its caption. The app records who ticked each item and when, and the job's Activity history records it too.
- **Holding a job back:** if a template says "finish before Complete" (or any stage), the job can't be moved into that stage (pipeline board or the job's edit form) until the checklist is finished. The message says which checklist is holding it.
- **Printable copy:** the checklist page's "Printable copy" button shows a clean sheet with the items, who ticked them and when, notes and photos, ready to print or save as PDF for the customer. There's a switch to hide the names.
- Office gets full access to checklists, project managers can add and change them, sales and dispatchers can view. New migration 0038 (also gives the existing roles those permissions).
- On a phone the template editor's items are cards (more rules in `core/static/core/phone_lines.css`).
- Code: `core/checklists.py` (rules), `core/checklist_views.py` (pages), `core/templates/core/checklist.html` and `checklist_report.html`; tests in `core/tests/test_checklists.py`.

## r126 - Checklist sections, Required items, and the Operations checklist

- Checklist template items can now be **Section headings** (a title with no tick box, like "Step One - Fundamentals") and can be marked **Required** or not. A checklist counts as finished when every Required item is ticked (if none is marked Required, every item is). Optional items still show a tick box and note, labelled "Optional".
- Headings show on the phone page and the printable copy. Migration 0039 adds the fields.
- Migration 0040 adds the starter template **"Operations checklist: Re-roofs and Service"** (five Steps, Step One's first four items Required) with Housecall Pro wording removed. Items whose wording was cut off in the screenshots end in "..." - finish them under Setup > Checklist templates. It has no stage hold set.
- Fixed: a checklist with no "finish before" stage no longer breaks its page.

## r127 - The app moves from /admin/ to /app/

- Every page now lives under **/app/** (for example `app.topsidecrm.com/app/`) instead of `/admin/`. Old addresses (bookmarks, phone home-screen shortcuts, links in old emails) redirect to the matching /app/ page, keeping any filters in the address.
- Saved filters are moved to the new addresses by migration 0041, so none are lost. The offline pages (My day, Field mode, job photos) are re-saved by the phone on its next visit.
- **QuickBooks:** the return address is now `https://app.topsidecrm.com/app/quickbooks/callback/`. When the connection is set up with Intuit, list that one (and set `QBO_REDIRECT_URI` on Render to it if it is filled in). The old address would still redirect, but use the new one.
- The checklist picker on a job's overview no longer pokes outside its card when a checklist has a long name.

## r128 - Dark mode: the checklist picker

- The "add a checklist" dropdown on a job's overview used the browser's default colours, which left it white on white in dark mode. It now follows the page's light and dark colours.

## r129 - Contacts and Properties hidden from the menu

- The Customers group no longer lists **Contacts** and **Properties** (the Customers page and its search cover both). The pages themselves are untouched and still open from links inside the app, and the lists can be put back in the menu later. No database change.

## r130 - Text sign-up page and consent records

- New public page **`/texts/`** (for example `app.topsidecrm.com/texts/`): name, mobile number, and an unticked box with the consent wording (message frequency varies, rates may apply, STOP/HELP, not a condition of purchase), plus privacy and terms links. It shows nothing private. Use its address as the opt-in page in the Twilio registration.
- Signing up matches the person to a contact by phone number (any number format) and records the agreement, or creates a new contact (source "Text sign-up page"). Either way the contact is set to prefer Text. The same screen is shown whether or not they were already a customer. Each sign-up (name, number, connection address, the exact wording shown, and whether the confirmation went out) is also saved.
- A **confirmation text** goes out when Twilio is set up, at most one per number per day. If Twilio accepts it, an earlier STOP on that contact is cleared; if the number is still blocked by Twilio, it stays "Do not text". Spam protection: a hidden box robots fill in, and 6 sign-ups per hour per connection.
- Each **contact** has "Agreed to texts on" and "How they agreed" (text sign-up page / said yes out loud / signed or ticked a form). Staff record verbal or written yes on the contact; the date fills in when they save. The customer page shows the status with a **Copy sign-up link** button.
- **Setup > Branding > Appointment reminder texts > "Only text customers who agreed"**: when on, visit reminders and review texts sent from the app go only to customers who agreed (the Reminder texts page shows "Has not agreed to get texts yet" for the others). Turned ON for existing installs by migration 0044. Texting from your own phone is not affected.
- The privacy policy and terms now cover text messages (Twilio's registration checks for this). Migrations 0043 and 0044.

## r131 - "Text sender name": the sign-up page matches the text registration

- New Branding setting **Text sender name** (Setup > Branding > Appointment reminder texts), "Topside CRM" by default: the name the text-message service is registered under. Leave it empty to use just the company name.
- The **text sign-up page** now says "Texts are sent by Topside CRM on behalf of <company>", the tick-box agreement says the same (and that exact wording is what is saved with each sign-up), the **confirmation text** opens "Topside CRM for <company>:", and the **privacy policy** names the sender.
- Reminder and review texts are unchanged: edit the reminder wording under Branding if you want it to open the same way. Migration 0045.

## r132 - Sign-in page: easier-to-see boxes

- The Username, Password and Two-step code boxes on the sign-in page had almost no border or fill, so in dark mode (and faintly in light mode) they disappeared into the page. They now have a clear outline, a slightly lighter fill in dark mode, rounded corners, and a coloured outline when you click into one. No database change.

## r133 - Dashboard first in the Home menu

- **Dashboard** is now the first item under Home (above My work). Menu order only; nothing else changes.

## r134 - Backups and Test restore no longer run a small server out of memory

- **Problem:** pressing **Test restore** on Render ended in a 502 and "memory exceeded". The backup was being read into memory in full, twice, and then a third time while loading, which a 512 MB server can't spare.
- **Fix:** backups are now read **one record at a time** (making a backup, checking it, Test restore and a real restore). To load, the backup is cut into small temporary pieces that Django loads together in one all-or-nothing step, and the pieces are deleted afterwards. With 80,000 records the whole test restore peaked at about 79 MB, where the old way needed over 325 MB just to hold the file. Nothing about the backup files themselves changed, so old backups still work.
- **Longer time allowed:** `render.yaml` now lets a page take up to 3 minutes (`--timeout 180`, was 60) so a long restore isn't cut off. If your Render service's Start Command was typed in the dashboard instead of coming from this file, change `--timeout 60` to `--timeout 180` there too. No database change.

## r135 - Backups page: "What is in the database"

- New card on **Setup > Backups** showing the total number of records and the biggest groups (for example "Estimate lines 52,000 · Communications 31,000"). It's there to explain a large backup, which also helps judge how long Test restore will take. Read-only; no database change.

## r136 - Search button on the Customers page

- A **Search** button now sits next to the search box on Customers. Typing still searches as you go; the button (or pressing Enter) searches right away. No database change.

## r137 - Customers search: easier-to-read highlighted jobs in dark mode

- Jobs that match your search were shown in dark brown with blue text, which was hard to read. In dark mode they now sit on a soft navy band with a purple edge and light text; light mode keeps its pale yellow, with the same purple edge. A matched job that is closed or paid is no longer faded, so it stays as readable as the rest. The Visit list uses the same style. No database change.

## r138 - Customer link for a checklist, and checklist photos in the photo report

- **Customer link (migration 0046).** On a checklist's page there is now a **Customer link** card (for people who can change checklists, so the office and project managers, not crew). **Make a customer link** creates a private address like `app.topsidecrm.com/c/<long random code>/` that opens on any phone with no sign-in. The customer sees the checklist's name, the job address, how many items are done, each item with a tick and the date and time it was done, and its photo (tap to enlarge), plus a Print / save as PDF button. It **never shows who ticked an item or the crew's notes**. **Copy link** copies it; **New link** replaces it (the old one stops working at once); **Turn link off** removes it. Each of these is written to the job's history. With no link, nothing is public.
- Photos on that page go through a route that only serves pictures belonging to that one checklist (the rest of the job's photos stay staff-only). When photos are in R2, the customer's phone is sent to a short-lived private link (15 minutes).
- A checklist with optional items shows "All required items finished" once the required ones are done, and "Finished" only when every item is.
- **Checklist photos in the photo report.** Pictures taken for a checklist item (they were already in the job's photos and the report) now carry a **Checklist** label and the checklist and item name in bold, instead of a plain caption. The report has a new **Leave out checklist photos / Include checklist photos** button (shown when the job has any); the choice is kept when you open the report for a hand-picked set of photos.
- Not built (could be next): emailing the link from the checklist page; a "viewed by the customer" count; letting the customer sign off.

## r139 - Estimate appointments (migration 0047)

- New appointment type **Estimate appointment** for estimator and inspection visits. Choose it when you add a schedule entry, and put the estimator in **employees**. It shows in that person's lane on the Schedule, on My day and in the Visit list, in its own rose color. With nobody assigned it lands in **Needs assignment**. Like inspections it counts as weather-sensitive, so "rained out" can move it. The demo now shows one.

## r140 - Schedule by the hour

- A new **By the hour** button on the Schedule opens one day with hours down the side (6am to 8pm, wider if a visit runs outside that) and a column per person or crew that has something that day. Blocks are placed and sized by time, long visits show on every day they cover, and tapping a block opens the visit. **Prev / Today / Next**, a date box, **People / Crews** and **Week view** are along the top. Read-only for now; moving visits is still done on the week view. No database change.

## r141 - Buildings (migration 0048)

- A new optional level under an address: **Customer, address, building, jobs.** A property's page now has a **Buildings** table (name and notes) for adding Building C, Clubhouse, Gym and so on. A job has an optional **Building** box (type to search) next to its address; a building from a different address is refused. Existing jobs are untouched and need no building.
- On **Customers**, a customer with at least one job in a building shows jobs grouped by address, then building (repeat repairs on the same building sit together), with jobs that have no building directly under the address. Customers with no buildings look exactly as before. Searching a building name highlights its jobs. Deleting a building keeps its jobs. Backups include buildings automatically.
- Not built (could be next): showing the building on the schedule bars, the job list and the customer page; bulk-adding buildings; an import column for building names.

## r142 - New estimate button and a choice when you click a lane

- The Dashboard has a **+ New estimate** button next to New customer and New job (for people who can add schedule entries). It opens the new visit form with "Estimate appointment" chosen, today's date, and 9:00 to 10:00 filled in; pick the job and the estimator.
- On the Schedule, clicking an empty day in a lane now pops up a small menu: **Schedule a visit** or **Estimate appointment**. Either one opens the form with that day and that lane's person, crew or sub filled in; estimates default to 9:00 to 10:00, visits to 7:00 to 3:00. No database change.

## r143 - Click to add on the by-the-hour view

- On **By the hour**, clicking an empty spot in a person's or crew's column opens the same small menu (**Schedule a visit** or **Estimate appointment**) showing the half hour you clicked. The form opens with that day, that start time and that person or crew filled in (estimates run one hour, visits eight, never past midnight). Every person (or crew in Crews mode) now has a column even with nothing booked, so there is always somewhere to click; subs and the unassigned lanes appear only when they have something that day. After saving you return to the week board. No database change.

## r144 - Who-to-show filter on the by-the-hour view, and the slow "Add visit" form fixed

- **Filter.** The by-the-hour page has the same **Show: everyone** picker as the week board (tick people or crews, All / None / Just me, toggle a group). The choice is remembered on that device and **shared with the week board**, so picking three estimators in one shows the same three in the other; Prev, Next, Week view and the date box keep it, and "Show everyone" clears it.
- **Add visit lag (no database change).** The Add / Edit visit form had a "Rescheduled from" dropdown that listed every visit ever booked, and built each label with two separate database lookups (job, then address). With about 15,000 visits that was thousands of queries and a page over a megabyte. On a test copy sized like the real data the form took about 13 seconds; now it takes under 0.2. "Rescheduled from" is now a read-only line (the rain-out move fills it, never a person). The job search boxes (here and on the job form's address search) also stopped looking up each address one at a time. Tests assert the form's query count no longer grows with the number of visits.

## r145 - Faster job search boxes (migration 0049)

- The search that finds a job while you type (the Job box on Add visit, time entries, estimates and the like, and the Jobs list search) used one big database query that joined jobs, addresses and customers. On a copy of the real thing (22,000 jobs, 30,000 properties, 27,000 customers, on PostgreSQL) it took about 90 ms per keystroke here, more on a hosted database. It now takes about 30 ms: the matching is written as three small look-ups (job number or Housecall Pro number, address, customer name), and migration 0049 adds **trigram search indexes** (the `pg_trgm` extension) on exactly those columns. Results are unchanged: any part of a number, address or name, any capitalization, and every word must match.
- The migration only acts on PostgreSQL (the live site) and does nothing on a local SQLite copy. If the database does not allow the extension it prints a note and carries on; searches still work, just not as fast.
- Not changed: the **Customers** page search reads the whole customer list in Python each time (about a third of a second on the copy above, growing as the data grows). That is the next thing to speed up if it feels slow.

## r146 - Faster Customers search (migration 0050)

- The Customers page used to read every customer, address, job, claim and visit into memory on every keystroke and then filter and sort them in Python. It now works in two steps: the database first finds which customers match all your words (name, email, phone in any formatting, address, zip, job number, claim number or carrier, building), a light pass ranks and counts just those, and the full details (jobs, visits, buildings) are loaded only for the 40 customers on screen. Results, order, highlighting, which customers open on their own, counts and paging are identical; a test builds random customers and checks the new search against a frozen copy of the old one over many searches and filter combinations.
- On a PostgreSQL copy sized like the live data (27,000 customers, 22,000 jobs, 15,000 visits): opening the page about 490 ms to 95 ms, "smith" 300 to 70 ms, "smith oak" 280 to 50 ms, a search with no matches 280 to 15 ms. Migration 0050 adds more search indexes for it (email, Housecall Pro customer id, zip, claim number, carrier, building name); it does nothing on SQLite and carries on if the database refuses the extension.
- The live search no longer fires for a single letter (it matches almost everyone, so it is the slow case); type a second letter, or press Search. Phone-number searches still read every phone number (a quick scan); a stored digits-only column would speed that up if it ever matters.

## r147 - Cancel button on every "new ..." form

- Every add form (new customer, job, estimate, visit, property, and the rest) now has a **Cancel** button at the left of the save bar, next to Save, Save and continue editing and Save and add another. It saves nothing and takes you back to the page you came from (the dashboard, a customer, the schedule), or to that list if you opened the form directly. Edit forms and the small pop-up add windows are unchanged. This is our own copy of Unfold's save bar, `templates/admin/submit_line.html` (compare it with Unfold's if Unfold is upgraded). No database change.

## r148 - Job names ("Re-roof 2026.10.02")

- Every job has a **Job name**. A new job is filled in for you from its type and today's date: Re-roof (retail or insurance), Repair, or Commercial, then `YYYY.MM.DD`. Type over it with anything you like; changing the job type on the new-job form swaps the prefix while the name is still the suggestion.
- Jobs already in the system keep a blank name (their original start dates aren't known), and saving them never renames them. Type a name on any job's Edit page.
- Searching finds jobs by name (Jobs list, every job picker, the Customers page). Job pickers now read `number · customer · name · address`, so customer names still show.
- The name appears on the Jobs list, the Customers page job rows, and is what QuickBooks invoices file the job under (blank names fall back to the old "Label date" form).
- Migration 0051 adds the field (and a search index on PostgreSQL). Code: `core/job_names.py`, `core/static/core/job_name.js`.

## r149 - Newest-first customer and address pickers

- The customer (Primary contact) and address (Site) pickers on the job form had no sort order, so with thousands of records a customer or address you had just added could be anywhere in the list. Contacts and Properties now sort newest first (`ordering = ("-pk",)` on `ContactAdmin` and `PropertyAdmin`), so a new one is the first entry when you open a picker. Typing a name still finds it, as before.

## r150 - The job form's Site box follows the customer

- On a new or edited job, **Primary contact now comes before Site**. Once a customer is picked, the Site list shows only that customer's addresses, with a "Show all addresses" link under the box (and a link back).
- If the Site is empty and the customer has exactly one address, it is picked for you (including a brand-new customer you just added with an address in the new-contact window).
- "Add another site" (the three-dot menu beside Site) opens with the customer already filled in.
- In the "show all" view each address is labelled with its customer, e.g. `9 Beta Rd, Conway (Bo Beta)`.
- Fixed in the same release: the Job name's prefix swap when changing job type (r148) did not run, because the script loaded before the form existed. It now waits for the page.
- Code: `core/static/core/job_site.js`, `core/static/core/job_name.js`, `JobAwareAutocompleteView` in `core/admin.py` (the picker asks for `contact=<id>`).

## r151 - A fuller time picker

- Every time box (schedule visits, time entries, estimates and so on) now opens a list of times **every 15 minutes, 12:00 AM to 11:45 PM** from its clock icon, or by clicking the box. Django's built-in popup only offered Now, Midnight, 6 a.m., Noon and 6 p.m.
- Typing still works and is tidied up when you leave the box: `7`, `7a`, `7:30 pm`, `1530`, `noon`, `midnight`. With no AM/PM typed, 1 to 5 means the afternoon (`445` becomes 4:45 PM); 6 to 11 stay morning. Anything not understood is left alone for the form to report.
- The box keeps its usual 24-hour value, so saving and everything downstream is unchanged. Code: `core/static/core/time_choices.js`, loaded on every page through Unfold's `SCRIPTS` setting in `config/settings.py`.

## r152 - Job material lists

Every job can now have a material list (what to order and load for the job).

- **Where:** a Materials card on the job overview, and a "Material list" row on a crew member's visit in My day.
- **Fill it three ways:** type items (or pick from the price book), "Add from template" (Setup > Material list templates), or "Copy from estimate" (material lines only; labor is skipped and nothing is added twice).
- **Colors:** set Shingle color and Fixture color once; write `{shingle}` or `{fixture}` in an item and the color is filled in.
- **Office checks things off** (the warehouse manager's tracking); each check records who and when. **Crews on the job see the list read-only** on their phones.
- **Print** gives a clean sheet with check boxes.
- Office, Project manager and Dispatcher roles get access automatically (migration 0052). No new settings.
- Next release (r153): turn ticked lines into a supplier purchase order with a PO number, plus ordered/delivered tracking.

## r153 - Purchase orders from the material list

- **Make a purchase order** (job > Materials > Purchase orders): pick the supplier, an optional delivery date and window, and which unordered lines go on it. Lines show "On PO 13670" afterwards and cannot be ordered twice. Colors are filled into the line text.
- **PO numbers** come from a counter you set at **Setup > Job numbers > Purchase order numbers** (type the number the next PO should have, for example 13670). Numbers already used are skipped. With no counter set it carries on from the highest number in use, or starts at 1.
- **Print** a PO: company, date, P.O. No., vendor, ship-to (job address), lines with qty and unit, delivery date/note and the shingle and fixture colors.
- **Mark placed / delivered** from the same card. Orders start as drafts.
- Migration 0053 adds the counter, `po_number` and `delivery_note` on orders, a unit on order lines, and the link from list lines to their PO.

## r154 - Warehouse role and subcontractor purchase orders

- **Warehouse role** (Employee role "Warehouse"): can view jobs, customers and the schedule, make and check off material lists, make and print supplier purchase orders, and manage suppliers. No access to money (estimates, invoices, payments, time). Set it on the person's employee record like any other role. The group is created automatically on deploy.
- **Subcontractor purchase orders:** on a sub work order, "Make and print PO" (also a column in the list). The first print takes the next PO number from the same counter as supplier POs (Setup > Job numbers), so the numbers never repeat. Fill in the work order's job description and breakdown, install dates, special instructions and (if different from squares times rate) the PO total. The project manager comes from the job.
- **Contract terms:** paste your standard subcontractor agreement once under Branding > Subcontractor purchase orders; it prints on every sub PO. Nothing is built in.
- Migration 0054.

## r155 - Shop, travel and training time, and the Payroll hours report

- **Non-job time on the clock:** My day (under the job picker) and Field mode have "Shop / yard", "Travel" and "Training" buttons. They use the same clock as jobs, so a person is still only clocked in once at a time, and the same break, undo and "Fix a time" tools work. This time is paid time on the clock but is never counted as job cost. Office staff can also add such an entry under Time entries by choosing the kind and leaving the job empty. A missed shift on a non-job activity is added by the office (the crew "Fix a time > add a shift" still asks for a job).
- **Payroll hours** (Crews & labor): one row per person for a Monday-to-Sunday week with each day's hours, job / shop / travel / training hours, total, hours over 40, and entries not yet approved. Entries still clocked in are flagged and not counted. Pick any week; "Download CSV" gives the same table for payroll. Anyone who can see Time entries can open it. It shows hours only, never pay rates.
- Migration 0055 (a time entry may have no job; a database rule keeps "on a job" entries tied to a job and other kinds job-free).

### Demo payroll hours (r156)
- `python manage.py demo_add_payroll` (also run by `demo_reset --load`; if there is no field crew yet it first adds five fictional people with pay rates) adds about three and a half weeks of fictional clocked hours for the demo's field crew: regular days on open jobs, shop and travel time, a training morning, one person over 40 hours, and the most recent weeks left unapproved. Safe to run twice; refuses unless `CRM_DEMO=1`. On an existing demo copy, run it in the Render Shell after deploying; no reset is needed.

## r158 - Sales report

**Sales & money > Sales report** (anyone who can see jobs and estimates). Pick how to group (sales rep, lead source, job type, or month), the latest year, full years or year to date, and optionally one job type or one rep.
- **Headline cards:** the latest year against the year before for leads, estimates sent, jobs sold, sold dollars, leads-to-sold % and estimates-to-sold %.
- **Table for the latest year:** per group: leads, estimates sent, jobs sold, sold $ (and change vs last year), leads to sold %, estimates to sold %, average job and days to sell.
- **Three years side by side:** pick any figure and see it for the three years with the change.
- **Download CSV** of every group and year.
- How things are counted is under "How these are counted" on the page. Older years only know about leads that became jobs in Housecall Pro, so their leads-to-sold % can look higher than the real one. Lead sources are the free text on the job (upper and lower case are merged). No migration.

## r159 - Quoted vs actual margin

New page **Sales & money > Quoted vs actual margin** (same access as Job profit). For each sold job it shows the margin quoted on the accepted estimate (price less the costs saved on its lines, before tax) next to the job's real margin (the Job profit figures, QuickBooks cost included), and the slip in points and dollars. Totals, plus a breakdown by sales rep and by job type, show where jobs come in under the quote. Filters: when sold, finished jobs only or all, job type, rep, search; sorts by biggest slip. CSV download. Jobs with no accepted estimate, an estimate with no costs, or no job costs yet are listed with a note and left out of the totals; a changed contract (change order) is noted. No database changes.

## r160 - Prospects

New **Customers > Prospects** list: a lighter record for someone who might become a customer (name, phone, email, address, source, what they are looking for, owner, follow-up date, notes). A prospect moves through New, Contacted, Being vetted, Qualified, Not a fit. Three vetting boxes (reached them, property confirmed, decision maker) show a Vetted tick in the list. Once a prospect is Qualified, **Make customer** creates the customer and property (or reuses an existing customer with the same phone or email, so no duplicates) and takes you to the customer page; the prospect keeps a link to it and is marked Became a customer. Prospects cannot get jobs or estimates until converted. Owner and Office have full access, Sales can add and change; existing roles are updated by migration 0056.

## r161 - Report builder (with prospect conversions)

New **Sales & money > Report builder**. Pick what to report on: **Jobs** (every stage, including lost), **Estimates** or **Prospects**. Add as many filters as you like (text contains/is/blank, numbers and dollars at least/at most, dates on/after/before/in the last N days, stage, rep, type, status and so on), choose the columns, sort, and optionally **summarize by** a field (stage, type, rep, source, status...). **Download CSV** gives every row; the screen shows the first 500. **Save report** keeps the settings under a name (optionally shared with everyone who can see that kind of report); saved reports run fresh each time they are opened. Ready-made reports are listed at the top.

**Prospects to conversions:** summarizing prospects by source, sales rep, status or what they were looking for shows, for each group, how many prospects there are, how many became customers, were not a fit or are still open, the conversion rate (and the rate among decided prospects), the average days to convert, and the jobs sold and dollars sold to the customers they became. Ready-made: by source and by sales rep.

Access follows the data: you see the report types you can already view (jobs, estimates, prospects). Migration 0057 adds the saved-reports table.

## r162 - Job notes to QuickBooks (Intuit Enterprise Suite)

New setting on **QuickBooks > Invoices to QuickBooks**: **Send job notes to QuickBooks whenever a note is saved** (off until an owner turns it on). When on, saving, editing or deleting a note on a job updates the **Notes** box of that job's customer in QuickBooks. Topside writes one labeled block, `[Topside notes]` ... `[/Topside notes]`, newest and pinned notes first with date and author; anything else typed in that box is left alone. QuickBooks limits the box to 2,000 characters, so long note histories are cut to fit with a "(+N more in Topside)" line. The send runs in the background, so saving a note is never slowed or blocked by QuickBooks; a failure is kept on the job and in the QuickBooks log, and the next note retries. Only jobs already in QuickBooks (a first invoice has gone over) are touched, so a note on a lead never creates a customer there; the notes go over right after that first invoice. **Send all job notes now** catches up jobs that already have notes. Never runs on the demo site. Migration 0058. (From r163 only notes marked Send to QuickBooks go over.)

## r163 - Choose which notes go to QuickBooks; Invoices and Customers in the report builder

**Notes:** only notes marked **Send to QuickBooks** go into the job's QuickBooks Notes box (when sending notes is turned on). Mark a note with the tick box when you log it from the board or customer page, in the Notes tab of a job, or later with the **send to QuickBooks / don't send** link beside each note on the job overview. Unmarking a note removes it from the QuickBooks block. Saving a note that is not marked makes no call to QuickBooks at all. **Send all job notes now** re-sends every job that has marked notes. Migration 0059.

**Report builder:** two new subjects. **Invoices**: invoice number, job, customer, kind, status, sent and due dates, subtotal, total with tax, paid, balance due, QuickBooks id; summarize by status, kind, job type or rep with totals, paid and balance; ready-made *Unpaid invoices* and *Invoices by status*. **Customers**: name, phone, email, first address, city, ZIP, source, added date, number of properties and jobs, contract total across all jobs, do-not-text, QuickBooks id; summarize by source or city; ready-made *Customers by source* and *Customers who asked not to be texted*. Access follows the data (invoice view for invoices, customer view for customers).

## r164 - Demo: sales history, prospects and saved reports (demo copy only)

`python manage.py demo_add_pipeline` (also run by `demo_reset --load`) gives the demo site what the new reports need: two earlier years of jobs (sold and finished, with estimates and paid invoices) plus leads that never sold in every year, so the **Sales report** has a real three-year comparison and honest leads-to-sold numbers; about two dozen **prospects** (a dozen converted into the demo's own customers, the rest not a fit, qualified, being vetted, contacted or new, with follow-ups due) so **Prospects to customers** shows rates, days to convert and dollars sold; and four shared saved reports in the **Report builder**. Safe to run twice; refuses unless `CRM_DEMO=1`. On an existing demo site run it in the Render Shell after deploying; no reset needed. Also: the demo QuickBooks costs now hold back the newest *finished* jobs (by completed date), and the report builder accepts settings given as plain lists. No migration.

## r165: privacy policy and terms rewritten for the carrier text-message review
Twilio rejected the campaign (errors 30908, 30882) because the public privacy policy and terms did not clearly carry the required text-messaging language. `/privacy/` now has a customer-facing "Text messaging (SMS) privacy" section with the standard no-sharing-for-marketing statement. `/terms/` now opens with "Text message program terms": program name and what it sends, how to join, message frequency, rates, STOP, HELP, carrier disclaimer, contact, and the privacy link. The staff terms follow. No migration.

## r166: Tasks and task templates
Topside now has project-management tasks: things someone has to do, by a date, usually for a job.
- **Tasks** (migration 0060): title, notes, optional job, who it is assigned to, due date. Finishing a task stamps who and when.
- **My tasks** (sidebar, Home): overdue, due today, coming up, later, no date, and finished in the last 7 days, with a one-tap tick box. Anyone with an employee record sees the tasks assigned to them and can tick them off, crew included (they see only their own, even if they edit the address to ask for more). People who may see tasks (owner, office, sales, project manager, dispatcher by default) get Mine / Everyone / Nobody yet / one person, a workload table, and an add form.
- **Job overview** has a Tasks card: this job's tasks and an add box.
- **Task templates** (Setup > Task templates): "when a job enters this stage, add these tasks", each with days-after, and who gets it (the job's sales rep, its project manager, or a named person). Moving a job into the stage twice never adds the same task twice, and undoing a stage move removes the tasks it added unless someone already finished them.
- **Dashboard:** "N tasks are overdue" in Needs attention (for people who may see all tasks). My day shows a banner for the person's own due-today and overdue tasks; My work has a Tasks tile.
- **Report builder:** new subject Tasks (assigned to, due, finished, overdue, job, stage, template), with ready-made reports "Overdue tasks" and "Open tasks by person".
- **Roles:** Owner and Office get everything (including delete and templates); Sales, Project manager and Dispatcher can view, add and change tasks; roles that already exist are updated by migration 0060. Crew work only through My tasks.
- **Demo:** `python manage.py demo_add_pipeline` also adds two task templates and sample tasks (safe to repeat).
Code: `core/tasks.py` (rules), `core/task_views.py`, `core/templates/core/tasks.html`, `_task_row.html`, `_task_styles.html`, `tests/test_tasks.py`.

## r167: Task reminders and recurring tasks
- **Recurring tasks** (migration 0061): a task can repeat every week, 2 weeks, month, 3 months or year. When it is finished the next one is added automatically, counted from the due date (a task finished late skips the dates already past, so you never get a pile of overdue copies). Finishing, reopening and finishing again adds only one. Set it with the Repeats box when adding a task, or on the task's edit page; tasks show "Every week" etc. Report builder has a Repeats column and filter.
- **Morning task reminders:** each active person with something overdue or due today gets one email listing it (nothing is sent when nothing is due). Turn it on in Setup > Branding > Task reminders ("Send task reminders" and the hour, default 7 AM). Per person, on the employee record: "Email me my task list" (default on; uses the Email on the employee or their login's email) and "Text me my task list" (default off; sends a short text to the Phone, only for someone who asked; STOP turns it off). Once per person per day, retried by the next hourly run up to 3 times. A "Send me my tasks now" button on My tasks sends to yourself at any time, which is the way to test it; it never uses up the day's reminder.
- **How it runs:** the existing hourly job `python manage.py send_reminders` now also sends task reminders (so one Render cron job does both). Un-comment the cron block in `render.yaml`; the cron service needs the mail settings (`CRM_SMTP_HOST`, `CRM_SMTP_USER`, `CRM_SMTP_PASSWORD`, `CRM_EMAIL_FROM`), `DJANGO_SECRET_KEY`, `DATABASE_URL`, and `CRM_PUBLIC_URL` (the site's address, for the link in the email). Texts also need the Twilio settings.
- Code: `core/task_reminders.py`, `core/tasks.py` (`next_due`, `add_next_occurrence`), `TaskReminder` model (log of what was sent), tests in `core/tests/test_tasks.py`.

## r168: job timeline, progress, stuck flags and "waiting on" status

- **Waiting on something.** On any job page, "Mark as waiting on something" records why it is paused (customer, insurance, permit or inspection, materials, weather, subcontractor, payment, other), a note, and the date you expect it to clear. "It cleared" closes it; old holds stay as history. Needs permission to change jobs. Code: `core/job_status.py`, model `JobHold` (migration 0062).
- **Where this job stands** (top of the job page): On track / Waiting / Needs attention / Stuck, days in the current stage, the reasons in plain words, stage progress (3 of 12) and task progress (done of total).
- **Timeline** (job page): stage moves, sold date, visits, material orders and deliveries, task due and done dates, and holds, oldest first; late items are red.
- **Stuck and waiting** (sidebar, Jobs & schedule): every open job that needs a look, in three groups: waiting on something, behind schedule (overdue tasks, late material deliveries, hold past its date), and stuck in a stage for 14+ days.
- **Pipeline board**: cards show "Waiting: ..." and a task progress bar; a job on hold is no longer counted as stale (it has a reason). The side panel shows the hold and task counts.
- **Dashboard "Needs attention"**: jobs waiting past the date you expected, or with no date for 10+ days.
- **Reports**: the Jobs report has Waiting on something / Waiting on / details / since / expected to clear fields; preset "Jobs waiting on something".
- Demo copy: `demo_reset` and `demo_add_pipeline` add a few holds.
- Not in this release: materials and orders tracking per job, task dependencies, job comments.

## r169: fix for the error when deleting a job

- Deleting a job (single delete or "delete selected") gave a 500 error on the live site. The activity log wrote a row for each estimate/invoice/line removed with the job, pointing at the job being deleted; PostgreSQL refused that when the delete committed. Those rows are now written without the link (the job's own "Deleted" entry stays). Code: `core/changelog.py`. Tests: `DeleteJobTests` in `core/tests/test_job_status.py`.

## r170: materials and order tracking

- **Deliveries** (sidebar, Jobs & schedule): every order not yet delivered, grouped as *Late*, *Crew will be there before the materials* (due after the next tear-off or install, or not here when the crew is 3 days out), *Placed, no delivery date*, *Not placed yet*, *Arriving in the next 7 days* and *Arriving later*; plus a list of jobs with a tear-off or install in the next 14 days and **nothing ordered**. Each row has **Mark delivered** and a quick form for the delivery date, window and the supplier's confirmation number (saving a date on a placed order marks it confirmed). Needs permission to change material orders; people who may only view see the page without the buttons.
- **Order tracking fields:** supplier confirmation number, when it was confirmed, **when it actually arrived and who marked it**, and the first date promised (a date that moves later shows as "moved N days later than first promised"). Marking placed, confirmed or delivered is timestamped (Material list page, Deliveries page or the order's admin form).
- **Job page:** the Materials card lists the job's orders with status, due date, confirmation number and any flags. The job's **Where this job stands** reasons and the **Stuck and waiting** page now include late deliveries, orders arriving after the crew, and work scheduled with nothing ordered. The timeline shows the real delivery day.
- **Dashboard "Needs attention":** late or too-late orders, and jobs with work coming and nothing ordered.
- **Reports:** new subject **Material orders** (PO, job, customer, supplier, status, dates, confirmation #, not delivered yet, late) with presets "Deliveries not made yet", "Late deliveries", "Orders by supplier".
- Demo copy: `demo_reset` and `demo_add_pipeline` add orders in each state.
- Code: `core/deliveries.py`, `core/delivery_views.py`; migration 0063 (existing orders keep their delivery date as the first promised date).
- Not in this release: emailing the supplier, partial deliveries, task dependencies, job comments.

## r171: project timelines (Gantt chart)

- **Project timeline** on any job (Jobs > a job > Project timeline card, or `/app/jobs/<id>/timeline/`): the job's phases drawn as a Gantt chart with a today line, a progress fill on each bar, a thin line for when the work *really* ran, diamonds for milestones, and the job's scheduled visits as ticks. Colors: grey upcoming, purple in progress, green done, red late or not started on time.
- **Project timelines** (sidebar, Jobs & schedule, `/app/gantt/`): every job that has a timeline, on one shared calendar, one expandable section per job (a summary bar, then its phases). Filter by job type (commercial by default) and show or hide finished jobs.
- **Starting one:** pick a **phase template** (Setup > Phase templates: name, working days, a lag or overlap, milestone) and a first day. Phases are laid out one after another on working days (Monday to Friday; you can keep weekends). Editing a template never changes timelines already started. Phases can also be added by hand.
- **Keeping it current:** each phase has dates, % done and notes. The first progress stamps the real start, 100% stamps the real finish. **Push** moves a phase and every later unfinished phase by N working days when the schedule slips.
- **Who:** anyone who can view jobs sees the chart; crew see the timeline of a job they are on (read-only); changing phases needs permission to change jobs plus the phase permissions (office and owner full, project managers add/change, no delete; sales and dispatchers view). Existing roles are updated by migration 0064.
- **Flags:** a phase past its last day and not finished, or past its first day with no progress, makes the job "Needs attention" on its page and on Stuck and waiting, and adds a dashboard alert. Reports has a **Project phases** subject and a "Project phases behind schedule" preset.
- Demo copy: a commercial re-roof template and three commercial timelines (running late, not started, finished).
- Code: `core/phases.py`, `core/phase_views.py`, templates `job_timeline.html`, `gantt.html`.
- Not in this release: dragging bars to reschedule, phase dependencies, a customer-facing share link, assigning crews to phases.

## r172 - Project timelines: customer link, dragging, dependencies, crew

- **Customer link** (`core/timeline_share.py`, `/t/<token>/`): a private, no-login, read-only page for one job's timeline. Made from the job's Project timeline page (Owner/Office with change-job permission). Shows only phases ticked "Show to customer", in plain words (Planned / In progress / Complete). Never shows late flags, notes, crew or money. New link replaces the old one; turning it off stops it at once. Needs migration 0065 (`Job.timeline_token`).
- **Drag to reschedule**: on the job's chart, drag a bar to move it or either end to change its length. Lands on working days (Mon-Fri); `POST /app/phases/<pk>/move/`. Finished phases cannot be dragged.
- **Dependencies**: "Starts after" on each phase (finish-to-start, several allowed, loops refused). Phases only ever move later: when a phase's dates change, anything that waits for it slides to the next working day if needed (`phases.reflow`). Templates link each phase to the one before it unless its lag is negative (an overlap). Lines are drawn between bars.
- **Crew per phase**: pick active employees on each phase; the chart shows who, and warns when someone is on an overlapping unfinished phase of another job.
- Tests: `core/tests/test_phases_r172.py`.

## r173 - Voice to text and inspections

- **Voice** (`core/voice.py`, `core/voice_views.py`, `core/static/core/voice.js`): a Dictate button that records on the phone, sends the clip to a speech-to-text service, and adds the words to the box. Turn on with `TRANSCRIBE_API_KEY` on Render (optional `TRANSCRIBE_URL`, `TRANSCRIBE_MODEL`; default OpenAI `gpt-transcribe`, any service with the same `audio/transcriptions` shape works). Without a key the buttons are hidden; in the demo copy a sample sentence comes back. Audio is never stored; a `VoiceLog` row (who, size, ok/failed) feeds an hourly limit (60 per person) and cost checks. A clip that cannot be sent for lack of signal is kept in the phone (IndexedDB) and written down when the signal returns, on the page that holds the same box.
- **Inspections** (`core/inspections.py`, `core/inspection_views.py`): start from a job's Inspections card. Phone form with ten usual roof areas (rename, remove, add more), a condition per area (Good, Fair, Poor, Damaged, N/A), notes with a mic, an overall summary and damage notes; everything autosaves. Mark complete opens a printable report. Sidebar: Jobs & schedule > Inspections. Needs migration 0066 (it also gives roles that already have inspection permissions the same on areas).
- Notes forms everywhere (customer page, boards) get a Dictate button too.
- Privacy page has a new "Voice notes" paragraph (needs the same attorney review as the rest).
- Tests: `core/tests/test_inspections_voice.py`.

## r174 - Send links from the app, inspection report link, phases on My Day

- **Send by email or text** (`core/send_link.py`, `POST /app/send-link/`): one shared form on the project timeline, checklist and inspection pages (email and text), and a text button under the existing estimate and invoice email forms. Email needs the mail settings; texting needs Twilio and respects the customer's Do-not-text box and the "Only text customers who agreed" rule. Every send is saved on the job's communications and the activity log. An estimate or invoice draft becomes Sent after the send.
- **Inspection report link** (`/n/<token>/`): a read-only copy of a finished inspection report (no photos, no login). Made, replaced or turned off from the inspection page; the unfinished report is never public. Migration 0067 (`Inspection.share_token`).
- **My Day** now lists the project phases the person is assigned to (running now or starting within two weeks). Crew assigned to a phase can open that job's timeline (read-only) even without a visit on it.
- Tests: `core/tests/test_send_link.py`.

## r175 - Weather watch
- New page **Weather watch** (Schedule menu, `/app/weather/`), for anyone who can change the schedule. It lists days in the next week with rain (40%+) or wind (25+ mph) in the forecast and the weather-sensitive visits on them. Nothing changes until a button is pressed.
- Per visit: **Move visit** (pick a day, suggested next dry weekday pre-filled; the rainy day is rained out and a new planned visit is created, so history and undo-by-record stay), optional **Text customer** (the "moved" message), **Rain out only**, and **Send heads-up text**. Multi-day visits move only the rainy day.
- Texts follow the usual rules: Do not text, text consent, number check, texting configured. If the text can't go, the move still happens and a warning says why. Every text is logged under the job's Communication.
- The dashboard Weather watch card now links to this page. Forecast source is unchanged (Open-Meteo, set WEATHER_LAT/WEATHER_LON on Render to pin the location).
- Code: `core/weather_plan.py`, views `weather_page`/`weather_action`. No migration.
- r175.1: the Inspections page now has a **New inspection** box: search a job by number, customer or address, then press Start inspection. No migration.

## r176 - Change orders
- A **change order** is priced extra work after the contract is signed. Start one from the job page (Change orders card) or open **Change orders** in the sidebar to see what is waiting.
- Editor (`/app/change-orders/<id>/`): title, what changed (the customer reads it), price lines, tax (starts from the accepted estimate's rate), working days added and which timeline phase gets longer. **Save and make customer link live** puts it at `/o/<token>/`; email or text it with the usual send forms (same consent rules).
- The customer opens the link, types their name, ticks the box and approves (or declines with a reason). The office can also record a paper, phone or email approval, and "Back to draft", "Void" and "Replace the link" are there. Approved ones are never edited or voided.
- Approving, once: raises the job's contract total; adds a "Change order N" line to the progress-billing schedule of values (if billing is set up, or later when it is); lengthens the chosen timeline phase and pushes the phases after it; writes a job note. Original schedule-of-values suggestions no longer scale change orders into the original items.
- Credits (negative change orders) are not supported yet: lines must be priced above $0.
- Migration 0068 (ChangeOrder, ChangeOrderLine) also grants existing roles the same rights on change orders that they have on estimates. Code: `core/change_orders.py`, `core/change_order_views.py`.

## r177 - Supplier PO emails and partial deliveries
- New page per purchase order: `/app/orders/<id>/` (the PO number links to it from the Deliveries board, the job page and the material list; the material list also has an Open button).
- **Email to the supplier:** sends a branded copy of the printed PO (lines, delivery date and window, ship-to, delivery note, colors; no prices) from the company mail account, reply-to the company email. A draft order can be marked placed in the same step. The order remembers when and to whom, and the job gets a note. The supplier record has a new **Email** box (Setup > Suppliers) that pre-fills the address.
- **Partial deliveries:** type how many of each line arrived, the date, an optional note and when the rest is due. The order becomes **Partly delivered** while anything is still to come and **Delivered** when everything is in. "Everything arrived" and "Undo the last delivery" are there. Partly delivered orders stay on the Deliveries board and in job health (late if the rest date passes, flagged if there is no date for the rest). "Mark delivered" on its own still means everything arrived.
- Migration 0069 (Supplier.email, order status "partial", emailed fields, OrderReceipt, OrderReceiptLine) also grants existing roles the same rights on receipts that they have on material orders. Code: `core/order_flow.py`, views in `core/order_views.py`.

## r178 - @mentions in notes and task dependencies
- **@mentions:** in any job note (job pages, schedule board, customer page) type **@** and a few letters; a box suggests names and fills in `@FirstLast`. `@Sam` also works when only one active person is called Sam. The person gets an email (if mail is set up and they have an address) and the note shows up on their **Mentions** page (sidebar) and on **My Day** until they press Got it. Mentioning yourself does nothing; editing a note doesn't mention anyone twice; a name that matches nobody (or two people) stays plain text. Mentions are highlighted on the job page.
- **Task dependencies:** on a task, **Waits for...** (Tasks page and the job's Tasks card, for people who can change tasks) picks other open tasks on the same job that must be finished first (no loops). A waiting task shows "Waiting for: ...", its box is locked, it can't be finished until those are done, and it is left out of the morning task emails/texts. Finishing a task says which tasks are now ready. Task templates have a new **Only after** box on each item so a stage template can make "Schedule crew" wait for "Order materials".
- Migration 0070 (Mention, Task.blocked_by, TaskTemplateItem.after). Code: `core/mentions.py`, `core/mention_views.py`, `core/static/core/mention.js`, `core/tasks.py`.

## r179 - one customer link per job (the portal)

Turn on **Customer portal** on a job's overview page and the customer gets one link (`/p/<token>/`) that gathers everything already shared with them on that job: sent estimates (with their answer), change orders that were sent, sent invoices (with what is still owed), the project timeline, checklists that have a link, and finished inspection reports. Each row opens the item's own page, so approving a change order or accepting an estimate works as before.

- The portal never shares anything new: drafts, voids, unfinished inspections and private notes never appear. Turning an item's own link off removes it from the portal too.
- Same link rules as the others: long random token, no token means no link, "Make a new link" kills the old address at once, "Turn off" removes it.
- The card also has the usual Email it / Text it forms (text respects Do-not-text and consent). The send is saved on the job's communications.
- Migration `0071_portal_token`. Code: `core/portal.py`, `core/portal_views.py`, `portal_public.html`.
- Not included: job photos (there is no customer-visible flag on photos yet).

## r180 - the /texts/ page is now an optional-consent contact form (Twilio fix)

Twilio rejected the registration because the page forced consent: the phone number and the agree box were both required. `/texts/` is now a **contact form**: only the name is required, plus an email or a phone number so we can reach the person. The text-message box is separate, unticked, and marked Optional; a person can send the form without it and still be helped. Ticking it needs a mobile number, and only then is a TextSignup consent record made and the confirmation text sent.
- Without the box, the person is saved as a customer (source "Website contact form", no consent recorded) and the office is emailed if mail is set up.
- Privacy policy and Terms wording updated to match (dated October 22, 2026). No migration.

## r181 - tidier left menu

The menu now has 11 smaller groups instead of 8 long ones, and the less-used ones start folded (they still open by themselves when you are on one of their pages, and your choice is remembered per browser). Every link is still there.
- Home (Mentions moved here), Jobs, Schedule & deliveries (Deliveries moved here), Customers, Sales & money, Crews & labor: open.
- Reports (Sales report, Job profit, Quoted vs actual margin, Report builder), Time & payroll (time entries, payroll hours, corrections, match visits, sort employees), Materials, Setup, Imports & cleanup: folded.
- Settings only (config/settings.py); no migration. People only see the groups and links their role allows, as before.

## r182 - backups are copied to the R2 bucket

When the private R2 bucket is on (the same four `R2_*` settings as the photos), every backup is also copied there, into a `_backups/` folder, as soon as it is made (the daily automatic one and **Back up now**). So losing the server no longer means losing the backups.
- Old copies in the bucket are thinned with the same rule as the disk (2 weeks of everything, weekly for 2 months, monthly for a year; the newest is never removed).
- A problem copying never breaks a backup: the local backup still counts and the page shows a warning.
- **Setup > Backups > Off-site copies** shows how many copies are in the bucket and the newest one, warns when the newest is more than 36 hours old, and has **Copy backups to the bucket now** (catches up on every backup already on the disk; safe to press again).
- No migration, no new settings. Code: `core/offsite.py`, hooks in `core/backup.py`; tests `test_offsite.py`.

## r183 - no more sideways scrolling on a phone

Inspections, Change orders, Sort employees and subs, and Merge job segments had wide tables that made the whole page slide sideways on a phone. Each table now sits in its own scroll box, so the page stays put and only the table scrolls. I checked every page in the menu at phone width and none scroll sideways now. Templates only; no migration.

## r184 - business names, search cards, back to prospect, no-materials jobs (migration 0072)

- **Business names.** Customers have a new **Contact person** field. For an apartment complex or other business, put the business in **Name** (it shows everywhere) and the person you deal with in **Contact person**; texts and emails greet that person by first name ("Hi Dee"). **Customers > Review business names** lists customers with a one-word name, a commercial job or buildings on the property, so you can fix them in a row each (**Save**, or **This is fine** to take it off the list). Future Housecall Pro imports name a business by its Company (and keep the person as the contact), including a company entered with a first name only. Existing customers are not changed until you fix them.
- **Find-a-job cards.** The Change orders and Project timelines pages now have the same "find a job" box as Inspections: search by job number, customer or address, then start a change order or open/start the timeline.
- **Back to prospect.** A customer whose jobs are all Lost, with no payments, gets a **Move back to prospects** button. It makes (or reopens) a prospect with a follow-up date 14 days out and a note about the lost job, and hides the customer from the main Customers list (a search still finds them). The customer record and the lost job stay for history. A banner on the customer page links to the prospect and has **They said yes: make a customer again**; making a new job for them, or converting the prospect, does the same automatically and reuses the same customer record.
- **No-materials jobs.** New job type **PMP** (gutter cleanings) and a **Needs materials** checkbox on every job. A PMP job, or one with the box unticked, never shows the "work scheduled with no materials ordered" warnings (Deliveries, the dashboard and the job's health), hides the Materials card unless it already has a list or orders, and shows a **No materials** badge. Housecall Pro imports now set the PMP type for jobs whose description says "PMP" or "gutter clean" (before, PMP went to Repair).

## r185 - Find PMP jobs (one-time clean-up)

**Imports & cleanup > Find PMP jobs** lists the Repair and Retail jobs whose name or notes say "PMP" or "gutter cleaning" (before r184 these came in from Housecall Pro as Repair). Everything is ticked to start; untick any that are not really gutter cleanings, then press **Switch to PMP**. Only the job type changes. Insurance, Commercial and jobs that are already PMP are never listed. It's safe to run more than once. No migration.

## r186: Import HCP estimates & invoices (Imports & cleanup)
History-only import of the Housecall Pro estimate and invoice reports (`core/hcp_docs.py`, page `app/import/hcp-documents/`).
- Estimates: one estimate per HCP estimate, ONE line holding the total (reports have no line items). Won = Accepted, lost = Declined, open/expired = No answer. `sent_at` stays empty, so nothing reaches Estimate follow-ups or the customer portal. Estimates never priced ($0/blank) are left out. Matched by customer name, then the customer's FIRST job created on/after the estimate date (up to 365 days later; else the nearest job up to 90 days before). A same-day tie goes to the job priced at the estimate's total; otherwise listed, never guessed. The preview shows a count of reasons (r187).
- Invoices: the report has no totals. Only OPEN invoices (balance owed) and VOIDED ones are created; paid/canceled are only counted. Matched by HCP job number (base number before `-2`), or by customer when the customer has a single job (needs a tick).
- Every row is stamped `HCP-<number>` in `source_ref`; re-running skips stamped numbers. The later QuickBooks invoice import should link to these (customer + job + balance) rather than duplicate.

(r188) Same-day ties with no price match now go to the job made first; estimates with no job in range stay in the not-imported list.

(r189) HCP invoices on a job segment (29000871-5) now find the merged job: exact number, else any job sharing the base number, else the one whose customer name matches.

## r190: 'Create new' button
Top of sidebar (templates/unfold/helpers/app_list.html + core/templatetags/newmenu.py): Customer, Prospect, Job, Estimate (find-a-job page app/estimate/add/), Invoice, Change order; each shown only if the user has the add permission.


(r191) The sidebar remembers its scroll position between pages (sessionStorage, script at the end of templates/unfold/helpers/app_list.html).

(r192) Customers page: fixed chip columns so rows line up; customers with open jobs get an accent bar and the open count in a highlighted chip; an upcoming visit tints the row and shows a filled date chip. Scoped to .cd-dir so the visits list is unchanged.

(r193) Schedule by the hour (People and Crews): clicking a visit opens the same right-hand side panel as the week view (details, quick status buttons, tick work items, log a note, Edit visit, Open job). Rain-outs stay on the week view (a link in the panel). Ctrl/Cmd-click still opens the edit form.

## r194 (from coworkers' scheduling suggestions)
- By the hour and the week board now scroll inside their own box (wider than 700px), so the names stay on top and the hours/lane labels stay at the left.
- Customer page > Schedule card: '+ Schedule a visit' button (their one job, or a find-a-job page, app/schedule/add/, when they have several).
- Stuck and waiting: new first section 'Scheduled, deposit not paid' (open job, a visit still ahead, a SENT deposit-type invoice with a balance). core/job_status.deposit_report.

## r195 - Week by the hour, and "when is there room?"

- **Week by the hour** (`/app/schedule/week-hours/`, `core/week_hours.py`): one person or crew at a time (picker), or tick up to three to compare - each day splits into narrow colored columns. Time column and day headers stay put while scrolling. Clicking a visit opens the same side panel as the day view (`core/templates/core/_visit_panel.html`, now shared). Clicking an empty slot starts a new visit at that time.
- **Availability strip** (`core/availability.py`, `_availability.html`) on the customer page and the job page: next 10 days as green/amber/red tiles for the job's usual crew or person (from its latest visit), a red warning triangle on double-booked days, and the whole-company visit count when there is no usual crew. Each tile opens the new-visit form for that day with the crew/person filled in (customers with several jobs go through the find-the-job page, which keeps the day). Hidden from people who may not see the schedule.
- Tests: `core/tests/test_r195.py`.

## r196 - Three coworker suggestions

- Customer page: **+ New estimate** next to + New job (their one job, next version number; several jobs go through the find-the-job page). Hidden with no job yet or without estimate permission.
- Sidebar: **Deliveries** moved under **Materials** (next to Material orders).
- Field page: **Add a note** on each of today's visits and on search results. Crew roles have no note permission in the office screens, so `myday.add_note` / `my_day_note` (`app/myday/note/`) is a narrow door: any open job, written as the signed-in crew member, lands on today's visit like other notes.

## r197 - Sub documents, project-manager report, price book import

- **Sub documents:** each subcontractor gets a Documents section (W-9, certificate of insurance, license, agreement, other; PDF, photo or Word, up to 15 MB; optional expiry). A W-9 upload ticks "W-9 on file"; an insurance certificate with an expiry moves the sub's insurance date forward (never back). Files live under `sub_docs/` and `views.media_file` only opens them for people who may view subcontractors (W-9s hold tax IDs).
- **Sales report:** new "Project manager" grouping and filter (alongside sales rep). "Estimator" is read as the job's sales rep.
- **Price book import** (`/app/import/price-book/`, Materials > Import price book, `core/pricebook_import.py`): upload a CSV, see new / updated / unchanged / skipped rows, then confirm. Only `name` is required; category, unit, cost, price, active are optional and header names are forgiving (item, product, UOM, sell price...). A name already in the price book is updated (only the columns in the file). A sample file can be downloaded on the page.
- Tests: `core/tests/test_r197.py`.

## r198 - On-my-way texts, and "+ New estimate" for brand-new customers

- **On my way** (`core/on_my_way.py`, field page): each of today's visits gets a button; the crew member picks 10 / 20 / 30 / 45 minutes or "Just heading there" and the job's customer gets "Hi Sarah, this is Dale from P.I. Roofing. We're on our way to 123 Main St and should be there in about 20 minutes. Reply STOP to opt out." Only the crew's own visits, today, not deliveries; same consent / Do-not-text / number rules as reminders; one text per visit per day (`OnMyWaySent`, migration 0084); each text is saved in the customer's and job's communications. When it cannot be sent the button is replaced by the reason (call instead).
- **+ New estimate on a customer with no jobs:** opens the new-job form with the customer filled in; saving the job carries on to its estimate form (`JobAdmin.response_add`, `?then=estimate`).
- Tests: `core/tests/test_r197.py` (OnMyWayTests, NewCustomerEstimateTests). Sidebar count unchanged.

## r199 - Notes (and dictation) on My day

- **Add a note** on every visit on My day, estimate appointments included, and on the field page (`core/templates/core/_crew_note.html`, shared). The note goes on the job, written as the crew member, and is stamped on the visit they tapped (so an estimate appointment and an install on the same day keep their own notes). Notes you wrote on a visit show on that visit's card.
- **Dictate:** when voice to text is turned on (`TRANSCRIBE_API_KEY` on Render) a Dictate button records and writes the words into the note; otherwise a tip points to the phone keyboard's microphone key. A half-written note survives My day's refresh.
- `myday.add_note(..., visit_id)`; tests in `core/tests/test_r197.py` (CrewNoteOnMyDayTests).

## r311 - Slimmer menu, and a separate switch for the QuickBooks Desktop link
- **CRM_MENU=slim** (Render > Environment) turns on the slimmer menu: about 15 doors in the sidebar instead of 128 links, with related pages behind a row of
  tabs at the top of each page (core/tabs.py, core/menu.py). Nothing is removed and no page address changes; unset it to go back to the full menu.
- **CRM_QUICKBOOKS=on** turns on only the QuickBooks Desktop pages (Setup > QuickBooks link, and the Web Connector address /qbd/service/), with the
  ledger suite (bills, bank, books, reports, statements) still off. **CRM_ACCOUNTING=on** still turns on everything, including the QuickBooks pages.
  With both unset, both are off and every one of those addresses answers "not found". See core/accounting_switch.py.
- **More than one role per person** (r312): on an employee's page, **Also has these roles** adds roles on top of the main one (for example Office and
  Bookkeeper). The login is put in every one of those role groups, so the person can see and do everything either role allows. The main Role still
  names them and decides their schedule lane. Only an owner can hand out Owner or Executive, as a main role or as an extra one, and an extra
  Owner role is treated as an owner for owner-only alerts. An owner who is also an Executive is not held back like an executive.

## r313 - Page usage counter
- **Setup > Page usage** (owners and admins) shows which pages the team opens: views, people, last opened and which roles use each page, for the last 30 days, 90 days or a year, plus a list of menu pages nobody opened. Download CSV is there too.
- It counts a signed-in person opening one of the app's own pages (a normal page load that worked), once per visit, per person per day. Only the page's name and a count are kept: no page contents, no form data. Counting never stops a page from opening, and rows older than a year are removed. `CRM_USAGE=0` turns it off.
- The page says when counting began inside the chosen period, because "not opened" means little in the first weeks.
- Code: `core/usage.py` (counting and the report), `core/usage_views.py`, model `PageUse` (migration 0146), tests in `core/tests/test_usage.py`.

## r314 - Tidying
- README split: this changelog holds the round-by-round history; README.md is now the short guide (run it, settings table, how the code is laid out, one section per feature). Nothing was removed.
- New `docs/MODULE_MAP.md` (every module in `core/` with its one-line purpose) generated by `python tools/module_map.py`.
- The five demo-data modules moved from `core/demo_*.py` into `core/demo/` (`hcp`, `payroll`, `pipeline`, `qbo`, `seed`); the `demo_*` commands work as before.
- Added `ruff.toml`; `ruff check` is clean (undefined names, unused imports and variables). Removed dead variables, fixed four modules whose description was missing or not recognised as one.

## r315 - Material orders to QuickBooks Desktop as purchase orders (stage 1)
- **QuickBooks > Purchase orders**: owners send placed Material orders to QuickBooks Desktop as purchase orders, on the matched vendor and customer:job, with the Topside PO number and each line on its QuickBooks item. **Unpriced orders are fine** (the normal case): a line without a cost goes with its quantity only. Same safety rules as invoices: writes must be on and read-only off, a request is sent at most once, a send whose answer never came back is "Check QuickBooks" until a person resets it, and nothing is sent for orders before the "since" date or orders that came from QuickBooks.
- **QuickBooks > Material items**: match each price book material to the QuickBooks item it is bought as (suggested by name, hand-match, or "match all with exactly the same name"). Lines typed in by hand use an optional catch-all item chosen on the QuickBooks settings page, and the page lists typed-in lines with an "Add to the price book" link.
- **Suppliers can now be matched to QuickBooks vendors by hand** on the Match tab, so names never have to agree.
- Topside never changes or closes a purchase order in QuickBooks (your accountant's bill does). The order's own page shows its QuickBooks status, and warns if the order was changed after sending (costs arriving later do not count as a change).
- **Import from QuickBooks** no longer brings back a purchase order Topside already holds under the same PO number.
- New: model `QbdOrderPush`, `PriceBookItem.qbd_item`, `QbdLink.po_item` (migration 0147); code in `core/qbd_orders.py`; design in `docs/DESIGN_QBD_PURCHASE_ORDERS.md`; live test steps in `docs/TEST_QBD_PURCHASE_ORDERS.md`; tests in `core/tests/test_qbd_orders.py`.

## r316 - Preparing the next purchase order stages
- **QuickBooks' answer to a change is now kept** (up to 20,000 characters) next to the request, and each sent purchase order on the Purchase orders page has **Show request and answer** (owners), including what QuickBooks made of every line (item, quantity, rate, amount, its own line id). It makes a live test easy to read and share.
- **Each line's QuickBooks id is saved** when a purchase order is created (`QbdOrderPush.line_ids`); a later update needs them and they only come in that first answer.
- **Automatic sending when an order is placed**, **off by default** (a switch on the Purchase orders page, owners only). When on: an order that becomes Placed, wherever that happens, is queued after the whole save is done (so lines saved a moment later are included), only while changes to QuickBooks are allowed, only for orders placed today. It never blocks placing an order; one that is not ready simply waits with its reason.
- **Subcontractors can be matched to QuickBooks vendors by hand** on the Match tab, and the settings page has an optional **Item for subcontractor labor** choice.
- Designs for the next stages: `docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md` (update a sent PO) and `docs/DESIGN_QBD_SUBCONTRACTOR_POS.md` (sub work orders).
- Migration 0148 (`line_ids`, `auto_send_orders`, `po_sub_item`).

## r317 - Faster tests
- **Reusable test database**: while running tests, the database is a file in the temp folder (not memory), so `manage.py test --keepdb` skips replaying all 148 migrations. A tiny test used to take 72 seconds (almost all setup); the second run takes 8. Per-test speed is unchanged.
- **Parallel runs work**: `manage.py test --parallel 4` runs the whole suite in about 6 minutes (was about 12) on a 4-core computer. It needs `tblib` (new `requirements-dev.txt`, which also pins `ruff`), otherwise a failing test crashes the runner instead of being reported. One test (`test_r233`'s query-count check) warms the page before measuring, since the first request in a fresh worker does one-off cache queries.
- **`tools/test_changed.py`** runs only the tests your changes can affect: it reads which core modules each test imports, follows templates and URL names back to their views, and runs everything when you change something nearly everything uses (models, settings, URLs, migrations). `--list`, `--since`, `--all`, `--fresh`.

## r318 - Units in the U/M column, and a price book clean-up
- **Units in QuickBooks' U/M column** (switch on the Purchase orders page, owners, off by default): each line's unit goes in the U/M column as typed (`bundle`, `sq`, `ea`...) instead of at the end of the description. If QuickBooks does not accept a unit for an item, that order shows Not made with QuickBooks' own message (now kept), and turning the switch off lets it be sent again. Migration 0149.
- **Materials > Price book clean-up** (undo an import, or keep only what you order):
  - *Not under a QuickBooks header*: price book items with no same-named, very similar or hand-matched item under a header you name (default **P.O. Items**), using the item list QuickBooks has sent. Nothing is picked on a guess.
  - *One import*: the spreadsheet import does not remember what it added, so this finds items created within a few minutes of each other.
  - *Hidden items*: bring them back, or delete the ones nothing uses.
  - **Hide** (the usual choice) switches items off and can be undone; they stay on every list, order and estimate that already uses them. **Delete** is permanent and only for items nothing uses (material lists, orders, estimates, templates); it needs the delete permission and the exact count typed. A preview comes first, an action only runs if the list still matches the preview, and every action is written to Setup > Activity.
  - Code: `core/pricebook_cleanup.py`, `core/pricebook_cleanup_views.py`; tests in `core/tests/test_pricebook_cleanup.py`.

- **Test runner fix** (`core/testrunner.py`): with `--keepdb --parallel` the per-worker copies of the saved test database went stale whenever a migration was added (every test touching the new column failed with "no such column"). The runner now deletes the worker copies before each run so they are re-made from the always-migrated main one.

## r319 - Price book from QuickBooks
- **Materials > Add from QuickBooks**: makes price book items straight from the QuickBooks item list the link has already pulled, so nothing has to be typed or exported. Pick an item type (for example **Non-inventory part**, which is what purchase order items usually are) and optionally a header they sit under (for example P.O. Items). Each one becomes a price book item already matched to its QuickBooks item, with a category guessed from its name; an item the price book already has by that name is only matched, never changed or duplicated (and, if you tick the box, one matched to a *different* QuickBooks item, for example an inventory part with the same name, is moved over to this one); two QuickBooks items that would get the same name keep their full names. A preview comes first, nothing is made until you press the button, and the Price book clean-up undoes it.
- **Price book clean-up** can now filter by QuickBooks item type as well as header (keep only what matches a non-inventory part, say).
- Code: `core/pricebook_from_qb.py`, `core/pricebook_from_qb_views.py`; tests in `core/tests/test_pricebook_from_qb.py`.


## r320 - QuickBooks item type shown next to item names
- On **Material items**, every matched or suggested QuickBooks item now shows its type (Non-inventory part, Inventory part, Service, Other charge...) next to its name, as does the catch-all item note, so a wrong-type pick is easy to spot.
- The hand-match "more than one fits" message names each candidate's type, the change history notes the type of a new match, and **Show request and answer** on the Purchase orders page shows each line's item name and type instead of a raw QuickBooks id.
- Labels live in `core/qbd_settings.py` (`type_label`).


## r321 - Units only where QuickBooks accepts them
- QuickBooks refused an order (error 3210) because the item had no unit set. Topside now reads QuickBooks' **unit sets** and each item's set (part of the read-only check), and sends a line's unit in the U/M column **only when it is in that item's set**. Otherwise the unit stays at the end of the description, so an order can no longer fail over a unit.
- A unit matches by name or abbreviation, ignoring case, dots and a plural s (`bnd`, `Bundles`, `EA`). Where our spelling differs, **Material items > Units** lets an owner say which QuickBooks unit it means (`pkg` means `Bundle`).
- **Material items** now shows each matched item's unit set (or "no unit set").
- Code: `core/qbd_units.py`, `QbdRecord.unit_set/units`, `QbdUnitMap` (migration 0150); tests in `core/tests/test_qbd_orders.py` (UnitColumn).


## r322 - Give an item a unit set from Material items
- Items with **no unit set** can't take a unit in QuickBooks' U/M column. **Material items** now has a **Set in QuickBooks** dropdown on each such item, plus one button to give **all** matched items without a set the same set (it shows how many first).
- This changes the item in QuickBooks (one request each, through the usual gate: owner only, and only while Allow changes to QuickBooks is on). It only ever goes from no set to a set, never from one set to another. Inventory, non-inventory and service items; other charges have no unit set.
- A recent-changes table shows how each went, with QuickBooks' message if it refused (for example an out-of-date edit sequence: run the read-only check and try again).
- Code: `core/qbd_units.py` (`queue_item_set`, `queue_all`), job kind `item_unitset`; tests in `core/tests/test_qbd_orders.py` (ItemUnitSets).


## r324 - Import files from Housecall Pro
- New page **Import files from Housecall Pro** (owner only; linked from the Housecall Pro import page) copies job photos and documents across with the Housecall Pro API key: every open job plus finished jobs from the last 1 to 5 years, only for jobs already in Topside.
- A **count only** pass first (nothing saved), then the real run. Stop and Continue at any time; nothing is copied twice (`JobFile.hcp_attachment_id`). Pictures are shrunk with thumbnails; videos and files over 30 MB are skipped and counted. Saving is refused unless Cloudflare R2 is on.
- Needs `HCP_API_KEY` in the host's environment (never stored or shown). `manage.py hcp_probe` is a read-only check of what the API returns.
- Setup steps (including the R2 checklist) in `docs/HCP_FILES.md`. Code: `core/hcp_files.py`; migration 0151.


## r325 - Housecall Pro files: match by job number
- The first count found no files because Topside keeps the export's Job # (for example `18-1`) as a job's Housecall Pro ID, not the API's internal job ID, so looking jobs up one by one found nothing.
- The import now reads Housecall Pro's job list page by page (attachments included) and matches each job to Topside by its job number: the exact ID first, then the number before any `~` when only one Topside job has it. Numbers shared by several Topside jobs are counted, not guessed. A run continues from the page it reached. A file link that has expired is asked for again once.
- The page shows jobs read and matched; if none match it shows how the two numbering styles look (digits as 9, letters as A) instead of silent zeros.
- Code: `core/hcp_files.py`; migration 0152; tests in `core/tests/test_hcp_files.py`.


## r326 - Trial batch for the Housecall Pro file import
- The file import page has a **Trial batch** box: the run stops after the first N jobs that have files (0 = all). Use it for a first real copy (say 25 jobs) to check the photos and measure MB per job before the full run; the full run later skips what the trial already saved.
- Code: `core/hcp_files.py` (`max_jobs`); migration 0153; tests in `core/tests/test_hcp_files.py` (Trial).


## r327 - Housecall Pro file import: much less memory
- The first trial ran out of memory on the 512 MB host. Shrinking a photo opened the whole picture and then made extra full-size copies. Now a big JPEG is decoded at reduced size (a 48-megapixel photo no longer needs ~150 MB), the thumbnail is made from the already-shrunk picture, and no extra copy is made. This also helps every photo taken or uploaded in the app.
- The import hands memory back every 25 files, and a very large non-JPEG picture (over 50 million pixels, which cannot be decoded cheaply) is kept as it came instead of being shrunk.
- Code: `core/photos.py`, `core/hcp_files.py`; tests in `core/tests/test_photos_cloud.py` and `core/tests/test_hcp_files.py`.


## r328 - Housecall Pro file import: several files at once, and a heartbeat after every job
- The trial copied about 4 to 5 seconds per file one after another, which would take days for ~109,000 files. Now up to 3 files per job are fetched, shrunk and stored at the same time (`HCP_FILES_WORKERS` in the host's environment changes the number; raise it after upgrading the host). Only the main thread writes to the database.
- Progress and the "still alive" signal are now recorded after every job, not every page of 100 Housecall Pro jobs (a page can mean thousands of files, long enough for the page to think the run had died and let a second one start). The run line shows files copied and MB so far while it works.
- Stop now works between jobs; Continue re-reads that page and skips what is already here. The same file listed twice is copied once. Memory is handed back after every job.
- Code: `core/hcp_files.py`; tests in `core/tests/test_hcp_files.py` (Parallel).


## r329 - Fix business names on existing customers; Save returns to the customer page
- **Fix business names** (Setup > Import from Housecall Pro): customers imported before the importer learned to file a business under its company name can show a contact's name instead. Upload the customer export from Housecall Pro; it applies the importer's own rule to the customers already here (matched by Housecall Pro customer ID), shows the list, and changes nothing until the button is pressed. A customer renamed by hand since the import is left alone, a business name another customer already has is skipped, and the person's old name moves to Contact person. Every change goes in the change history.
- Saving a customer from the edit form now returns to that customer's page, not the customer list. "Save and continue editing" still stays on the form.
- Code: `core/business_names.py`, `core/business_names_views.py`, `ContactAdmin.response_post_save_change`; tests in `core/tests/test_business_names.py`.


## r330 - The help button
- A "?" button in the bottom-right corner of every page opens a small chat that helps people FIND pages ("where do I send a purchase order?"). It only knows the pages that person may open (the sidebar and tab pages, checked with the menu's own permission rules), answers in a few plain sentences and links to at most three of them; links outside that list are dropped. It sees no customers, jobs or money and changes nothing.
- Nothing is stored: no questions, answers or history on the server; the chat lives in the page and disappears when it is left. The question and up to four earlier lines go to Anthropic's API, at a small cost per question. Each person is limited to 40 questions an hour and 200 a day.
- Off until ANTHROPIC_API_KEY is set on the host (CRM_ASSISTANT=0 switches it off; ASSISTANT_MODEL picks another model). Not shown on the login page.
- Code: `core/assistant.py`, `core/assistant_views.py`, `core/static/core/assistant.js`; tests in `core/tests/test_assistant.py`.


## r331 - The help button tells the owner why it could not answer
- When the AI service refuses (no credit on the account, a wrong key, a model the account cannot use), the owner now sees the reason under the friendly message, and it is written to the log. Everyone else still sees only the friendly sentence. The key is never shown.
- Code: `core/assistant.py` (`_why`), `core/assistant_views.py`; tests in `core/tests/test_assistant.py` (Reasons).


## r332 - No pay rates in Topside; labor is shown as hours
- Pay is kept in QuickBooks, so Topside no longer keeps or uses pay rates. The pay-rate rows on the employee form, the Current $/hr column on the employee list, and the rate on time entries are gone from every screen, and a new time entry saves no rate.
- In-house labor is now hours, not dollars: the job's cost box says "3.0 hours (pay is in QuickBooks)", the profit report has a Labor hrs column, and the money summary and its CSV show labor hours. Wages are no longer in Topside's own margin or in the Ninety Job Costs Paid figure; a job with QuickBooks job costs loaded still includes payroll through QuickBooks' figure. The QuickBooks Online cost pull no longer adds wages either.
- Old pay-rate rows and the saved rate on old time entries are kept in the database, unused and unseen, so nothing is lost (migration 0154 only changes a help text).
- Code: `core/models.py`, `core/admin.py`, `core/profit.py`, `core/lite_books.py`, `core/qbo_costs.py`; tests in `core/tests/test_no_pay_rates.py` (and six older tests updated).


## r333 - Roof measurement reports from Roofr and RoofOrders
- New **Paperwork > Report inbox**: report PDFs that arrive at the company mailbox (Microsoft 365 or IMAP, the same connection leads use) or are added by hand are read for their numbers (squares, pitch, ridge, hip, valley, eave, rake, area by pitch), matched to a job by the address on the report, and attached: the PDF as a file on the job and the job's measurement report filled in. Exactly one open job at that address: attached by itself. Otherwise the report waits for a person to pick the job. "Wrong job? Take it back" undoes an attachment.
- Roofr and RoofOrders layouts are read (made from real samples); any other PDF can still be attached as a file. Only recognised PDFs are kept from email. The same PDF is never taken twice.
- New library `pypdf` (requirements.txt). Docs in `docs/MEASUREMENT_REPORTS.md`. Migration 0155; code in `core/measurement_pdf.py`, `core/measurement_inbox.py`; tests in `core/tests/test_measurement_inbox.py`.


## r334 - Pictures for people

- **Each employee can have a picture.** Add it on the employee page (Records > Employees > the person > Picture). Any JPG, PNG or WebP is fine; Topside cuts it to a small centred square, so a big phone photo takes almost no space.
- **Where it shows:** in the round badge in the top corner when that person is signed in (their initial is shown until a picture is added), and as a small round picture at the left of the Employees list.
- Pictures open only for people who are signed in, like every other uploaded file. Removing the picture is the "Clear" tick on the employee page.
- Migration 0156. Code: `core/people_photos.py`; tests in `core/tests/test_people_photos.py`.


## r335 - Help button: clear of the Save bar, and on every page

- **The ? button no longer covers Save.** On pages with a Save bar along the bottom it sits just above that bar, and drops back to the corner on pages without one. The chat box moves with it.
- **It was missing on the Call queue page.** That page passed its own list called "scripts", which replaced the page scripts the menu theme loads, so the button (and the fuller time pickers) did not load there. The list is now called `call_scripts`.
- The crew day sheet (a printable page) deliberately has no button.
- Code: `core/static/core/assistant.js`, `core/lead_views.py`, `core/templates/core/call_queue.html`; tests in `core/tests/test_assistant.py`. No migration.


## r336 - Subcontractor purchase orders to QuickBooks

- **Subcontractor work orders can now go to QuickBooks Desktop as purchase orders**, from a new "Subcontractor work orders" section on **QuickBooks > Purchase orders**, under the material orders. Owners tick the ones to send; nothing is ticked for you and nothing is sent automatically.
- **What goes in:** a purchase order to the subcontractor's QuickBooks vendor, on the job's customer:job, with one labor line on the "subcontractor labor" item from the QuickBooks settings page. The line is squares times the rate per square, or quantity 1 at the PO total you typed when that total is different. The description carries the scope, the breakdown and the install dates. The PO number is the Topside one, and the date is the day it is sent. The crew's special instructions stay in Topside.
- **Which work orders:** Accepted or later (an offer nobody has accepted waits). The subcontractor must be matched to a QuickBooks vendor (QuickBooks > Match), the job to a customer:job, and the labor item chosen. Each one that cannot go says why.
- **Same safety rules as material orders:** only while "Allow changes to QuickBooks" is on, sent once, a refusal can be tried again, a silent failure must be checked in QuickBooks before sending again. Topside never changes or closes the purchase order afterwards; the work order's page shows "In QuickBooks as PO ..." and warns if it was changed after sending.
- Migration 0157. Code: `core/qbd_sub_orders.py`; tests in `core/tests/test_qbd_sub_orders.py`; design in `docs/DESIGN_QBD_SUBCONTRACTOR_POS.md`.


## r337 - Update a purchase order that is already in QuickBooks

- **Material orders that changed after they were sent can now be updated in QuickBooks.** On **QuickBooks > Purchase orders**, a sent order that has changed (a quantity, a material added or taken off, the delivery date) shows **Changed since it was sent** with **Update in QuickBooks** (owners). It opens a page that lists exactly what will change, old and new, and asks you to confirm. Nothing is ever updated automatically.
- **It reads before it writes.** After you confirm, the Web Connector first reads the purchase order from QuickBooks, and only changes it if that is safe: the PO is still open, nothing has been received or billed against it, it is still for the same vendor, and nobody added, removed or re-pointed a line in QuickBooks. Otherwise it stops, says why on the page, and changes nothing ("update it in QuickBooks by hand"). It uses the fresh edit number, so an accountant's edits cannot collide.
- **Lines:** every line is sent again (a line left out would be deleted by QuickBooks), new lines are added, lines taken off the order are removed. A price the accountant put on a line in QuickBooks is kept. The supplier on a sent order is never changed this way.
- **Results:** Updated, Not updated (with QuickBooks' reason; safe to try again), or "never got an answer" (look in QuickBooks, then tick the box to allow another try). One update at a time per order.
- Only material orders so far. First try it on the test copy of the company file (see `docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md`, section 10). Migration 0158; tests in `core/tests/test_qbd_order_updates.py`.


## r338 - Update a subcontractor purchase order that is already in QuickBooks

- **Subcontractor work orders that changed after they were sent can now be updated in QuickBooks**, the same way as material orders. In the "Subcontractor work orders" section of **QuickBooks > Purchase orders**, a sent work order that changed (squares, rate, the typed PO total, the breakdown or the install dates) shows **Changed since it was sent** with **Update in QuickBooks** (owners). It lists the old and new line and total and asks you to confirm. Nothing is automatic.
- **Read first, then change.** The Web Connector reads the purchase order from QuickBooks and only goes ahead if it is still open, nothing is received or billed against it, it is still the same vendor, and it still has exactly the one labor line Topside sent (same item, same customer:job). Otherwise it stops and says why (update it in QuickBooks by hand). The subcontractor on a sent work order is never changed this way.
- The result is Updated, Not updated (QuickBooks' reason; safe to try again), or "never got an answer" (look in QuickBooks, then tick the box to allow another try). The work order's own page shows the status.
- Migration 0159. Code: `core/qbd_sub_order_updates.py`; tests in `core/tests/test_qbd_sub_order_updates.py`. Try it first on the test copy of the company file.


## r339 - Videos from Housecall Pro

- **The Housecall Pro file import can now bring videos across.** On **Setup > Import files from Housecall Pro** there is a new **Include videos** box with a size limit (100, 250 or 500 MB each; 100 is the same as the app's own upload limit).
- **Size estimate first:** with **Count only** ticked as well, it adds up how many videos there are, how many fit the limit and how many MB that is, and how many are bigger. It only asks each link how big the file is; nothing is downloaded or saved, so you can see the storage before deciding.
- **A real run** copies each video onto its job, one at a time, without holding it in memory. Videos show where videos always show on a job. A video bigger than the limit, or in a kind the app cannot play (only MP4, MOV and WEBM are kept), is skipped and counted. Videos have no preview picture. A video that will not come is counted and the run carries on.
- Nothing is copied twice, and photos and documents already copied are not touched: running it with videos ticked after the photos finished only adds videos. The run list shows the video numbers.
- Migration 0160. Docs in `docs/HCP_FILES.md`; tests in `core/tests/test_hcp_videos.py`.


## r340 - Less access for the email setup, and report PDFs by forwarding

- **Setup > Email inbox now starts with a plain explanation of how much of your email Topside gets**, from least to most: by hand, forwarding only the report emails, Microsoft 365 limited to one shared mailbox, and Microsoft 365 with several mailboxes. Whatever is chosen, only report PDFs and replies from your Prospects are kept.
- **Microsoft 365 steps rewritten around one mailbox.** The restriction step now says to make a group of **only the company mailbox** (add estimators only if their lead conversations should be tracked), and gives the `Test-ApplicationAccessPolicy` check so IT can prove Topside can open that mailbox and no other. The page also notes Microsoft's newer RBAC for Applications does the same job.
- **Forwarding with no mailbox access at all.** New steps on the page: a mail-receiving service (Postmark, Mailgun or SendGrid) posts the forwarded emails to Topside's inbound address, and IT adds one Exchange mail flow rule that Bccs only the Roofr and RoofOrders emails to it. Topside then never connects to Microsoft.
- **The inbound address now takes report PDFs** (before, it only read the text of replies): as uploaded files, as a list of base64 attachments (Postmark, Zapier, Make), or inside the whole email. Same rules as the other doors: only recognised reports are kept, never twice, nothing else in the email is saved. Posts up to 40 MB are accepted.
- No migration. Docs in `docs/MEASUREMENT_REPORTS.md`; tests in `core/tests/test_inbound_reports.py`.


## r341 - Welcome tour and Getting started

- **A short welcome tour for new people.** The first time a new login signs in, a few pop-up steps explain: what Topside is, the menu on the left (only the parts that person can open), the search box and the ? help button, and a few good first steps for their role. It can be skipped (Skip tour, or the Esc key) and it is only shown once.
- **A Getting started page** (menu: My day > Getting started) for everyone. It has a checklist of first steps that fits the person's role (owner, office, dispatcher, sales, project manager, warehouse, marketing, bookkeeper or accountant, crew), each with an Open link and a tick box that is remembered per person, a button to play the tour again, and a summary of what is in their menu. A person with two roles gets both lists.
- **Only pages the person can open.** Every step is checked against the same rules the menu and the help button use, so nobody is pointed at a page they cannot open. Nothing in it changes any customer, job or money record.
- **Who sees the tour on its own:** only logins added from now on. Everyone who already had a login was marked as having seen it; they can still play it from Getting started. The help button also knows the new page.
- The wording lives in `core/onboarding.py` (STEPS, EVERYONE and the TOUR texts), so it is easy to change. Migration 0161 (`OnboardingProgress`). Code: `core/onboarding.py`, `core/onboarding_views.py`, `core/static/core/tour.js`, `core/templates/core/getting_started.html`; tests in `core/tests/test_onboarding.py`.


## r342 - The help button is called Ask Topside

- **The ? button is now named "Ask Topside".** On computers it reads "? Ask Topside"; on phones it stays the small ? circle. Its chat box has the same name at the top, and it still sits above the Save bar.
- **The welcome tour and Getting started page use the name,** and only mention the button when your company has it switched on (before, the tour said "when your company has switched it on" even where it was).
- **Getting started on a phone:** each step's Open link now drops under its text instead of sitting at the right edge, where the floating button could cover it, and the page leaves room at the bottom so the last step scrolls clear.
- No migration. Files: `core/static/core/assistant.js`, `core/onboarding.py`, `core/templates/core/getting_started.html`; tests in `core/tests/test_assistant.py` and `core/tests/test_onboarding.py`.


## r343 - A safety net: tests run automatically on every push

- **GitHub now runs all of Topside's tests on every push** (`.github/workflows/tests.yml`): the Django checks, a check that no database change was forgotten, and the whole test suite on a clean computer. A green tick on a commit means it all passed; a red cross means something broke, with the failing test in the run's log (GitHub > Actions).
- **Next step, in Render:** set the web service's **Auto-Deploy** to **After CI Checks Pass**, so a push that fails its tests is not put on the live site. Steps are in `docs/SAFETY_NET.md`.
- Nothing in the app changes. The tests use their own throwaway database and never touch the live site's data.


## r344 - QuickBooks Online is retired

Topside works with QuickBooks **Desktop** (the Web Connector). The separate live connection to QuickBooks **Online** was never going to be used, so its code, pages and menu entries are gone.

- **Removed:** the QuickBooks connection page and its log; sending invoices to QuickBooks Online (and its Send / Update / Void buttons on the invoice page); the QuickBooks payment page on the customer's invoice; pulling payments and job costs from QuickBooks Online (including the daily cost pull in the hourly job); sending job notes to QuickBooks (the "Send this note to QuickBooks" tick box and links); "Pull straight from QuickBooks" on the Import from QuickBooks page; the four `QBO_*` settings; and about 1,500 lines of code with their tests.
- **Kept:** everything for QuickBooks Desktop, and the **report-file imports** (Setup > Import from QuickBooks, and the job cost uploads that feed Job Profit), which read files you upload and never connect to QuickBooks.
- **Moved, not lost:** Desktop's matching still names customers and jobs the way the accountant does ("Hayes, Pat and Sam"), now from `core/qb_names.py`. The "Job name in QuickBooks" setting moved from the Online connection to the QuickBooks Desktop settings page (QuickBooks > Settings), and its old value was copied across (migration 0162).
- **Privacy page:** the paragraph about connecting to QuickBooks now describes the Desktop connection and no longer mentions QuickBooks' payment page. Please read it once, since it is customer-facing.
- **Left in place on purpose:** the little "QuickBooks id" columns on invoices, customers and jobs (history, and Desktop uses one to avoid re-sending an invoice that is already in QuickBooks), and the two unused database tables for the old connection (its saved sign-in tokens and log). Dropping those tables is a separate, undoable-only-by-backup step that waits for an owner's go-ahead.
- Tests: `core/tests/test_qbo_retired.py`. The CI check (r343) now uses newer versions of its GitHub building blocks.


## r345 - Send feedback

- **Anyone signed in can tell the office what is confusing.** The new **Send feedback** page (menu: My day > Send feedback) takes a kind (something is confusing, something is not working, or an idea) and a few words. It remembers who sent it and which page they were on (the page's address without anything after a ?, and its title), and nothing else about them. A person can send up to 10 an hour.
- **From where people get stuck:** the Ask Topside box has a "Something confusing? Tell us." link that opens the form with the page you were on filled in, and Getting started has a Send feedback card. The tour's last step mentions it.
- **Owners read it on Setup > Feedback**: a list with Sent, Who, Kind, What they said, Page and Status, with filters, search, and "Mark as seen" / "Mark as done" (plus a note box for what was done). The Setup hub shows a number for how many are new. Owners and executives can open the list; nobody can add entries there by hand.
- This is saved and read by people, unlike Ask Topside, which stores nothing; the form says so ("it is saved, and the office reads it") and asks people not to type passwords or customers' private details.
- Migration 0163. Code: `core/feedback_views.py`, `FeedbackAdmin` in `core/admin.py`, `core/templates/core/feedback_form.html`; tests in `core/tests/test_feedback.py`.


## r346 - Weekly executive summary email

- **One email each week for the people in charge**, so they see how the business is doing without opening Topside. It covers the seven days ending yesterday, set beside the seven days before:
  - **Sales:** new leads, estimates sent, jobs sold and what they were worth, and estimates still waiting for an answer.
  - **Work:** jobs finished, and jobs in progress now.
  - **Money:** invoices sent and the amount invoiced, payments received, what is owed to you now, and how much of that is overdue.
  - **Needs you** (only things that have something waiting): stuck, waiting or late jobs, overdue invoices, visits this week with no crew, late deliveries, time entries to approve, time corrections, and new feedback, each with a link into Topside.
- **Set up in one click:** Money > Report emails shows a "Weekly executive summary" card with **Set it up for the owners and executives**. It makes a schedule (every Monday at 7 AM) to every active person with the Owner or Executive role who has an email address, and starts it **switched off**, so you can press **Email me a test** first and then **Switch on**. The day, hour and people can be changed on the schedule's edit page, like any other report email.
- Same safety rules as the other report emails: nobody receives it unless their own login can open the jobs, invoices and money pages (anyone who cannot is named and skipped), at most one email per day, and nothing is attached because the numbers are in the message itself.
- Needs email set up on the host (the same settings as every other email Topside sends) and the hourly job running, which already drives the other scheduled emails.
- Migration 0164 (the new kind). Code: `core/executive_summary.py`, `core/report_mail.py`; tests in `core/tests/test_executive_summary.py`.


## r347 - The unused QuickBooks Online database tables are dropped

- **The two database tables of the retired QuickBooks Online connection are removed** (migration 0165): the saved connection record (including its stored, encrypted sign-in tokens) and the log of what happened. Nothing in Topside reads them any more, and the one setting still in use, "Job name in QuickBooks", was moved to the QuickBooks Desktop settings in r344.
- This permanently deletes whatever was stored there; the only way back is restoring a backup taken before the deploy. The invoice, customer and job "QuickBooks id" columns, and the report-file imports, are untouched.
- If Topside was ever connected to QuickBooks Online, the access it was given still shows in your Intuit developer account until you revoke it there (the saved tokens are gone, but it is tidier to remove the authorisation too).
- Test: `core/tests/test_qbo_retired.py`.


## r348 - Two-step sign-in is required for the people in charge

- **Owners, executives, bookkeepers and accountants must now use two-step sign-in** (a code from an authenticator app, after the password), from a date an owner sets at **Setup > Branding > Sign-in security**. Nothing changes until a date is set.
- **Before the date:** they see a reminder once a day. **From the date:** they are taken to the Two-step sign-in page and can only sign out, change their password or set it up, until it is on; then everything opens again. Once the requirement applies they cannot switch it off (an owner can reset someone who lost their phone from Users).
- **Other roles are not affected.** Users shows two columns, **Two-step** (has it) and **Must use two-step** (their role requires it). The Getting started checklist says "Your role requires it." where that applies.
- **Lockout protection:** owners can reset anyone from Users; `python manage.py reset_two_step <username>` does it from the host's Shell when no owner can; and `CRM_REQUIRE_TWO_STEP=0` on the host switches the whole requirement off in an emergency. The guide is in `docs/TWO_STEP.md`.
- Migration 0166 (the date). Code: `core/two_step.py`, `core/middleware.py`; tests in `core/tests/test_two_step_required.py`.


## r349 - Backup restore drills

- **Setup > Backups now has a Restore drill.** One button loads the newest backup into a brand-new scratch database, checks that every kind of record came back in the right number with no broken links between records, and deletes the scratch copy. It takes a few minutes in the background; the page shows each run (passed with the record counts and time, or failed with the reason).
- **It cannot touch live data.** The drill runs in a separate process whose only database is the scratch file (a setting read only by that process), and its worker refuses to run on anything else. Nobody waits while it runs. This replaces relying on the older "Test restore" button, which loaded the backup into the live database inside a transaction it then undid (still there for a quick look, but the drill is the safer test).
- **It reminds you.** If no drill has passed in 35 days (or none ever has, or the last one failed): a line on the Backups page, a red number on the Setup hub's Backups card, and a "Backups not proven by a restore drill lately" line in the weekly executive summary.
- **A command for drills on another computer:** `python manage.py verify_backup <backup zip>` does the same drill for a downloaded backup, for the "Render is gone" test. `docs/BACKUP_DRILL.md` has the monthly routine, the off-server drill, what a drill does not prove (photos in the bucket, an off-site copy, the hosting provider's own backups), and how a real emergency restore goes.
- Found while building it: two of this week's data migrations ignored which database they were given; they now use the one they are run on.
- Migration 0167. Code: `core/backup.py`, `core/restore_drill.py`, `core/management/commands/drill_worker.py`; tests in `core/tests/test_restore_drill.py`.


## r350 - Every writing helper now runs on Claude

- **One AI service, not two.** The lead writing helper (Setup > Calling: "Summarize this lead", "Draft a reply", r247), call summaries (r243) and marketing caption suggestions (r252) used to go through the same OpenAI-compatible service as voice-to-text dictation (`TRANSCRIBE_API_KEY`). They now talk to Claude instead, the same AI service that already ran the help button (`ANTHROPIC_API_KEY`, r330). Voice-to-text itself (turning a recording into words) is unaffected and still needs its own `TRANSCRIBE_API_KEY` - Claude does not take audio.
- **Setup > Calling** explains this on both boxes now, and says plainly when `ANTHROPIC_API_KEY` is missing.
- **A call's transcript no longer waits on the summary.** If Claude is not set up (or is briefly unreachable) while the lead-facing writing helper still raises a clear message, a call's own write-out now just comes back without a summary line rather than being marked failed and retried - the transcript is the part that matters.
- **New shared module:** `core/claude.py` is the one place that talks to Anthropic's API (`ANTHROPIC_API_KEY`, `ASSISTANT_MODEL` to pick another model); `core/assistant.py` (help button) and `core/voice.py`'s `chat()` / `summarize_call()` (writing helper, call summaries, marketing captions) both call into it.
- Migration 0168 (wording only, on `CallSettings.ai_assist` and `CallSettings.transcribe`; no data changes). Tests: `core/tests/test_claude.py`, and updated fakes in `core/tests/test_r243.py` and `core/tests/test_r247.py`.


## r351 - Fixed a quiet bug in the follow-up emails' "expired" check

- **`core/followups.due()` checked expiry against the real clock instead of the `now` it was given.** Harmless in production (the hourly job always uses the real time anyway), but it meant the automatic-follow-up tests (`test_r209.py`) used a fixed sample date and then slowly drifted into "expired" as real time passed the estimate's 30-day validity window - which is exactly what broke CI on this date, unrelated to anything else just shipped. One-line fix: `today = timezone.localtime(now).date()`.


## Design note - A read-only Claude connector (MCP) for Topside

No code - a design doc only, `docs/DESIGN_MCP_CONNECTOR.md`. Sketches a way for staff to ask Claude about jobs, invoices, claims and profit without opening Topside: each person's own token would map to their own login and be checked against that login's real permissions on every call, not a flat admin-picked scope list like the existing read-only API (`core/api.py`). Checked the work Claude account's settings: custom connectors are a real feature there, but adding one is currently disabled, almost certainly a workspace admin setting rather than a plan-tier limit - worth raising with leadership alongside the Microsoft 365/Outlook connector approval already being discussed.


## r352 - Booking an estimate visit is no longer called "New estimate"

- **Dashboard's "+ New estimate" button, which actually books an estimator's visit on the schedule, is now "Schedule estimate visit."** Its destination, the estimate visit type, the date prefill and the scheduling permission are all unchanged - label only.
- **Every button that actually starts the quote workflow now says "Create estimate"**: the Customer page, Job overview, and the global Create new menu (previously "+ New estimate" on the first two, plain "Estimate" in the menu). Job selection, estimate versioning and permissions are unchanged.
- Code: `core/templates/core/dashboard.html`, `core/templates/core/customer_page.html`, `core/templates/core/job_overview.html`, `core/templatetags/newmenu.py`. No migration. Tests: `core/tests/test_estimate_kind.py`, `core/tests/test_estimates.py`, `core/tests/test_create_new.py`.


## r353 - The customer estimate picker can no longer pick up a same-named customer's job

- **A customer with several jobs whose "Create estimate" button sent you to the find-a-job page searched by the customer's name, not by the customer.** A different customer who happened to share that name could have their jobs offered instead.
- **The picker now carries the customer's id and scopes the job list to that customer on the server**, before any search, count or limit is applied. The scope survives a search submission on the page, shows job number and address so same-customer sites stay distinguishable, and an unknown or bad id shows "That customer could not be found" rather than ever falling back to the global list. The global picker (Create new menu) is unchanged and still searches across every customer; the one-job and no-job shortcuts and the next-estimate-version logic are unchanged.
- Code: `core/views.py` (`_customer_estimate_url`), `core/invoice_new_views.py` (`estimate_pick_job`), `core/templates/core/estimate_pick_job.html`. No migration. Test: `core/tests/test_create_new.py` (two same-named customers, multiple sites each).


## r354 - Field mode's job search can no longer bring back a previous job's Clock in button

- **A slow or out-of-order response to Field mode's "Find a job" search could land after the person had already cleared the box or typed something else, re-showing a stale job's Clock in button.** Every keystroke now invalidates whatever search is still pending or in flight, so only the response matching the text currently in the box is ever drawn; clearing the box, or dropping below the 2-character minimum, removes the rows immediately instead of waiting for a response.
- **Distinct loading, no-results and error states**, the last with a Try again button that re-runs the same search; the results box is an `aria-live="polite"` status region so screen readers hear the state change. Clock-in rules, permissions and the read-only "View as" page (no search box there) are unchanged.
- Code: `core/templates/core/field_mode.html`. No migration. Verified by hand: slow/out-of-order responses, a cleared query and a failed request followed by retry (a crew account at phone width, and the desktop read-only view) - no automated test harness for this page's inline JS.


## r355 - Job overview: common actions near the status, clearer shortcuts, a shorter Timeline

- **Add a visit, Write today's report and Start an inspection now sit right under "Where this job stands"**, each gated by the same permission the full section already used. If an inspection is already in progress, that spot shows "Open inspection" instead, straight to it, rather than offering to start a second one.
- **The shortcut row (Days, Estimates, Invoices, Materials, Notes, Time, Subs, Photos, Roof pins) now jumps to that section further down the same page wherever one exists**, instead of always opening the job edit form; a shortcut into a collapsed section (like Invoices, or a card folded into "Add: ...") opens it and scrolls there. Time and Subs have no section of their own on the overview, so those two still open the form, now marked with a small &#8599; so it's clear they leave the page. Existing direct URLs (Photos, Roof pins) are unchanged.
- **Timeline shows a short preview (the last couple of past entries plus what's coming up) with a "Show full timeline" to expand the rest**, so a job with a long history no longer stretches the cards next to it - the job overview grid no longer stretches any card to match a taller neighbour.
- Code: `core/job_overview_views.py`, `core/job_status.py` (new `timeline_preview`), `core/templates/core/job_overview.html`. No migration. Tests: `core/tests/test_job_numbers_merge.py`, `core/tests/test_job_status.py`.


## r356 - The "needs materials ordered" dashboard alert is now a worklist, not just a count

- **The Dashboard's "jobs have work scheduled... with no materials ordered" alert now opens the exact list it counts**: the Deliveries page's existing "Work is scheduled and nothing is ordered" section, which already used the same eligibility function (`deliveries.jobs_needing_orders`), so the count and the list can never drift apart. Each row now also shows the job's assigned PM ("Unassigned" in red when there is none) and links to that job's material list, but only when the viewer has permission to open it (dispatchers and similar roles that may see Deliveries but not a job's material list no longer get a link that 403s).
- Kept the existing definition of "materials ordered" (a draft order, or no order, still counts as not ordered; delivered, confirmed, placed and partial orders all count; PMP jobs and jobs with "Needs materials" unticked are excluded) and the existing "earliest qualifying work date" sort, both unchanged in `core/deliveries.py`.
- The same board/worklist/count-sharing shape (one source of truth both counted and rendered) would carry over cleanly to double-bookings and overdue invoices, which already have their own `attention.py` entries but no dedicated worklist page yet - left for a later pass.
- Code: `core/deliveries.py` (`jobs_needing_orders` now carries `owner`), `core/delivery_views.py`, `core/templates/core/deliveries.html`, `core/attention.py`, `core/views.py` (new `materials_worklist` dashboard URL, anchored to `#dl-need`). No migration. Tests: `core/tests/test_deliveries.py`.


## r357 - Holds can now get a follow-up owner and date, separate from when it's expected to clear

- **Marking or editing a hold can now also set a Follow-up owner and Follow-up date**, next to the existing Expected date - for when a customer has given no date at all but the PM still needs to call Thursday. Shown beside the hold reason on Job overview, with "No follow-up owner assigned" or an overdue follow-up date called out in red.
- **The follow-up is backed by one open Task per active hold** (reusing the existing Task/My day machinery rather than inventing a new reminder type): editing the hold's follow-up fields updates that same task instead of creating a second one; finishing the task (from Tasks or My day) leaves the hold itself in place until someone explicitly clears it; clearing the hold finishes the task too, taking it off open work while keeping it as history; a later hold on the same job gets its own task. My day now has a "Your hold follow-ups" card (job, hold reason, follow-up date, overdue in red) for whoever the follow-up is assigned to.
- Existing holds with no follow-up owner or date are unaffected (both fields are optional, and `place_hold`'s new parameters are keyword-only so every existing caller is unchanged).
- Code: `core/models.py` (`JobHold.follow_up_owner`, `follow_up_on`, `follow_up_task`), `core/job_status.py` (`place_hold`, `clear_hold`, `hold_view`, new `follow_ups_for`), `core/job_status_views.py`, `core/job_overview_views.py`, `core/myday.py` (`MyDay.hold_follow_ups`), `core/templates/core/_hold_form.html`, `core/templates/core/job_overview.html`, `core/templates/core/my_day.html`. Migration: `0169_jobhold_follow_up_on_jobhold_follow_up_owner_and_more.py` (three nullable fields, safe on upgrade). Tests: `core/tests/test_job_status.py` (`FollowUpTests`, plus the job-page form), `core/tests/test_dashboard.py` (`MyDayVisitsTests`).


## r358 - The header search and the sidebar's Ctrl+K both now say what they actually search

- **The always-on header box is now labelled "Find a customer or job" with a real `<label>` (not just a placeholder) and an aria-label spelling out that it also matches estimates, invoices and notes** - it already did; nothing was discoverable about that beyond the placeholder text.
- **The sidebar's "Search apps and models..." box is relabelled "Find a page or tool"** (it opens the same Ctrl+K command palette that also returns customers, jobs, estimates, invoices and notes - its own `aria-label` on the trigger and on the modal's search input spell out that wider scope) and **is now keyboard-reachable** (`role="button"`, `tabindex="0"`, Enter/Space open it), which it was not before. The two inputs now have clearly distinguishable accessible names. No change to shortcuts (Ctrl+K / Cmd+K still open the command palette from anywhere), result permissions, or where focus lands.
- Code: `templates/unfold/helpers/header.html`, `templates/unfold/helpers/search.html` (new project override of the Unfold default), `templates/unfold/helpers/command.html` (new project override, adds one `aria-label` to the vendor markup, otherwise byte-identical). No migration. Tests: `core/tests/test_r283.py`.


## r359 - Job overview: a "Production handoff" summary once an estimate is accepted

- **A compact "Production handoff" card now sits under "Where this job stands" for any job with an accepted estimate**, answering the four questions a PM otherwise had to open several pages to piece together: which estimate was accepted (linked, with its version/option), when the next tear-off or install is scheduled ("Not scheduled yet" plus the existing "+ Add a visit" action when there isn't one), whether materials are ordered (reusing the same classification Deliveries and the job's health already use, so "late" or "arrives after the crew" show here too), and who owns the job ("Unassigned" plus an "Assign a PM" link straight to the edit form, when the viewer may change jobs).
- The card is absent for a job that has never had an estimate accepted - nothing to hand off yet - and stays accurate automatically since it reads the same live estimate, schedule and materials data as the rest of the page rather than caching anything.
- Code: `core/job_status.py` (new `handoff_summary`), `core/job_overview_views.py`, `core/templates/core/job_overview.html`. No migration. Tests: `core/tests/test_deliveries.py` (`HandoffTests`).


## r360 - Crew leads and laborers now land on Field mode, not an empty dashboard

- **Logging in as a crew lead or laborer now opens Field mode instead of My day** - the giant-button view built for a phone on a roof is their more immediate need; My day (all visits, hours, corrections) is still one tap away from Field mode's existing link. This only changes where a crew-only login lands at `/app/`; My day itself, and every other page that already linked to it, are unchanged.
- Code: `core/views.py` (`dashboard`'s crew redirect). No migration. Tests: `core/tests/test_dashboard.py`.


## r361 - Two permission gaps closed in last round's hold follow-ups and Production handoff

- **Posting a hold's follow-up owner now re-checks the same eligible list the form offers**, instead of trusting whatever employee id was posted. The picker already only listed employees who can open a job page (r357's fix), but a hand-edited form or a stale page could still post anyone else's id and have it accepted; it's now silently dropped instead.
- **The Production handoff card no longer states materials status to a login that can't see materials** (Sales, say): the "Materials: ..." line is now gated by the same permission as the "Open materials" link beside it, instead of always rendering the text while only hiding the link.
- Code: `core/job_status_views.py` (`hold_set`), `core/job_overview_views.py` (`job_overview_page`), `core/templates/core/job_overview.html`. No migration. Tests: `core/tests/test_job_status.py`, `core/tests/test_deliveries.py`.


## r362 - Three more dashboard/Field mode rough edges fixed

- **The "invoices are past due" dashboard alert now opens the overdue list itself**, not every unpaid invoice (`/app/unpaid/?show=overdue`, a filter the page already supported).
- **The "estimates have had no answer" dashboard alert now opens the dedicated Estimate follow-ups page**, filtered to the same 7+-day window the alert itself counts (`/app/follow-ups/?days=7`), instead of the raw admin list of every sent estimate.
- **Field mode's clock-out "tap again to confirm" now announces itself through the page's existing toast** (the same `aria-live="polite"` region already used for the geolocation check), instead of only swapping the button's visible text - a screen-reader user previously got no cue that the button armed or that it would silently revert after 5 seconds.
- Code: `core/views.py` (`dashboard`'s attention urls), `core/templates/core/field_mode.html`. No migration. Tests: `core/tests/test_photos_cloud.py`.


## r363 - Double-booking alert now opens on the right week

- **The "double-bookings in the next 2 weeks" dashboard alert now opens the schedule board already on the week the clash falls in**, instead of always defaulting to today's week - which, for a clash up to two weeks out, often meant the board opened with nothing visibly wrong. The schedule board already outlines a double-booked visit in red, flags the lane as "overlapping" and shows a page-level "N double-booking(s)" chip, so landing on the right week was the only piece missing.
- Code: `core/attention.py` (`double_booked`, `build_attention`'s schedule block). No migration. Tests: `core/tests/test_customers_search.py`.


## r364 - Job Overview's "Add a visit" no longer repeats itself

- **The Schedule card's own "+ Add a visit" link is gone** - the quick-actions bar at the top of the page already offers the same action, and the Production handoff card adds its own when a job has no work day scheduled yet; a third identical link at the bottom of the Schedule card said nothing the other two didn't already.
- Code: `core/templates/core/job_overview.html`. No migration. Tests: `core/tests/test_deliveries.py`.


## r365 - Every double-tap confirm now announces itself, and DEBUG fails closed

- **Every "tap/click again to confirm" button now announces through the page's toast, not just a silent label swap** - the same gap r362 closed for Field mode's clock-out button existed in eight more places: My day's "Mark done", the schedule board's and visit panel's "cancel visit", the visit list's "cancel" and "rain out", photo and video delete, denying a time correction, and removing a saved view. A screen-reader user previously got no cue that any of these armed, or that they'd silently revert after a few seconds.
- **`DJANGO_DEBUG` now fails the app closed, not open, on a real deploy.** If `RENDER_EXTERNAL_HOSTNAME` is set (Render sets this itself) but `DJANGO_DEBUG` was never set on top of it, the app now refuses to start instead of quietly defaulting to `DEBUG=True` and shipping verbose error pages. Mirrors the existing `SECRET_KEY` guard right below it. Nothing changes for local development, where neither variable is set.
- Code: `core/templates/core/my_day.html`, `core/templates/core/schedule_board.html`, `core/templates/core/_visit_panel.html`, `core/templates/core/visit_list.html`, `core/templates/core/photos.html`, `core/templates/core/time_corrections.html`, `core/templates/core/_saved_filters.html`, `config/settings.py`. No migration. Tests: `core/tests/test_dashboard.py`, `core/tests/test_board.py`, `core/tests/test_schedule_day.py`, `core/tests/test_visits.py`, `core/tests/test_r267.py`, `core/tests/test_claims_corrections.py`, `core/tests/test_settings.py` (new).


## r366 - Two people working at once can no longer quietly undo each other's changes

- **A job edit page left open can no longer put back what someone else changed in the meantime.** The job form saves every field on it, so a page opened at 9:00 and saved at 9:10 used to write back the 9:00 stage, contract total, sold and completed dates, even if an estimate had been accepted (or the card moved on the pipeline) at 9:05, and it logged that as a backward stage move by the person saving. The form now carries a fingerprint of the job's values as the page was opened; if they've changed since, the save is refused with "Someone else changed this job after you opened this page..." and nothing is saved. Only the fields on the form count, so a change to something the form doesn't show (a share link, the QuickBooks cost) never gets in the way, while a change made any way at all (another page, a bulk tool) does.
- **The schedule board's Undo no longer wipes out a colleague's later change.** Undo used to put the visit back exactly as it was, even if someone had moved it, reassigned it or changed its status since; undoing a rain-out did the same for the whole day. Every undo now records how the visits looked right after the action and refuses ("This visit has been changed since...") if any of them is different, the way the pipeline board's Undo already did. A rain-out undo is all or nothing. Moves, rain-outs and quick status changes (Confirm, Start, Done, Cancel) are all covered.
- Code: `core/admin.py` (`JobAdminForm`, `JobAdmin.change_form_before_template`), `core/templates/core/_job_form_version.html` (new), `core/moves.py` (`_after`, `_same`, `_restore_one`, `apply_move`, `rain_out`, `set_status`). No migration. Tests: `core/tests/test_job_numbers_merge.py`, `core/tests/test_board.py`.


## r367 - Three more same-moment clashes: lead email replies, estimate copies, pipeline moves

- **A lead's email reply is stored once and the team is told once, even when two mailbox reads overlap.** Opening a lead page reads the mailbox if it hasn't been read for a few minutes, but the "last read" time was only updated after the read finished, so everyone who opened a lead page during a read started another one; two reads (or a read and the hourly job) could both store the same new reply and both send "Name replied by email". Storing a reply now holds the lead's row and checks again first, which covers every way mail comes in (the mailbox, Microsoft 365, the forwarding address). Separately, a page now claims the read before starting it, so only one page reads the mailbox at a time.
- **Two people copying the same estimate at the same moment now both get a copy**, as versions N and N+1, instead of the second one getting an error page. The job is held while the version number is picked; if a clash still happens (it can't be held on the SQLite dev database), the person is told someone else just copied it, and nothing half-made is left behind.
- **A pipeline card someone else has just moved is no longer moved again blind.** The board now sends the stage it showed the card in; if the job has left that stage in the meantime, the move is refused with "... was just moved to X by someone else. Refresh the page", instead of overwriting their move and leaving two history rows. The move is also checked and saved under the job's lock, and it saves the job as it is now, not as it was when the request loaded it. The pipeline's Undo is checked under the same lock.
- Code: `core/lead_inbox.py` (`ingest`, `poll_if_stale`), `core/estimate_workflow.py` (`copy_version`), `core/estimate_workflow_views.py` (`estimate_copy`), `core/pipeline.py` (`move_job`, `undo_move`), `core/views.py` (`pipeline_move`), `core/templates/core/pipeline_board.html`. No migration. Tests: `core/tests/test_r229.py`, `core/tests/test_estimates.py`, `core/tests/test_pipeline.py`.


## r368 - Two pay applications made at the same moment can no longer share a number

- **Making a progress-billing application now holds the job first.** Two people making an application on the same job at the same moment could both find no draft, both take the same next number, and leave two drafts with the same "Application for Payment No." for the customer. Now the second one waits for the first to finish, then sees its draft and gets the usual "There is already a draft application for this job. Send or void it first." Editing a draft already held its own invoice and is unchanged. (The job can't be held on the SQLite dev database; the live PostgreSQL one does.)
- Code: `core/pay_apps.py` (`create`, `_hold_job`). No migration. Tests: `core/tests/test_pay_apps.py`.


## r369 - The tests now also run on PostgreSQL, like the live site

- **GitHub now runs every push twice, side by side: on PostgreSQL 16 (what the live site on Render uses) and on SQLite (what a copy on your own computer uses).** Until now the tests only ever ran on SQLite, so anything that behaves differently on the live database went unchecked, including the "hold the row" protection from r367 and r368, which SQLite simply ignores. Both runs must pass; with Render's Auto-Deploy set to "After CI Checks Pass" (docs/SAFETY_NET.md), a push that fails either is not deployed.
- **New tests that prove the row locks work**, with two real database connections at once (`core/tests/test_real_locks.py`): two people moving the same pipeline card, copying the same estimate, making a pay application on the same job, and two mailbox reads seeing the same reply. Each checks that the second person actually waits while the first holds the row, then that the result is right. They run on PostgreSQL only (skipped on SQLite), and removing a lock makes them fail.
- **Fixed, found by the first PostgreSQL run: a NUL character (`%00`) in a page address crashed the page with a server error on the live database** (for example `/app/claims/?carrier=%00`), because PostgreSQL refuses it in a query while SQLite let it through. NUL characters are now dropped from every page's `?parameters` before the page sees them (`core.middleware.DropNulCharacters`, first in the list after Django's security middleware), so every filter and search box is covered at once. That was the only app bug the first PostgreSQL run found.
- **`manage.py test --keepdb --parallel` on PostgreSQL re-makes the per-worker test databases each run**, as it already did for SQLite's per-worker files (`core/testrunner.py`). Tests that commit for real (the backup tests and the new lock tests) empty every table when they finish, and a kept worker copy would otherwise start the next run without the migrations' starting data.
- **Two tests that only passed because of SQLite are made sturdy**: the pipeline search test looked for job numbers starting "J00" (true only while record ids are small; on PostgreSQL ids keep climbing across tests), and the Customers search comparison test's copy of the old search read customers in no particular order (SQLite happens to return them by id). Neither was a problem in the app itself: the real Customers search already sorts by id.
- **Crew members are now always listed by name** (after the lead, where the lead comes first): on a visit's side panel, the crew day sheet, My day, the schedule board, the calendar feed and the API. These lists had no set order, which on SQLite meant "the order they were added" but on PostgreSQL could change from one look to the next. Found by a second PostgreSQL run.
- README: how to run the tests on PostgreSQL on your own computer.
- Code: `.github/workflows/tests.yml`, `core/middleware.py`, `config/settings.py` (`MIDDLEWARE`), `core/testrunner.py`, `core/views.py`, `core/day_sheet.py`, `core/myday.py`, `core/schedule.py`, `core/calendar_feed.py`, `core/api.py`, `README.md`, `docs/SAFETY_NET.md`. No migration. Tests: `core/tests/test_real_locks.py` (new), `core/tests/test_backup_security.py`, `core/tests/test_testrunner.py`, `core/tests/test_pipeline.py`, `core/tests/old_directory.py`.


## r370 - A totals-only usage report, to run on the live site

- **New: `manage.py usage_counts`** prints how many of each kind of record there are, all time and in the last 12 months: jobs by type, invoices by kind and status (with tax, pay applications, ones that came from QuickBooks), payments by method (refunds, card fees, Stripe), credit memos, estimates and change orders, material and subcontractor orders by status, insurance claims, and what has been sent to QuickBooks Desktop and how it went. It is for deciding what QuickBooks should take next, from real numbers instead of guesses.
- **Totals only**: never a name, address, amount, note or any other content of a record, so the output is safe to paste into a chat or an email. It only reads and changes nothing. Run it on the live site from Render > the web service > Shell.
- Code: `core/usage_counts.py` (new), `core/management/commands/usage_counts.py` (new), `README.md`. No migration. Tests: `core/tests/test_usage_counts.py` (new).


## r371 - A saved QuickBooks start date, "entered by hand", and nothing left waiting unseen

- **QuickBooks > Settings now has a Start date**: the day Topside starts putting things into QuickBooks. All five QuickBooks pages (Invoices, Payments, Stripe payouts, and material and subcontractor orders on Purchase orders) list everything on or after it until it is in QuickBooks, however old. Before, each page's date box reset to "the last 14 days" (30 for payouts) every time it opened, so anything not sent within two weeks quietly dropped off the list and out of its "not ready" summary. That is how two of the three live Stripe card payments, and with them their payouts, were left out of QuickBooks. The page suggests the day of the first thing Topside sent. Until a start date is set, the pages work as before, with a notice saying so.
- **The date box stays** for looking further back than the start date, with a warning to check that the accountant did not already type those in by hand. The pages also now read everything since the date, not just the newest 400 invoices or payments, or 60 orders.
- **New "Entered by hand" on each page**: every item that belongs in QuickBooks and is not there yet is listed one by one with its reason ("Ready to send." or what is holding it), and an owner can mark one as already typed into QuickBooks (with a tick confirming they looked). It is then never sent and stops counting as waiting; "Put back to waiting" undoes it. Both are written to Setup > Activity. It also works for one QuickBooks never answered, once it has been found there.
- **A Stripe payout that holds a hand-entered payment is held for hand entry** ("Enter the deposit by hand too, then mark it"), since Topside has no QuickBooks id for that payment to put in the deposit.
- **Dashboard (owners): "N things have waited more than 3 days to go to QuickBooks"**, linking to the page with the most and naming what (for example "2 payments"). It counts both things ready to send and things held for a reason a person must fix, and only shows while "Allow changes to QuickBooks" is on.
- Design: `docs/DESIGN_QBD_START_DATE.md`. Migration 0170 (`QbdLink.start_on`, and "Entered by hand" as a QuickBooks outcome). Code: `core/qbd_start.py` (new), `core/qbd_views.py`, `core/qbd_invoices.py`, `core/qbd_payments.py`, `core/qbd_payouts.py`, `core/qbd_orders.py`, `core/qbd_sub_orders.py`, `core/attention.py`, `core/views.py`, `config/urls.py`, `core/templates/core/_qbd_waiting.html` and `_qbd_since_note.html` (new), the five QuickBooks page templates and `qbd_settings.html`. Tests: `core/tests/test_qbd_start.py` (new).


## r372 - Hourly office staff can clock in from the dashboard

- **New "Uses the time clock" tick on each employee** (Employees, on the person's page). Ticked people get a **Clock in / Clock out** card at the top of their dashboard. Clocking in needs no job: it is recorded as **Office** time. Clocking out takes a second tap (announced to screen readers), like Field mode. Crew keep the clock on My day and Field mode as before, ticked or not.
- **"Office" is a new kind of time** next to Shop / yard, Travel and Training. It has its own column on Payroll hours and in its spreadsheet download. Everything else that works on time entries (approving hours, time corrections, the "forgot to clock out" alert) covers office time unchanged.
- The person's login must be linked to their employee record, as for crew.
- Migration 0171 (`Employee.uses_time_clock`, the Office activity). Code: `core/models.py`, `core/myday.py` (`office_clock`), `core/views.py` (`dashboard`), `core/payroll_hours.py`, `core/templates/core/dashboard.html`, `core/templates/core/payroll_hours.html`. Tests: `core/tests/test_office_clock.py` (new).


## r373 - Payments on invoices that came from QuickBooks can be sent there

- **A payment on an invoice brought in from QuickBooks is now ready to send** on QuickBooks > Payments (it used to stop at "The invoice is not in QuickBooks yet"). The import never brought QuickBooks' own id for those invoices, so Topside **asks QuickBooks for the invoice by its number first**, then sends the payment on it. Both steps run on the Web Connector's next visit, one after the other; nothing changes in QuickBooks until the second.
- **Nothing is sent, and the reason is shown, when** QuickBooks has no invoice with that number or more than one; the invoice is for a different customer (a job under the matched customer, or the customer above the matched job, is fine); it is **paid already**, or has less left to pay than this payment; or it **already carries a payment of exactly this amount** (most likely this one, typed in by hand: mark it "entered by hand"). The look-up is repeated every time, so the balance it checks is always fresh. A refused look-up can be sent again.
- The payment uses the invoice's own customer and receivable account as QuickBooks has them. Its memo names the QuickBooks invoice number.
- **These invoices show their QuickBooks number** on the QuickBooks pages ("INV-0042 (QuickBooks #1234)"). While the look-up is under way, the payment's line says "Looking up invoice 1234 in QuickBooks first."
- **Payments the QuickBooks invoice import made itself are recognised as already in QuickBooks.** They are never offered for sending and are not counted by the dashboard's "waiting to go to QuickBooks" alert.
- Housecall Pro invoices are unchanged: they are not in QuickBooks under their number.
- No migration. Code: `core/qbd_payments.py`, `core/qbd.py`, `core/qbd_start.py`, `core/qbd_views.py`, `core/qbo_import.py`, `core/templates/core/qbd_payments.html`. Tests: `core/tests/test_qbd_invoice_lookup.py` (new).


## r374 - The job page leads with who owns it, what is next and what is in the way

- **The title is the job's name** when it has one, with the job number beside it; jobs without a name keep the number as the title. Stage, job type and the customer's address sit right under it. Edit and History are where they were, for the same people.
- **A production summary under the title**: project manager ("Unassigned" when nobody), the hold's follow-up owner (its own line, only while the job is waiting), the next visit (the next tear-off or install, as the handoff already worked it out, else the next visit of any kind; "No visit scheduled" when none) and whether materials are ready (the handoff's own rule, shown only to people who may see materials). Once an estimate is accepted it is headed "Production handoff" with the accepted version, as before.
- **The section tabs move up, directly under the summary**, with the same counts and links. Overview is marked as the page you are on, a tab that jumps down the page is marked while you are there, and on a phone the tabs scroll sideways.
- **"Needs attention" replaces the list of reasons.** Each thing in the way has a short label, how long or how bad, the useful detail and the action the page already had for it: the hold ("Waiting on customer · 19 days", with its follow-up, and "Update waiting status"); overdue deliveries counted once ("2 deliveries overdue · up to 6 days late"), each order still listed with its link, and "Open materials"; other order problems; work coming with nothing ordered; no work scheduled ("Add a visit", for people who may add one); no project manager ("Assign a PM"); overdue tasks; project timeline phases behind ("Open the Gantt chart"); and a long time in one stage with no hold. Red is kept for blockers, and each carries the word "Blocker" or "Check", not only a color. Each warning is said once: the hold is no longer repeated in "Where this job stands", which keeps only its buttons.
- **The roof moves into a side panel** beside Needs attention, with the address and "Open roof pins"; a job with no roof picture gets a small "No roof picture yet" panel instead of nothing. On a narrow screen the panel drops below the production information.
- **Look**: warm off-white page and cards, slate tab bar, deep blue main buttons and links, lighter cards on a darker page in dark mode, and a clear focus ring for keyboard use in both. Only this page changes.
- No migration and no new rules: everything shown comes from what Topside already works out (`core/job_status.py`, `core/deliveries.py`, `core/phases.py`). Code: `core/job_page.py` (new), `core/job_status.py` (the handoff's next work and materials rules as their own functions), `core/job_overview_views.py`, `core/templates/core/job_overview.html`. Tests: `core/tests/test_job_page.py` (new); `test_deliveries.py` and `test_job_status.py` updated for the new wording.


## r375 - The customer page gets the same treatment, and both pages follow the brand color

- **Customer page, top to bottom:** the name with phone, email, texting agreement and source as before; **At a glance** (open jobs with links to each, who works with them (each open job's project manager and estimator), the next visit, the balance due with how many invoices are overdue plus sold and collected, and the last message or call); the **section tabs** (Overview, Details, Jobs, Properties, Invoices, Schedule, Notes, Messages, with counts); then **Needs attention**: overdue invoices counted once with each listed and "See invoices", or a balance not yet due as a check; and each open job that the job page would flag (its hold, too long in a stage, overdue tasks, material and timeline problems), with "Open job". Jobs now come before Properties.
- The money tiles became the At a glance line, and the separate "outstanding" banner became the balance item under Needs attention. Who sees what is unchanged: invoice links and the Invoices tab only for people who may see invoices, Details only for people who may edit the contact, material problems only for people who may see materials.
- **Both the job page (r374) and the customer page now use the company's brand color** for main buttons, links and focus, in a deeper shade (with a lighter one in dark mode), instead of a fixed blue. With the Blue or Navy brand color they are deep blue as designed; with another brand color they follow it. The branding test now checks the job page too.
- No migration. Code: `core/customer_glance.py` (new), `core/views.py` (`customer_page`), `core/customers.py` (the project manager loaded with each job), `core/templates/core/customer_page.html`, `core/templates/core/job_overview.html`. Tests: `core/tests/test_customer_glance.py` (new); `test_customers_search.py` and `test_branding.py` updated.


## r376 - The dashboard gets the same treatment, and the three pages share one look

- **Dashboard, top to bottom:** the greeting and date with the time-period switch, and the create buttons (My day, + New customer, + New job, Schedule estimate visit, with one main button); **Today at a glance** (visits today and in the next 7 days, whether every visit in the next 2 weeks has a crew, open jobs with how many are stuck, what is overdue and owed, and who is on the clock), each part only for people who could already see it; the **section tabs** (Overview, Right now, Results, Money, Activity, then Schedule, Visit list, Pipeline, Customers and All records, which open those pages); then **Needs attention**, each item now tagged Blocker or Check with its own Open button and the names under it. The same items, counts, order and "Show all" as before.
- The today and next-7-days counts and the "nobody assigned" link moved from under Today's visits up into Today at a glance (said once).
- **One shared stylesheet** (`core/_warm_theme.html`) now holds the look the job page, customer page and dashboard share: the warm surfaces, the brand color's deep shade for main buttons and links, the slate tabs, the summary strip and the Needs attention list. Each page keeps only its own layout.
- No migration and no new rules. Code: `core/templates/core/_warm_theme.html` (new), `core/templates/core/_dashboard_need.html` (new), `core/templates/core/dashboard.html`, `core/templates/core/job_overview.html`, `core/templates/core/customer_page.html`. Tests: `core/tests/test_dashboard_look.py` (new); `test_customers_search.py` and `test_branding.py` updated.


## r377 - Prospects carry a business and the person to ask for, and lead lists import the way sales keeps them

- **Prospects now work like customers for businesses.** Name is the business (for example A Lot by Marriott), and the new **Contact person** and **Title** say who you deal with. Emails to the lead say Hi and the contact person's first name. The contact person carries over when the prospect becomes a customer.
- **Three new fields to rate a lead: Type** (as your list words it: Direct customer, General contractor...), **Value** and **Priority** (High, Medium or Low). The Prospects list can filter by all three and shows Priority and the contact person. The call queue card says "Ask for Ben Temple, Estimating Coordinator", plus the type, priority and value.
- **Import leads recognises a business list laid out like Joel's.** Opportunity, Company or Business name go into the business name; Contact into Contact person; Title, Type, Value and Priority into their own fields; Addressee into Address; Rep into the person it is assigned to. Type used to be read as "Looking for"; it is now the customer type.
- **A Rep column finds the salesperson** by full name, first name or initials ("JJ"), as long as only one active person fits.
- Values like "High value", "hot" or "med" are read as High, Medium or Low. Anything worded another way (for example "Big job") is kept as a line in the notes instead of being lost.
- A list with a Company column and separate First and Last name columns keeps the company as the name and the person as the contact person.
- Migration 0172 (Prospect `contact_person`, `contact_title`, `customer_type`, `deal_value`, `priority`). Code: `core/models.py`, `core/lead_import.py`, `core/lead_import_views.py`, `core/lead_sequence.py`, `core/admin.py`, `core/templates/core/lead_import.html`, `core/templates/core/call_queue.html`. Tests: `core/tests/test_lead_import_business.py` (new).


## r378 - A warmer, quieter look across the app

- **The sidebar, the top bar and its search box are warm now**, matching the job page, customer page and dashboard. It is one setting: the app's grays (Unfold's base palette, `config/settings.py`) are warm instead of cool, at the same lightness steps, so text contrast is unchanged. Every page picks it up; dark mode becomes a warm charcoal with cards a step lighter than the page.
- **The section tabs follow the theme.** They are an underline on the page (the current tab in the brand color) instead of a dark bar in both themes.
- **A more streamlined look on the job page, customer page and dashboard:** the title, name or greeting sits directly on the page instead of in a box; cards are white-warm with hairline borders; the summary has quiet labels and no dividers; Needs attention rows are separated by hairlines, each tagged with a small colored dot and the word Blocker or Check; buttons are quieter, with the main one in the brand color; the dashboard's period switch and result tiles are lighter.
- No migration and no new rules. Code: `config/settings.py` (`UNFOLD["COLORS"]["base"]`), `templates/unfold/helpers/header.html`, `core/static/core/admin_fixes.css`, `core/templates/core/_warm_theme.html`, and the three page templates.


## r379 - One design system for the whole app, and refined type

- **A design system that loads on every page** (`core/static/core/design.css`): the colors (built on the warm grays and the company's brand color), a type scale, a 4px spacing grid, corner and shadow sizes, and the shared pieces: buttons, cards, section tabs, the summary strip, status flags, Blocker/Check tags and the Needs attention list. New and reworked pages use these (`--ds-*` tokens and `.ds-*` classes) instead of defining their own; the job page, customer page and dashboard already do. The other pages move over in batches, most-used first.
- **Refined typography everywhere**: Inter (already part of the app, nothing downloaded) with its softer alternates switched on (a single-storey "a" and open digits), smoother rendering, tighter page titles, and numbers that line up in every table, total and count.
- The three redesigned pages now take their look from the design system; `core/_warm_theme.html` only points each page's older color names at it.
- No migration and no new rules. Code: `core/static/core/design.css` (new), `config/settings.py` (`UNFOLD["STYLES"]`), `core/templates/core/_warm_theme.html`. Tests: `core/tests/test_dashboard_look.py`.


## r380 - A calmer sidebar

- **The sidebar is on the design system**: group names are quiet small capitals instead of bold headings; icons are thinner and in the muted color; hovering is a soft warm wash instead of a color change; the current page is a soft tint in the brand color; and **Create new** is a quiet button with a brand-colored plus instead of a full-width colored bar. Its menu has a soft shadow. The right edge is a hairline.
- Works the same with the full menu and the slim one (`CRM_MENU=slim`, what the live site uses), in light and dark, and keyboard focus shows clearly.
- Only styling: no menu entries, permissions or links changed. Code: `core/static/core/design.css` (the sidebar section). Tests: `core/tests/test_dashboard_look.py`.


## r381 - Record lists and edit forms on the design system

- **Record lists** (Jobs, Customers, Invoices and every other list): the table is a warm card; column names are quiet small capitals on a soft band; rows are separated by hairlines, highlight softly under the pointer, and **stay on one line**, so the list is even and easy to scan (a wide list scrolls sideways inside its card); the search box is a quiet field.
- **Edit forms**: each section is a quiet card with a small-caps name over a hairline instead of a grey bar; fields have warm hairline borders and a brand-colored focus ring; help text is in the muted color; the form's own tabs (General, Schedule entries, Estimates ...) are the same underline as the section tabs on the job, customer and dashboard pages; and the save bar is a frosted warm strip.
- **Fixed: the edit form's tab row pushed the page wider than the window** (by about 14px on the job form at desktop width), so the whole page scrolled sideways. The tab row now scrolls on its own when there are more tabs than fit.
- Only styling: no columns, fields, filters, permissions or saving changed. Code: `core/static/core/design.css` (the lists and forms sections). Tests: `core/tests/test_dashboard_look.py`.


## r382 - The shared tab strip and the first five custom pages on the design system

- **The tab strip that 44 pages share** (Pipeline / All jobs / Stuck and waiting ..., shown with the slim menu) is the same quiet underline as the section tabs elsewhere, marked in the brand color's deep shade.
- **Pipeline, Schedule, My day, Who owes you (unpaid invoices) and Estimate follow-ups** now take their colors from the design system: warm surfaces and lines instead of cool grays, the brand color's deep shade for main buttons and the schedule's "today" column, the same red and amber for warnings, in light and dark. Their titles and buttons match the rest of the app. My day keeps its large buttons (they are big on purpose, for phones and gloves).
- Done without rewriting the pages: each page already named its colors the same way (`--line`, `--muted`, `--text`, `--bg`, `--accent` ...), so the design system points those names at its own. Job-type and visit-kind colors (retail green, install blue ...) are data and are unchanged.
- Only styling. Code: `core/static/core/design.css` (the tab strip and batch 1 sections). Tests: `core/tests/test_dashboard_look.py`.


## r383 - The live server runs two workers, and render.yaml matches the plan you pay for

- **Two web workers instead of one** (`--workers 2 --threads 4`): up to 8 page loads at once instead of 4. More importantly, one slow job (a big import, a long report, a QuickBooks sync) no longer makes everyone else wait. Fits easily in the 2 GB the web service now has.
- **render.yaml now says 1 CPU / 2 GB** (`plan: 1c-2gb`), the size the service was raised to in the Render dashboard. Before, it still said the old 0.5 CPU / 512 MB, which a Blueprint sync could have set back.
- **Made safe for two workers.** A worker is a separate process, so anything kept in one worker's memory is invisible to the other:
  - **The automatic daily backup** is claimed with a small file in the backups folder, so two workers never make it at the same moment. A claim left by a worker stopped mid-backup expires after 3 hours.
  - **Setup > Map locations** keeps its progress in a small shared file. The progress page is right whichever worker answers, and Start on the other worker no longer begins a second run.
  - The writing helper's per-person question limit and the hourly error-email limit are still counted per worker. At worst a person gets twice the question limit, or one error is emailed twice; both are harmless.
- The database plan in render.yaml is unchanged (0.1 CPU / 256 MB). If it was upgraded in the dashboard too, render.yaml should be updated to match.
- No migration. Code: `render.yaml`, `core/backup.py`, `core/map_locations.py`, `core/assistant.py` (comment). Tests: `core/tests/test_two_workers.py` (new); `test_reminders_places.py` updated.


## r384 - render.yaml lists the database at its real size

- **The database is listed as 0.5 CPU / 1 GB** (`plan: 0.5c-1gb`), the size it was raised to in the Render dashboard. Before, render.yaml still said 0.1 CPU / 256 MB, which a Blueprint sync could have set back. Both plans in render.yaml now match the dashboard.
- Also on main since r383: the r380–r382 design work (pull request #1). Its merge fixed a customer-search test that could fail when a job number, built from the database id, happened to contain the digits it searched for.
- No migration. Code: `render.yaml`. Tests: `core/tests/test_customers_search.py` (in the merge).


## r385 - Topside 2.0, step 1: the new look and the dashboard

The first step of the approved Topside 2.0 design (the mockups shown to leadership): sleeker, cooler and higher-contrast, on every page at once, with the dashboard rebuilt in the new layout. The job page and My day follow in later steps.

- **Cool neutral grays instead of warm ones** (Unfold's base palette in `config/settings.py`). Pages sit on a cool light gray under crisp white cards; dark mode is graphite. The lightness steps are unchanged, so text contrast is the same as before.
- **A dark graphite sidebar**, in both light and dark mode: quiet small-caps group names, thin icons, the current page as a lighter row in white, and Create new in the company's brand color. The text on it is about 12:1 against the background (6:1 for the group names).
- **Softer, larger corners** (14 px on cards, 10 px on buttons), tighter headings and a slightly deeper shadow when a menu lifts.
- **The dashboard in the new layout**:
  - The greeting on the left, with the New buttons and the time period on the right.
  - The summary as a row of stat tiles (two to a row on a phone).
  - Needs attention and today's visits side by side with Weather watch (now a dark card) and the pipeline. These used to sit further down under "Right now", and that tab still jumps there.
  - Thinner, rounder bars.
  - Everything a login could see before is still there, in the same order below the fold.
- No migration. Code: `config/settings.py`, `core/static/core/design.css`, `core/templates/core/dashboard.html`. Tests: `core/tests/test_dashboard_look.py` (the sidebar test follows the new rules; new TopsideTwo tests).


## r386 - Topside 2.0, step 2: the job page and the customer page

The job page and customer page in the approved v2 look, to match the dashboard (r385).

- **Job page**
  - The job number, stage and type sit above the job's name, like the mockup.
  - **A progress strip** under the header: one segment per stage that applies to the job, with the current one in the brand color. It names the stage just done, where the job is now (stage *n* of *m*, and for how many days) and what comes next. It replaces the stage meter in "Where this job stands". A lost job shows no strip.
  - **Money moved to the side column as a dark card**, above the roof. It gains a bar for the share collected, and shows only to logins that could see money before.
  - Card titles are now sentence case ("Customer and place", "Schedule"), with more room inside the cards.
- **Customer page**
  - A round badge with the customer's initials beside the name.
  - "At a glance" is now a row of tiles.
  - White cards with sentence-case titles, without the gray title band.
- No migration. Code: `core/job_status.py` (`stage_steps`), `core/job_overview_views.py` (share collected), `core/views.py` (initials), `core/templates/core/job_overview.html`, `core/templates/core/customer_page.html`. Tests: `core/tests/test_v2_pages.py` (new).


## r387 - Topside 2.0, step 3: My day and the everyday screens

- **My day** (the crew's phone page) in the approved look:
  - **The clock is a dark card at the top**, like the mockup. When you're clocked in, "Clocked in" shows in green with a green dot, and the running time is in large white type. The job picker and the Shop / Travel / Training buttons are dark to match.
  - **Visit cards** are white with larger corners. Each shows the visit kind with its colored dot and the customer's name in larger type.
  - **The heads-up note** is amber.
  - Buttons keep their large phone sizes, for gloves and bright sun.
- **Pipeline, Schedule, Who owes you and Estimate follow-ups** have the same larger corners and soft shadows as the dashboard. Pipeline cards lift when you point at them.
- No migration. Code: `core/static/core/design.css`, `core/templates/core/my_day.html`. Tests: `core/tests/test_v2_pages.py`.


## r388 - An easier scheduling menu

- **Sidebar: the "Schedule & deliveries" group is now "Scheduling".** It never held deliveries (they moved under Materials in r195).
  - New **Book a visit** link, right under Schedule. It opens the visit form for any job. Shown only to people who may add visits.
  - **Crew days** moved here from Home, next to the other crew pages.
  - The order is the board and Book a visit first, then the lists people use every day, then Weather watch, On call and Reminder texts.
  - The Schedule hub has a Book a visit card too, so the slimmer menu (CRM_MENU=slim) reaches it.
- **The Schedule page's toolbar is simpler:**
  - A **+ Add visit** button comes first. After saving, it returns to the board you were on. Shown only to people who may add visits.
  - **1 week / 2 weeks** and **People / Crews** are now in one **Options** menu. Its button shows the current choice, for example "1 week · People".
  - The how-to line under the colors is easier to see, and it only mentions what you are allowed to do (booking, dragging).
- No migration. Code: `config/settings.py`, `core/roles.py` (`can_add_visit`), `core/hubs.py`, `core/views.py`, `core/templates/core/schedule_board.html`. Tests: `core/tests/test_scheduling_menu.py` (new); `test_sidebar.py` and `test_r195.py` updated for the new group name.


## r389 - Topside 2.0, step 4: the forms

- **Every record edit form** (contacts, visits, crews, employees and the rest) in the approved look:
  - **A page title**, like every other page: the kind of record above it (a link back to its list), then "Add contact" on a new record or the record's own name on an existing one. Pop-up windows and the forms drawn as paper documents (estimates, invoices, orders, contracts) keep their own heading.
  - **Each section is a white card** with a plain title in sentence case, like the job page's cards. Solid hairlines between fields instead of dashes.
  - **The pickers match**: the search boxes for choosing a job or a customer, the two-list "Available / Chosen" picker, and the inline tables (Work items, Payments ...).
  - **Save** is in the brand color; the other buttons stay quiet.
- **About 80 custom pages with forms** (settings, imports and clean-up tools, QuickBooks, accounting, leads, marketing, two-step sign-in ...) now take their colors from the design system, in both themes. Their main buttons use the brand color instead of the old hard-coded blue or purple, and their page titles match the rest of the app.
- Checkboxes and radio buttons are in the brand color on every form.
- Nothing about what a form asks for, or how it saves, has changed. No migration. Code: `templates/admin/change_form.html` (new), `core/static/core/design.css`, `core/templates/core/order_new.html` (a class name), the marketing pages, `text_thread.html`, `_invoice_list_top.html`, `_job_invoice_add.html`. Tests: `core/tests/test_v2_forms.py` (new; it also fails if a new form page names its own colors without joining the bridge).


## r390 - Save and Delete go back to where you were

- **After saving a record, you go back to the page you opened it from**, not to that record's list. For example, editing a visit from a job page and pressing Save returns to that job page. Before, it went to the list of all visits ("Records").
  - The form remembers that page while you work: through a form with a mistake in it, through "Save and continue editing" and "Save and add another", and through the Delete page.
  - **Delete** goes back to that page too, unless it was a page of the record just deleted.
  - **Booked from a "pick a job" page** (Customer page > Schedule a visit for a customer with several jobs): Save goes to the visit's job.
  - **When there is no page to go back to** (a bookmark, a new tab, or the last page was another site), it is the list, as before.
- **Records with their own rule keep it:** a job and an estimate go to the job's page, a contact to its customer page, a visit booked from the Schedule board back to the board, and Branding stays on its own form.
- Only pages of this app are ever followed, never another site, the form itself or the sign-in page.
- No migration. Code: `core/return_to.py` (new), `core/admin.py` (the shared base for every record screen), `templates/admin/change_form.html`, `templates/admin/submit_line.html`, `core/templatetags/return_to_tags.py` (new). Tests: `core/tests/test_return_to.py` (new).


## r391 - Topside 2.0, step 5: the remaining pages

- **Every record list** (Schedule entries, Contacts, Crews and the rest) now has a page title, like every other page, and a labeled **+ Add ...** button beside it for people who may add one. Before, the only way to add was the small "+" in the top bar. Invoices keeps its own "+ Add an invoice" button, which picks the job first, so it doesn't get a second one.
- **About 35 more pages take their colors from the design system**, in both themes. These are the pages without forms that still used their own grays and blues:
  - the hubs, whose tiles now have the dashboard's corners, soft shadow and lift on hover
  - reports and money pages: Sales report, Rep activity, Response times, Margin, Job profit, Trial balance, financial reports, statements
  - Texts, Photos, Payroll hours, Time corrections, Crew days, Field mode, My work, Search, Reminder texts, Review requests, Stuck and waiting, Usage
  - the job's Inspection, Change order, Gantt and estimate parts, the saved-views bar, and the Visit list
  - the day-by-hour and week-by-hour schedules
- Their page titles now match the rest of the app. Data colors (job types, visit kinds, schedule lanes, roof pin kinds) stay as they are.
- **The sign-in page's** boxes take their colors and focus ring from the design system (the old purple ring is gone).
- No migration. Code: `core/static/core/design.css`, `templates/admin/change_list.html` (new), `core/admin.py` (`list_add_button`), `core/templates/core/login.html`, `core/templates/core/texts.html`. Tests: `core/tests/test_v2_remaining.py` (new; it fails if any page brings its own colors without joining the bridge).

## r392 - Cancel on edit forms, wide reports scroll, change who's assigned from a report

From the business development list.

- **Cancel on every edit form.** Edit customer, Edit prospect and every other record form now have a **Cancel** button beside the Save buttons, like the "new ..." forms already did. It goes back to the page the form was opened from (or the list) and saves nothing.
- **Wide reports scroll sideways.** In the Report builder, the results now fit the screen and scroll inside it. The side-to-side scroll bar is always in view instead of below the last row, and it stays visible on Macs and trackpads that normally hide scroll bars. The header row, the first column and the Total row stay in place while you scroll. A one-line note says when a report is wider than the screen.
- **Change who's assigned right in a report.** On Prospects and Tasks reports, the **Assigned to** column is a dropdown. Picking a person saves at once. To change many at a time, tick rows (or **Tick all shown**), pick a person in **Assign ticked rows to** and press **Assign**. Only people who may edit prospects (or tasks) see these. Only active employees are offered, and someone no longer active still shows on their rows.
- **Assign many prospects at once from the Prospects list.** Tick prospects, new or old, and choose the action **Assign to someone...**. Then pick the person; the page lists what's ticked and who has each one now.
- **Fix:** in Tasks, Material orders and Project phases reports, each row's link opened a prospect with the same number. Tasks and orders now open themselves, and phases open their job's timeline.
- No migration. Code: `templates/admin/submit_line.html`, `core/templates/core/report_builder.html`, `core/report_builder.py`, `core/report_views.py` (`report_assign`), `config/urls.py`, `core/admin.py` (`ProspectAdmin.assign_to_someone`), `core/templates/core/prospect_assign.html` (new). Tests: `core/tests/test_cancel_button.py`, `core/tests/test_assigning.py` (new).

## r393 - Several points of contact per customer

From the business development list.

- **A customer can have other points of contact**, each with a name, role, phone, email and a short note. A business might list someone in accounting, the person on site and a maintenance manager. Add them in the new **Other points of contact** section of Edit customer. Role suggests the usual ones (Accounting, On-site contact, Maintenance manager, Property manager, Owner, Office manager, Tenant) but takes anything typed.
- **The customer page** has a **Points of contact** card with call, text and email links for each person, and the header says how many more there are. The card only shows when there's someone listed.
- **The job page** lists them under *Customer and place*, by role, so the crew can see who to call on site.
- **Search** on the Customers list also finds a customer by one of these people's names, phones or emails.
- The customer's own Contact person, phone and email stay the main ones: texts, emails and reminders still go there.
- Migration `0173_contact_people` (new table only). Code: `core/models.py` (`ContactPerson`), `core/admin.py` (`ContactPersonInline`, `RoleInput`), `core/views.py`, `core/job_overview_views.py`, `core/templates/core/customer_page.html`, `core/templates/core/job_overview.html`. Tests: `core/tests/test_contact_people.py` (new).

## r394 - Everyone who works a job, and Job credit

From the business development list.

- **People on this job.** The job page has a new card listing everyone who worked the job and as what:
  - the job's **Estimator** and **Project manager** (still set on the job, marked "set on the job")
  - whoever did the job's **inspections** (marked "did an inspection")
  - anyone added on the card as **Site inspector, Service tech, Estimator, Project manager or Other**, with an optional note ("warranty visit").
  
  People who may change jobs pick a person and role and press **Add**, or take an added person off with **×**. Nobody is listed twice for the same role. The Estimator and Project manager lines moved from *Customer and place* into this card.
- **Reports > Job credit** (also on the Money and reports hub). For jobs sold (or completed) in a period, it shows each person with their job count, how many jobs in each role, and the contract total of those jobs. **Show** lists the jobs themselves. Filter by role or person, or download a CSV with one line per person per job. A job counts once per person however many roles they had, so nobody gets double credit for one job.
- **Report builder:** job reports have a new filter, **Anyone on the job (any role)**: every job a person worked in any role.
- Nothing is copied. Changing a job's Estimator, or an inspection's inspector, changes the card and the report too.
- Migration `0174_job_people` (new table only). Code: `core/models.py` (`JobPerson`), `core/job_team.py` and `core/job_team_views.py` (new), `core/templates/core/job_credit.html` (new), `core/job_overview_views.py`, `core/templates/core/job_overview.html`, `core/report_builder.py` (`anyone` filter, `nocol`/`q` field options), `core/report_views.py`, `core/templates/core/report_builder.html`, `config/urls.py`, `config/settings.py`, `core/hubs.py`. Tests: `core/tests/test_job_team.py` (new); `test_sidebar.py` (133 links), `test_job_people.py` (wording now in the card).

## r395 - Estimators from each job's Rep in QuickBooks

From the business development list.

- **The QuickBooks Desktop link now pulls each customer's and job's Rep**, and QuickBooks' Sales Rep list (initials and who they are). This happens with the customer list on every read-only pull. Nothing is written to QuickBooks.
- **QuickBooks link > Estimators from QuickBooks** (new page, linked from the QuickBooks link page):
  1. **Who is each Rep?** Tie each set of initials to a Topside person. A person with the same name is suggested but not saved until you press Save. Each person can have one set of initials, kept on their employee record as *QuickBooks rep initials*.
  2. **Fill in empty Estimators.** Every job matched to QuickBooks that has no Estimator gets the person behind its Rep. If the job has no Rep of its own, its customer's Rep is used. An Estimator already set is never changed in bulk.
  3. **Different in QuickBooks.** Jobs whose Estimator isn't the person behind their Rep are listed. Leave them, or press **Use ...** on one job at a time.
- Rep initials not tied to anyone are listed with how many jobs they cover. Only confirmed matches from the Match page count. Every change is saved on the job, so it shows in the job's history.
- After deploying, press **Check the connection** on the QuickBooks link page once so the next pull brings in the Reps.
- Migration `0175_qbd_sales_reps` (two new blank fields: `Employee.qb_rep`, `QbdRecord.rep`). Code: `core/qbd.py` (Sales Rep read, Rep kept on customer:job records), `core/qbd_reps.py` (new), `core/qbd_views.py` (`reps_page`), `core/templates/core/qbd_reps.html` (new), `core/templates/core/qbd_link.html`, `config/urls.py`. Tests: `core/tests/test_qbd_reps.py` (new), `core/tests/test_qbd.py` (the full read now includes Sales Reps).

## r396 - Quick fixes from the receptionist's list

First batch of the receptionist's list for the Add job, Add schedule entry and Add contact pages.

- **No more "Save and continue editing"** on any form. Save goes back to where you came from; Cancel and Save and add another stay.
- **Phone numbers format themselves** as you type: 5015550123 becomes 501-555-0123, and a leading 1 is dropped. Works on every phone box. Numbers starting with + and numbers with an extension are left as typed. Numbers already saved change only when someone edits them.
- **Preferred contact now defaults to Call** for new customers. Existing customers keep what they have.
  - Reminder texts: a customer who has agreed to texts now gets automatic reminders whatever their preferred contact. A customer who prefers a call and hasn't agreed still shows on the reminders list with a Send button, as before.
- **Shorter explanations** on the Add contact, Add job and Add schedule entry forms. The long notes under boxes are cut to a few words or removed, along with the two paragraphs at the top of the customer form's Automatic messages and Text messages sections.
- **New-record forms skip boxes with nothing to say yet:** the Housecall Pro ID (customers and jobs), Housecall Pro job number and "rescheduled from" (visits), and the Photos and Job costing lines on a new job. They still show on existing records.
- Migration `0176_r396_shorter_help_call_default` (help text and the new default only; no data changes). Code: `templates/admin/submit_line.html`, `core/static/core/phone_format.js` (new), `config/settings.py`, `core/models.py`, `core/admin.py` (`without_fields`), `core/reminders.py`. Tests: `core/tests/test_r396_quick_fixes.py` (new), `core/tests/test_cancel_button.py`, `core/tests/common.py` (the reminder test customer prefers texts).

## r397 - A simpler Add job: one Job type, and no more Retail

Second batch of the receptionist's list.

- **One Job type.** The job form used to have three type boxes (Job type, Work type, Customer type), with PMP in more than one. It now asks:
  - **Job type** (required): Re-roof, Repair, General construction or PMP.
  - **Customer type** (required, starts on Residential): Residential or Commercial.
  - **Insurance claim** (a switch): turns on the insurance stages and steps.
  - Topside works out the stored type from those three (insurance first, then PMP, then repair, then a commercial customer, then general construction, otherwise a re-roof). It still decides the stages, insurance steps and whether materials are needed, so nothing about how jobs move changes. On an existing job it is only worked out again when one of the three is changed.
- **Retail is gone.** Where the stored type still shows (some reports, report filters, kits and phase templates, a prospect's "Looking for"), it reads **Re-roof**. Stages that are for everything except insurance say "Not insurance". General construction is a new stored type of its own.
- **The job name follows the Job type.** Picking PMP turns "Re-roof 2026.12.04" into "PMP 2026.12.04"; General construction gives "General Construction 2026.12.04". A name someone typed is left alone. Saving fixes it too, in case the page script didn't run.
- **New layout.** Customer and Address come first (relabelled from "Primary contact" and "Site"), then Building, then the job: Job type, Customer type, Insurance claim, name, stage (starts on the first stage), Estimator and Project manager, lead source, heads-up.
  - A new job no longer shows the job number, needs-materials, photos, Housecall Pro ID, the Money section or the tabs along the top. They all show on an existing job.
- **Job type shows what was picked** on the job page, customer page, pipeline cards and the Jobs list ("Re-roof · Insurance"). The Jobs list has an **Insurance claim** filter in place of the old type filter; old saved filters on the stored type still work.
- Finding PMP jobs now also sets the Job type to PMP. The commercial phases chart and the business-name suggestions also count jobs marked Commercial.
- Migration `0177_r396b_one_job_type` (choices and labels only; no data is changed). Code: `core/models.py`, `core/job_class.py` (`job_type_for`, `form_values`), `core/job_names.py` (`follow_type`), `core/admin.py` (job form, `InsuranceJobsFilter`), `core/static/core/job_name.js`, `core/pipeline.py`, `core/phases.py`, `core/lead_score.py`, `core/customer_moves.py`, `core/pmp_scan.py`, job, customer and pipeline templates. Tests: `core/tests/test_r396_job_form.py` (new); wording updates in five older tests.


## r398 - Add schedule entry: who is free, and only what a scheduler needs

Third batch of the receptionist's list.

- **Who is free.** Right under the date and time, the form shows the week around the chosen day:
  - For **estimates and inspections**: each estimator's bookings. For **every other visit**: each crew's and subcontractor's, plus anyone added by name.
  - Cancelled and rained-out visits don't count. A crew's visits also count for each of its members.
  - **Click a day** to move the visit there. **Click a name** to pick them. Arrows move a week at a time.
  - The people picked move to the top, and if the chosen time overlaps something they already have, a warning says what (for example "Sam Reyes already has estimate appointment 9:30 AM-10:30 AM (Dalton)").
  - Nothing is blocked. If it's saved anyway, a message after Save lists the overlaps.
- **People by visit type.** Estimates and inspections show an **Estimator** checklist: people with the Sales role, or who are the Estimator on any job. Other visits show **Crew**, **Or a subcontractor**, and a **More people** checklist (crew leads, laborers, project managers, estimators and anyone in a crew), in place of the side-by-side picker. Switching an estimate to another type, or back, never keeps the other type's choices. The schedule board's + links still fill in the person, crew or sub.
- **No status on a new visit.** It is saved as **Confirmed**, since it was booked with the customer on the phone. Status still shows on an existing visit for rain-outs, cancellations and done.
- **No work items on a new visit.** They are still at the bottom of an existing visit, the only place they can be added, and still show on the job page and on crews' My day.
- "Kind" is now "Visit type", and "Assigned crew" is "Crew".
- No migration. Code: `core/visit_availability.py` (new), `core/visit_availability_views.py` (new, `schedule_availability` at `/app/schedule/availability/`), `core/static/core/visit_form.js` (new), `core/admin.py` (`ScheduleEntryAdminForm`), `config/urls.py`. Tests: `core/tests/test_r398_visit_form.py` (new).

## r399 - Pick how Schedule opens

Fourth batch of the receptionist's list.

- **Each person picks the schedule view the Schedule menu opens:**
  - **Lanes**: the whole week, one lane per person or crew.
  - **Columns**: one day, a column per person, hour by hour.
  - **Week by hour**: one person or crew's week, hour by hour.
- **Asked once.** The first time someone opens Schedule from the menu without having picked, they see the three choices with a small picture of each. After that, the menu goes straight to their view.
- **Change it any time:** on **Getting started** (How Schedule opens), or with **Make this my default** beside the view buttons on any of the three pages. The current one shows "★ Your default".
- Links that name a view (from a job, a visit, the board's own buttons) still open that view.
- The view buttons now use the same names everywhere: Lanes, Columns, Week by hour (they were Board / Lane board, Day by hour / One day, Week by the hour).
- Migration `0178_r399_schedule_view` (one new blank field, `OnboardingProgress.schedule_view`). Code: `core/schedule_pref.py` (new), `core/schedule_pref_views.py` (new; `schedule_home` at `/app/schedule/start/`, `schedule_choose`), `core/templates/core/schedule_choose.html` and `_schedule_default.html` (new), `core/views.py`, `core/onboarding_views.py`, the three schedule templates, `getting_started.html`, `config/settings.py` (the menu link), `config/urls.py`. Tests: `core/tests/test_r399_schedule_view.py` (new); button names in `test_r195.py` and `test_r284.py`.

## r400 - Street view first, the view from above for roofs

Fifth batch of the receptionist's list.

- **Customer page:** each address now shows **street view** first, with a **Street / From above** switch in the corner of the map. The view from above loads only when someone switches to it. Where Google has no street photos, the map starts on From above and says so.
- **Job page:** a **Street view** card sits above the **Roof** card, so both show together. The Roof card keeps the view from above with its pins, and roof pins stay on the view from above.
- **Facing the house.** Topside asks Google's Street View metadata lookup (no charge) where the nearest street photo was taken, and turns the view to face the address. It's saved on the property and only looked up again if the address's position changes. That happens when an address is saved and located, or the first time a page shows it (at most four new ones per customer page, one per job page). A slow or failing lookup never stops a page: the street view still shows, facing north.
- **Needs in Google Cloud:** the same Google Maps key, with the **Maps Embed API** (already used for the view from above) and the **Street View Static API** turned on. Without the Street View Static API, street view still shows, facing north, and lookups pause for an hour after Google says no. Without any key, both are links that open Google Maps in a new tab.
- Migration `0179_r400_street_view` (five new blank fields on Property: where the street photo is, the heading, whether there is one, and the position they were worked out for). Code: `core/streetview.py` (new), `core/customers.py`, `core/job_overview_views.py`, `core/geocoding.py`, `customer_page.html`, `job_overview.html`. Tests: `core/tests/test_r400_street_view.py` (new).

## r401 - Ask customers by text to agree to texts

Last batch of the receptionist's list.

- **One text when a visit is booked.** When someone books a visit on **Add schedule entry** for a customer who hasn't agreed to texts, Topside sends them one text: the visit type, day and time, and "Reply YES to agree... Reply STOP to opt out." The person booking sees a note that it went out.
- **YES is recorded.** A YES (or Y) reply from someone who was asked fills in "Agreed to texts on" on their contact, with "Replied YES to a text" as how they agreed, and sends the usual short confirmation. From then on, appointment reminders go to them automatically.
- **Each customer is asked once.** The contact shows **Asked by text on**. Nobody who replied STOP, is marked **Do not text**, or already agreed is ever asked, and STOP still wins over everything. YES from someone who was never asked changes nothing. Only the booking form sends the ask: imports, the board and other tools never do.
- **Off until you turn it on:** Setup -> Branding -> Appointment reminder texts -> **Ask customers to agree to texts**. It also needs the Twilio number set up.
- Fix: street view no longer pauses its lookups for an hour when Google's answer has no position (only a real refusal pauses).
- Migration `0180_r401_text_consent_ask` (the switch on Branding, and "Asked by text on" on Contact). Code: `core/text_ask.py` (new), `core/texting.py`, `core/admin.py`, `core/models.py`, `core/streetview.py`. Tests: `core/tests/test_r401_text_ask.py` (new), `test_r400_street_view.py`.

## r402 - Time entries under each person on Payroll hours

- **Click a name on Payroll hours** to open that person's time entries for the week underneath their row, sorted by job name (shop, travel, training and office time after the jobs). Each entry shows the day, in and out times, break, hours, whether it is approved, and a warning sign when the punch was far from the job. **Show all entries** opens everyone at once.
- **Approve right there:** **Approve** on one entry, or **Approve all** for the person's finished entries that week. Entries still clocked in can't be approved. **Edit** opens the time entry. Approving needs permission to change time entries; everyone else just sees the list. The Time entries page is unchanged and still works as before.
- **New Job + travel column:** time on jobs plus travel, for each person and in the All row. Columns now read Job, Travel, Job + travel, Shop, Training, Office. The CSV keeps its existing columns in the same order and adds **Job + travel** at the end, so anything that reads it keeps working.
- Fix: street view pauses its lookups for an hour only when Google refuses or says the key is over its limit, not after any other odd answer. Its tests now start with no pause left over from other tests.
- No migration. Code: `core/payroll_hours.py`, `core/payroll_views.py`, `config/urls.py`, `payroll_hours.html`, `core/streetview.py`. Tests: `core/tests/test_r402_payroll_entries.py` (new), `test_r400_street_view.py`.

## r403 - Job page property card, and a compact Add contact

- **Job page:** street view and the roof now sit **side by side in one "The property" card** in the wide column, under Where this job stands, instead of stacked in the narrow column under Money. Both pictures are the same size; with only one of them, it takes half the width. The narrow column now holds just Money. A login that can't see money gets the full width.
- **Add contact is compact:** the customer's details sit two to a row (Name and Contact person, Phone and Email, Preferred contact and Source). **Properties come right under them**, with an empty address row ready to fill in, then Other points of contact, then the message settings last. Notes boxes on those rows are one line tall. Map position (latitude and longitude) is left off a new customer's address row because it fills in by itself; the edit form still has it. The edit form uses the same order.
- On narrow screens the fields stack one per row as before. No migration. Code: `core/admin.py`, `templates/admin/core/contact/change_form.html` (new), `job_overview.html`. Tests: `core/tests/test_r403_layout.py` (new).

## r404 - Compact Add prospect and Add job

- **Add prospect** now sits two to a row like Add contact: Name and Source, Contact person and Title, Phone and Email, Looking for and Type, Value and Priority, then Status and Assigned to. City, State and Zip code share one row. The Notes box is a few lines tall (drag its corner to grow it). On/off switches (Do not email, Stop the automatic emails, the three Vetting checks) keep a row each, so their explanations stay readable.
- **Add job** now fits on one screen: Customer and Address side by side, then Customer type with Insurance claim, Stage with Lead source, and Estimator with Project manager. On an existing job, the Job name sits beside the Job number.
- The side-by-side layout is now one shared style for the contact, prospect and job forms (`core/static/core/design.css`), instead of living on the contact form alone. On narrow screens the fields stack as before.
- No migration. Code: `core/admin.py`, `core/static/core/design.css`, `templates/admin/core/contact/change_form.html`. Tests: `core/tests/test_r404_compact_forms.py` (new), `test_r403_layout.py`.

## r405 - Emergency tarp jobs and visits

- **New Job type: Emergency tarp** on Add job (beside Re-roof, Repair, General construction and PMP). A new emergency job is **$500** unless someone types a different total, needs no materials order, and is named "Emergency tarp 2026.12.07". It follows the Repair stages (or the insurance ones when Insurance claim is ticked).
- **New visit type: Emergency tarp** on Add schedule entry. Booking one starts on **today, from the next half hour, for 2 hours** (or the day and time clicked on the schedule). A job page for an emergency job books this kind of visit with its "+ Add a visit" button.
- **It goes on top of the crew's day, no question.** An emergency tarp never counts as a double-booking, either way: no overlap warning, no warning sign on the schedule. After saving, a note lists the crew's other visits that day it lands ahead of.
- **Shown first and in dark red:** first in the crew's day on the Schedule lanes and first on the crew's My day; dark red, outlined, on every schedule view and in the colour key.
- **Quick to book:** a **+ Emergency tarp** button beside + Add visit on the Schedule, and "Emergency tarp" in the menu when clicking an empty spot on the Lanes, Columns and Week by hour views. An emergency with no crew on it shows under "Nobody on the work" like other crew visits.
- Migration `0181_r405_emergency_tarp` (the new choice on Job type and Visit type; nothing to fill in). Code: `core/models.py`, `core/job_class.py`, `core/job_names.py`, `core/admin.py`, `core/schedule.py`, `core/visit_availability.py`, `core/myday.py`, `core/job_people.py`, `core/job_overview_views.py`, `core/marketing.py`, `job_name.js`, the schedule templates. Tests: `core/tests/test_r405_emergency.py` (new).

## r406 - On call chip in color

- The **On call** chip at the top of the schedule page is now blue (dark blue on pale blue, or light blue in dark mode), so it stands out from the background and from the amber and red warnings.

## r407 - Readable account menu in the sidebar

- The menu that opens from your name at the bottom of the sidebar (Light / Dark / System, Change password, Log out) is now dark like the rest of the sidebar, in both themes. Before, light mode showed pale grey text on white. The theme in use is highlighted, Log out stays red, and the name row gets a soft dark highlight on hover instead of light grey (`core/static/core/design.css`).

## r408 - PMP visit type

- **New visit type: PMP** (preventive maintenance) on Add schedule entry, after Punch list. It has its own green color on the schedule board, the day and week views, My day and the visit list, and shows in the board's color key.
- A PMP job's "+ Add a visit" button books a PMP visit.
- Like other roof work, a PMP visit is affected when you call a rain day, and a job with a PMP visit nobody is assigned to is flagged.
- Files: `core/models.py` (migration 0182), `core/schedule.py`, `core/job_people.py`, `core/job_overview_views.py`, the schedule templates. Tests: `core/tests/test_r408_pmp_visit.py` (new).

## r409 - Check customer names against QuickBooks

- **QuickBooks link > Check customer names against QuickBooks** (also linked from Customers > Review business names). QuickBooks has the right names, so this lists Topside customers whose name differs from the customer they are in QuickBooks, such as a contact person ("Dee Smith") where QuickBooks has the business ("Willow Creek Apartments").
- Customers are paired by a link made on the Match page, or by a phone number, email, street address or contact person that only one QuickBooks customer has (a QuickBooks job's address counts as its customer's). A detail several QuickBooks customers share, like a property manager's office phone, is not used, and a customer whose details point at two QuickBooks customers is left out as unsure.
- Tick the customers to rename and press **Use the QuickBooks names**. Rows found by a link, phone, email or address start ticked; ones found only by the contact person's name start unticked, to check first. "Hayes, Pat" in QuickBooks becomes "Pat Hayes" in Topside. When QuickBooks has a business, the old name moves to Contact person (if that is empty), so texts still greet the person. A name another Topside customer already has, or one QuickBooks customer two Topside customers point at, is shown but not renamed: that is likely a duplicate to merge first.
- **Keep Topside's name** takes a customer off the list; it comes back only if the name in QuickBooks changes. Every rename goes in the change history. Nothing is changed in QuickBooks.
- **After this deploys, press "Check the connection" on the QuickBooks link page once** and let the Web Connector run: the customer list now brings each customer's and job's phones, emails, contact and addresses (earlier pulls kept names only). Until then only customers linked on the Match page can be checked, and the page says so.
- Migration `0183_r409_qb_name_check` (new empty fields; no data is changed). Code: `core/qb_name_check.py` (new), `core/qbd.py` (keeps the extra details), `core/qbd_views.py`, `core/templates/core/qbd_names.html` (new), the QuickBooks link and business names pages. Tests: `core/tests/test_r409_qb_names.py` (new).

## r410 - Fix: "Use the QuickBooks names" answered Bad Request

- On a full list, pressing **Use the QuickBooks names for the ticked customers** (QuickBooks link > Check customer names against QuickBooks) answered **Bad Request (400)**. Each row sent three hidden fields besides its tick box, so a page of 300 rows sent about 1,200 fields, over Django's limit of 1,000 per form. Now each tick box carries the customer and a short fingerprint of the names it showed, and nothing else is sent per row: at most about 300 fields.
- Still safe the same way: a customer is renamed only if the list still shows the same names for them when the button is pressed. **Keep Topside's name** uses the QuickBooks name the list shows at that moment.
- Code: `core/qb_name_check.py` (`tick_value`, `apply_ticked`), `core/qbd_views.py`, `core/templates/core/qbd_names.html`. Tests: `core/tests/test_r409_qb_names.py` (a full 300-row page posted as a browser would).
