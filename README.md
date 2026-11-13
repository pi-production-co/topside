# Topside

In-house job management for a roofing company: Django + admin first, custom screens later.

## Run it

```bash
pip install django
python manage.py migrate
python manage.py seed_stages        # default pipeline stages (safe to re-run)
python manage.py createsuperuser
python manage.py runserver          # http://127.0.0.1:8000/app/
```

SQLite is used on your own computer. On the web host the app uses PostgreSQL: it switches
automatically when the `DATABASE_URL` environment variable is set (see `render.yaml`).
`manage.py backup_db --portable` makes a backup that loads into either database
(`manage.py restore_db FILE`), which is how the data moves from SQLite to Postgres.

## Photo storage (Cloudflare R2)

By default, photos and uploaded files are saved in the `media` folder (on the web host, the persistent disk).
Set these four environment variables on the host and they go to a private Cloudflare R2 bucket instead:

| Name | Value |
|---|---|
| `R2_ACCOUNT_ID` | the long ID in your R2 address (`<id>.r2.cloudflarestorage.com`) |
| `R2_ACCESS_KEY_ID` | from the R2 API token |
| `R2_SECRET_ACCESS_KEY` | from the R2 API token (shown once) |
| `R2_BUCKET` | the bucket's name |

The bucket stays private. People open pictures through the CRM, which checks their login and then sends the browser a
link that stops working after 15 minutes. If only some of the four are set, the CRM keeps using the disk and says so
on the Backups page.

Setup > Backups has a **Photo & file storage** card (owner only): *Test the connection*, *Copy older files to the bucket*
(files saved before the switch; they keep opening from the disk in the meantime) and *Free up the disk*. The same
things from a command line: `python manage.py copy_media_to_cloud [--test] [--remove-local]`.

Backups hold the database. When R2 is on, the pictures live in the bucket (Cloudflare keeps it durable), not in the backup zips.

## Printed and emailed estimates

Open an estimate (from the job's Estimates tab) and press **Print or email this estimate**.
The page is the customer's copy: your logo, phone, license number, the line items, tax, total, any notes you typed on the
estimate, and your terms. Cost and margin are never shown. If a job has Good / Better / Best estimates of the same version
they print together on one page with an "Option chosen" line; **Show only this option** prints just one.
**Print / save as PDF** uses the browser's print dialog.

Your contact details, how long an estimate is valid, and the terms printed at the bottom live in Setup > Branding
under "On printed and emailed estimates".

**Email to customer** sends the same page as a branded email, adds a note to the job's communications and marks a Draft
estimate as Sent. It needs a mail account. Set these on the host (Render: Environment tab), then redeploy:

| Name | Value |
|---|---|
| `CRM_SMTP_HOST` | the mail server, e.g. `smtp.gmail.com` |
| `CRM_SMTP_USER` | the mail account's address |
| `CRM_SMTP_PASSWORD` | its password (for Gmail: an App Password, not the normal one) |
| `CRM_SMTP_PORT` | optional, default `587` |
| `CRM_EMAIL_FROM` | optional, the address customers see; default is the user above |

Until those are set the button explains that email isn't set up, and offers to open a draft in your own email program.

## Design rules baked into the models

- **Money is integer cents.** No floats anywhere.
- **Snapshot, don't reference, rates and costs.** `TimeEntry.hourly_rate_cents`,
  `EstimateLine.unit_cost_cents`, `MaterialOrderLine.unit_cost_cents` are copied at
  creation so a raise or price-book change never rewrites old job costs.
- **No stored balances.** `Invoice.balance_cents` is total minus payments, computed.
- **Job = project, ScheduleEntry = visit.** Multi-day, multi-crew work is several entries.
- **Stage history is append-only** (`JobStageHistory`), written by the admin on every change.
- **Stages are data**, editable in the admin (`StageDefinition`), and track-aware
  (insurance-only stages don't apply to retail jobs).
- **Insurance is its own table** (`InsuranceClaim` + dated `ClaimAmount` rows) so supplements
  are a history, not an overwritten number.
- **Single tenant.** No `company_id`.

## Labor

- **In-house (hourly):** crews clock in through Housecall Pro. `TimeEntry` rows are meant to
  arrive by import (`source="hcp_import"`, `external_id` makes re-imports idempotent). Match
  people via `Employee.hcp_id` and jobs via `Job.hcp_id`. Entries need approval
  (admin action) and job costing flags any that are unapproved.
- **Subs (per square):** `SubWorkOrder` holds agreed vs. final (as-built) squares; payouts and
  chargebacks live in `SubPayment`.

## Fixing hours (time corrections)

A crew member who forgot to clock out (or in) opens **My day**, taps **Fix a time**, and asks for the right
times with a short reason. Nothing changes until the office opens **Crews & labor -> Time corrections** and
presses Approve, which applies the times *and* approves those hours. Rules: own entries only, last 14 days, finish
after start, shift 24 hours or less, nothing in the future, no overlap with their other entries. Pending requests
show up in the dashboard's "Needs attention" card.

## Appointment reminder texts

Texts the customer the day before a visit ("Hi Pat, this is Summit Roofing. A reminder that your tear-off is
scheduled for Thursday, Oct 9 starting around 8:00 AM at 12 Oak St. Reply STOP to opt out.").

1. **Get a Twilio number** (twilio.com). US business texting must be registered ("A2P 10DLC"); approval takes days
   to a couple of weeks, so start early. Until then you can test with Twilio's trial number to your own phone.
2. **In the Render dashboard -> Environment**, add `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM`
   (your number like `+15015550123`, or a Messaging Service id starting `MG`). Nothing is stored in the code.
3. **Customers must have agreed to get texts.** Reminders go to the job's main contact if
   their preferred contact is Text. Tick **Do not text** on a contact to stop them. If a customer replies STOP,
   Twilio blocks further texts and the CRM ticks that box for you the next time it tries.
4. **By hand:** *Schedule -> Reminder texts* lists the next two days and has a Send now button per visit. Works as
   soon as step 2 is done.
5. **Automatically:** in *Setup -> Branding -> Appointment reminder texts* tick the box, pick the hour, and edit the
   wording if you like. Then un-comment the cron block at the bottom of `render.yaml` (it runs
   `python manage.py send_reminders` every hour; it only texts once it is past your hour, and never twice).

Material deliveries are never texted. A visit moved to a new time is reminded again. Every text is kept in the
job's communication history.

## Unpaid invoices, printed invoices, crew day sheets

- **Unpaid invoices** (*Billing -> Unpaid invoices*, also linked from the dashboard's Overdue tile): sent invoices that
  still have a balance, the most overdue first, with how many days late, any part-payments, and **Call**, **Text
  reminder** and **Email reminder** buttons. The two reminder buttons open your own phone or email program with the
  wording already typed, so nothing is sent until you press send (this needs no Twilio). Drafts, voided and paid
  invoices are left out, as are invoices not due for more than a week.
- **Printed invoices**: *Print* beside any invoice (or *Print this invoice* inside it) gives a branded page with the
  lines, tax, payments received and the balance due, stamped PAID / VOID / DRAFT when that applies. Costs are never
  shown. Put how to pay (checks payable to..., late fees) in *Setup -> Branding -> Invoice payment details*.
- **Crew day sheet** (*Schedule -> Crew day sheet*): one printed page per crew (then subcontractors, then anything not
  yet assigned) for a day: times, customer and phone, tap-for-directions address, gate codes and notes. After 2 PM it
  opens on tomorrow. Press *Print all sheets*; no prices are ever shown.

## Heads-up notes and saved views

- **Heads-up** is a short warning on a job ("Call before arriving", "Customer works nights, no early noise"). Type it
  at the top of the job form. It then shows, with a yellow warning mark, on the schedule pop-up and bar tooltip,
  pipeline panel, visit list and its pop-up, the crew's My day card, the printed crew day sheet, the customer's
  page, and as a column in the Jobs list. Property notes (gate codes, dogs) still live on the property; use Heads-up
  for things about *this job*.
- **Saved views**: on the visit list, customers, pipeline, unpaid invoices and the Jobs, Contacts, Properties,
  Invoices, Estimates, Time entries, Claims and Schedule entries lists, set your filters or search, press
  **+ Save this view**, and give it a name. It shows up as a button above the list. Tick *Share with the team* to
  let everyone use it; otherwise it is only yours. The x removes one (shared ones can be removed by their owner or
  the CRM's superuser).

## Job costing

`Job.cost_summary()` returns contract total, collected, materials, in-house labor, sub labor,
total cost, and margin. It is shown read-only on each job in the admin.

## Job profit report

**Sales & money -> Job profit** (`/app/profit/`) lists every finished job with what it brought in, what it cost and what was
left, plus totals and breakdowns by job type and by sales rep. Built for the owner, accounting and executives.

- **Who sees it:** anyone who can view invoices, time entries *and* material orders. By default that is Owner, Office and
  Project manager. Sales, Dispatcher, crew and laborers get "not allowed" and never see the sidebar link.
- **Which jobs:** jobs with a completed date (or a sold date; switch with the first dropdown) inside the chosen period
  (this year by default). Filter by job type, sales rep, or search a job number, customer or address.
- **How cost is worked out:** exactly like the cost summary on the job form: materials on ordered (not draft) material
  orders, in-house labor (hours x the pay rate saved on each time entry, finished entries only), and subcontractor
  payments less chargebacks. A test keeps the two in agreement.
- **Labor is wages only.** Payroll taxes, workers' comp, insurance, truck and overhead are not included, so real margin is lower.
- **Margin %** is added up only over jobs that have a contract total.
- **Flags** under the customer name: *no costs* (margin may be overstated), *unapproved* hours, *no contract total*;
  jobs that lost money show a red margin.
- **Download CSV** gives a spreadsheet for accounting (dollars as plain numbers, with a TOTAL row). **Print view** is a clean
  landscape page marked "Confidential" (use the browser's Print > Save as PDF).

## Import from Housecall Pro

**Setup -> Import from Housecall Pro** (`/app/import/`, owner only) brings customers and job history over from two
Housecall Pro CSV exports (the customer export and the jobs report). It is meant to be run once, but is safe to run again.

1. **Make a backup** first (Setup -> Backups).
2. **Upload both files.** They are read, matched up and cleaned, and a **review page** shows exactly what would be created.
   Nothing is created yet, and the uploaded files themselves are not kept.
3. **Press Import.** It runs in the background (a few minutes) and keeps going if you close the page. If the server restarts
   part way, press **Continue**: nothing already imported is duplicated.

What it does:
- **Jobs imported:** every open job (scheduled, needs scheduling, in progress), and finished jobs only when the amount is above $0.
- **Finished jobs** go in the **Paid** stage, so they stay off the Pipeline (use "Show paid / lost" to see them). Money still owed
  is written in a note on the job; no invoices are created. Imported jobs are left out of the Job profit report because their
  costs are unknown.
- **Open jobs** keep their stage. Ones with a start date still ahead get a 4-hour visit on the Schedule (the length is a guess),
  with people matched by name; names not in your Employees are skipped.
- **Customers** come from the customer export (mobile, email, lead source, address notes). People who only appear on old
  jobs become customers with a name and address only. Jobs are matched to customers by name (any order), using the street
  to tell apart people with the same name; the same street alone never matches a different person.
- **Existing records are never changed.** A customer already in the CRM with the same mobile number is linked, not duplicated.
- Customers with notifications off in Housecall Pro get **Do not text**. "Do Not Service" is written at the top of the address notes.
  Customers tagged "No Review" are not asked for reviews.
- Every imported customer and job keeps its Housecall Pro ID (`hcp_id`), which is how repeat imports skip what is already there.
- Addresses are not placed on the map yet; run `python manage.py geocode_properties` to add them later.

## Insurance claim tracker

**Sales & money -> Insurance claims** (`/app/claims/`) shows every insurance job in one place: what the insurance company
still owes you, and which claims need a call.

- **Numbers per claim:** *Approved (RCV)* is the final RCV if there is one, otherwise the initial RCV plus every supplement.
  *Insurer pays* is RCV minus the customer's deductible. *Received* adds up payments recorded with the method "Insurance
  check" on the job's invoices. *Still to come* is the difference. *Holdback* is the depreciation entry, or RCV minus ACV.
  Denied claims expect nothing. A claim with no amounts shows dashes, and the page warns that the total is too low.
- **Follow-ups:** each claim has a next follow-up day and a reminder of what to ask. The most urgent claims sort first. A claim
  is **gone quiet** after 14 days without contact when nothing is booked for the future.
- **On each card:** *Log a call* (saves what was said as a note on the job, stamps "last talked", and books the next
  follow-up), *Follow-up*, *Add amount*, a status dropdown (new status **Closed (paid)**), and tap-to-call/email for the adjuster.
- **Who:** anyone who can view claims sees the page; changing things needs permission to change claims (and add notes /
  claim amounts for those two buttons). Office and Sales can edit; Project managers can only look.
- **Dashboard:** "Needs attention" shows claims with follow-ups due and claims gone quiet.
- New claim fields (filed on, adjuster email, adjuster visit, follow-up, last contact) are also on the claim form.

## Customer estimate link

On any estimate's print page, **Customer link** gives a private web address the customer opens on their phone: the full
estimate (never cost or margin), a big **Accept estimate** button, **Not for me**, and **Have a question?**.

- **Turning it on:** emailing the estimate from the CRM adds a "View & accept your estimate online" button and turns the link
  on. To share it another way (text, in person), press **Make link live**: a draft estimate becomes *Sent*. **Text it** opens
  your phone's texting app with the link filled in.
- **It's a secret address.** Anyone who has it can open the estimate, so send it only to the customer. **Replace link** makes a
  new address and the old one stops working at once. Search engines are told not to list it.
- **Accepting:** the customer picks an option (Good/Better/Best), types their name and ticks the box. The CRM saves the name,
  time and the total they saw; marks the other options *Declined*; sets the job's contract total (and the sold date);
  files a **Contract** record and a note on the job; and moves a job that is still in an earlier stage to **Contracted**
  (a job already further along is not moved back). The office is emailed (to the company email in Setup -> Branding) and the
  customer gets a short receipt, when email is set up. A mail problem never undoes an acceptance.
- **Declining or asking:** a decline marks every option declined and saves any reason as a job note. A question is saved as an
  incoming message on the job's communications, and emailed to the office. (Limit: 5 questions per job per hour.)
- **Expiry:** after the "Estimates are good for (days)" setting passes, the page says it expired and can't be accepted online
  (set it to 0 for no expiry). Staff can still correct things on the estimate itself.
- **Seeing what happened:** the Customer link panel and the estimate form say "Opened 3 times, last ...", or "Accepted online by ...".
  Your own visits and link-preview robots (email scanners, chat apps) are not counted.
- A typed name is a simple electronic acceptance, not a notarized signature. Have your own paperwork or a lawyer confirm the
  estimate terms you print.
- Migration `0011_estimate_share` adds the link fields (run `python manage.py migrate`; Render does it on deploy).

## Review requests

**Pipeline -> Review requests** helps you ask customers for a Google review after a job is finished.

- **One-time setup:** in Setup -> Branding, section "Review requests", paste your Google review link (in your Google Business
  Profile choose "Ask for reviews" and copy the short link; it must start with https://). You can also change the wording; keep
  `{link}` in it. Until the link is set, the buttons stay off.
- **Who is listed:** jobs with a completed date in the last 60 days (not lost jobs) that haven't been asked or skipped.
  A "Balance" tag warns you when the customer still owes money, so you can decide whether it's a good moment to ask.
- **Asking:** **Text from my phone** records the ask and opens your phone's texting app with the message ready (works with no
  Twilio account). **Open in my email** does the same for email. **Send text now** / **Send email now** send straight from the
  CRM when Twilio / email are set up. Customers who replied STOP are never texted. The same customer can't be asked again for
  14 days. Every ask is saved on the job's messages. **Don't ask** parks a customer you'd rather not bother ("Ask anyway" undoes it).
- **The customer's page:** the message holds a private link to a thank-you page with a big **Leave a review** button (it goes
  to your Google review page) and, equally visible, a **Write to us privately** box. Both are always offered. Google does not
  allow businesses to ask only happy customers for public reviews, so this page never filters who sees the review button.
- **Seeing results:** each asked customer shows *Not opened yet*, *Opened the page*, *Went to your review page* or *Sent private
  feedback*, with totals at the top. Private feedback is shown on the page, saved on the job's messages, and emailed to the
  company email when email is set up. The CRM can't see whether a review was actually posted on Google; it only knows the
  button was pressed.
- Migration `0012_review_requests` adds the new tables and settings (`python manage.py migrate`).

## Sign-in page and phone app name

In **Setup -> Branding**, section "Sign-in page and phone app name":

- **Your logo** (the wide logo, or the icon if you only have that) now appears above the sign-in form, using the dark-mode
  version in dark mode. Set it in the Logos section as before.
- **Sign-in welcome line** replaces "Welcome back to ..." (for example "Crew & office sign-in").
- **Sign-in note** is small print under the form, such as "Forgot your password? Call the office at 555-0100." Nothing secret
  belongs here: anyone can see the sign-in page.
- **Sign-in photo** (optional) shows beside the form on computers and wide tablets, not on phones. Use a wide JPG, PNG or WebP
  of at least 1600 pixels across and under 3 MB.
- To preview the page, open your CRM address in a private/incognito window (when you're signed in, you skip it).
- The "Return to site" link was removed from the sign-in page, since the CRM has no public website.

**Adding the CRM to a phone's home screen.** Open the CRM in the phone's browser, then: iPhone, Share -> *Add to Home Screen*;
Android, the browser menu -> *Add to Home screen* / *Install app*. It then opens full screen like an app. The **App name on
phones** setting (default: the company name) is the label under the icon, and the icon is made from your Icon in Branding
(or the stock roof in your brand color). If you change the name or icon, people already added need to remove and re-add it.
Migration `0013_login_and_app_name` adds the new settings (`python manage.py migrate`).

## Using the boards on a touchscreen

The Pipeline and Schedule boards now work with a finger on a phone or tablet. **Press and hold** a card (or a visit) for
about half a second until it lifts and the phone buzzes, then slide it to its new stage or day and let go. It floats a little
above your finger so you can see where it will land, and the board scrolls on its own when you carry it near an edge of the
screen. A quick **swipe** still scrolls the page, and a quick **tap** still opens the details. Dropping it outside the board
cancels the move, and every move can still be undone from the message at the bottom. Mouse and pen work as before (just drag).

## Match visits to crews

Setup &rarr; Crews &amp; labor &rarr; **Match visits to crews**. When a visit names two or more people who all belong to one of your active crews (members plus lead), this sets the crew on the visit so it shows under the crew.
* **Whole crew** (the people are everyone in the crew): the crew is set and the individual names are cleared.
* **Some of the crew**: the crew is set and the names are kept, so the visit still belongs to just those people.
* **More than one crew fits**: left alone and listed so you can pick.
Choose "Upcoming visits only" (default) or all visits, look at the preview, then press Apply. Safe to run again any time; visits that already have a crew are never touched.

**New visits do this by themselves.** When you add a visit and name two or more people who are all in one crew, it is saved under that crew straight away (whole crew: the names are replaced by the crew; some of the crew: the names stay). Only brand-new visits are touched, never ones you edit later, and a visit that already has a crew or subcontractor, names one person, or fits more than one crew is left alone. Turn it off in Setup &rarr; Branding &rarr; Scheduling ("Show new visits under a crew automatically"). It also applies to visits made by the board's reschedule and rain-out copies.

## Sort employees and subs / Find insurance jobs

After a Housecall Pro import, two cleanup pages (both are safe to skip):
* **Setup &rarr; Crews &amp; labor &rarr; Sort employees and subs.** Housecall Pro makes everyone an employee. Mark each person who is really a subcontractor and type the name you use for them on paperwork. Giving two people the same name merges them into one subcontractor. Their visits are reassigned to the subcontractor, they are taken out of crews, and the employee record is switched off (not deleted, so old hours stay). People with a login and owner/office/dispatcher/sales/PM roles are never offered.
* **Setup &rarr; Find insurance jobs.** Reads the notes on imported jobs for claim, adjuster, insurance, deductible and the names of insurance companies, and lists the likely insurance jobs. Tick the real ones: they become Insurance jobs with a claim on the claim tracker (finished jobs start as Closed). New Housecall Pro imports also mark jobs as insurance when the description says so; run the finder afterward to start their claims. To add an insurance company name the finder should recognise, add it to `CARRIERS` in `core/insurance_scan.py`.

## Choosing who the schedule shows

On the Schedule page, the **Show: everyone** button (next to People / Crews) opens a list of every person (or crew, in Crews view) and subcontractor with a tick box. Tick the ones you want, or use **All**, **None**, **Just me** (when your login is linked to an employee) and each group's **toggle**, then press **Show these**.
* Prev, Next, Today, the 1 or 2 week buttons and returning from adding or editing a visit all keep your choice.
* Your choice is remembered on that device, one for People view and one for Crews view. **Show everyone** (in the "Showing 3 of 18" bar) clears it.
* Visits that need an assignment always stay visible, so nothing unassigned can hide. Double-booking counts only cover the lanes you are showing.
* **Saved views** work here too: pick people, press "Save this view", name it ("Install crews") and share it with the team if you like. It always opens on the current week.

## Days: one job, many days (Housecall Pro segments)

Housecall Pro can only start a time clock on a job, so every extra day of work became a new numbered "segment": 1800-1 is the job and 1800-2, 1800-3 ... are its extra days. In Topside a job has **days** (its visits), and the time clock, photos and notes already hang off a day.
* **Setup &rarr; Merge job segments** (owner only) finds families of imported jobs with the same number base, customer and address, and shows them side by side. Tick the ones to merge: the lowest number stays as the job and takes the whole total (amounts are added), every segment becomes a day labelled with its Housecall Pro number, its notes, photos, hours, invoices and anything else move across filed under that day, and the emptied segment job is removed. Anything that can't move (for example two estimates with the same version) is left where it is and reported. If an extra segment was still open, a finished job is reopened at that stage.
* **Re-importing** the same Housecall Pro files now attaches segments to their job as days instead of making separate jobs, including the $0 "clock-in" days that were left out before. Segments that are still their own jobs wait until you have merged them (the result says how many).
* The **job page** gets a **Days** section (for jobs with two or more visits): Day 1, Day 2 ... each with who worked it, hours, photos and notes. A note added while the job has exactly one visit today goes on that visit; otherwise it is a general note.
* **Work items per day** (r66): see "Work items" below. Money is still one total on the job.

## Demo copy (r51)

A separate copy of Topside with fictional data, for showing it to people without any real customer information.
It is built around the Housecall Pro move: the demo files contain the quirks real exports have, and the importer handles them in front of the audience.

What the fictional files contain: finished and open jobs; a multi-day job (29000410-1, -2, -3: one price, extra days at $0);
an entry slip (29000430-1 and -2 both $4,800, counted once); repeat gutter cleanings that stay their own jobs (29000450);
a twelve-day commercial job; insurance jobs with claim numbers; a subcontractor crew; customers marked Do Not Service, with
notifications off, with a bad email, and tagged No Review; and a few bad rows (no address, a repeated job number).
Names are made up, phones are 501-555-xxxx, emails end in example.com.

Set it up (once):
1. Render > New > Blueprint > this repo > Blueprint file path `render-demo.yaml`. It makes its own web service and database and sets `CRM_DEMO=1`.
   Do not add the real app's R2, email, Twilio or Maps keys to it.
2. In the demo service's Shell: `python manage.py createsuperuser`, then `python manage.py demo_reset --load`.
3. Log in. A DEMO badge shows beside your name. Setup > Import from Housecall Pro shows the finished import result.

To show the import live instead: run `python manage.py demo_reset` (clears), then `python manage.py demo_hcp_files --out demo_files`
and upload `customers.csv` and `jobs.csv` at Setup > Import from Housecall Pro.

`demo_reset` refuses to run unless `CRM_DEMO=1`, so it cannot wipe the real app. Photos on the demo copy are saved on its own server and are not kept.

## Suggested build order

1. **Data in:** enter ~10 real jobs by hand in the admin; fix whatever feels wrong in the model.
2. **HCP time import:** a management command that reads a Housecall Pro time export (needs a
   sample file to get the columns right) into `TimeEntry`.
3. **Dispatch board:** a custom page over `ScheduleEntry` (week view by crew, drag to reschedule,
   conflict highlighting using `ScheduleEntry.conflicts()`).
4. **Pipeline board:** Kanban over `Job.stage`, filtered by job type.
5. **Estimates to PDF**, fed by `MeasurementReport` numbers and the price book.
6. **Photo upload for crews** (mobile-friendly web page writing `JobFile`).
7. **Payments** (Stripe) and **QuickBooks sync**, if needed.
8. **HCP data migration** (customers, properties, open jobs), then run both systems in parallel.

## Deliberately not built

Payroll (export approved hours instead), 1099 filing (export per-sub annual totals),
commission (add a `commission_rules` table once the rules are known; all inputs already exist),
multi-tenancy, customer portal, online booking.

### Repeated amounts on segments (r42, r44)
Housecall Pro sometimes puts the full price on the first two segments of one job. A later segment with exactly the main segment's
amount is counted once. Later segments that match each other are real money (four $179 gutter cleanings) and are all counted.
After a re-import, merged jobs whose total differs from what Housecall Pro's segments add up to are listed on the result page;
tick the ones to set to the Housecall Pro figure. Jobs corrected by hand are listed too (leave them unticked).

### Job numbers (r45)
Setup > Job numbers switches imported jobs from Topside's J00123 to their Housecall Pro number (1800-1, 235365). New imports do this
automatically. A job keeps its J number when the Housecall Pro number is missing, over 20 characters, or already used (a repeated number).
Jobs made in Topside still get J numbers, and an old J number still finds the job in search. Estimate and invoice numbers that include
the job number change with it (235365-1 for estimate version 1).

New jobs (r46): on Setup > Job numbers, type the number the next job should have (the page suggests the highest number in use plus one). New jobs
made in Topside then count up from it, skipping any number already taken. Leave it unset and new jobs get J numbers.

Renumbering (r47, r48): owner and admin logins see a "Change job number" box on the job page. A number another job already has is refused
(the message names that job), and a note on the job records the old and new numbers. The Housecall Pro number stays in the Housecall Pro ID, and a number a job used to have (read from those notes) still finds the job in search.

Repeat services (r49): extra days of a Housecall Pro job are entered at $0, so a later segment with a different price of its own (a repeat
service such as gutter cleaning) stays its own job, both in new imports and on Merge job segments (the page lists them under the family).
A later segment that repeats the main amount is still an extra day counted once. If the main segment is $0 nothing is split off.
There is no time-gap rule, so long commercial jobs with segments months apart still merge. Segments already merged earlier are not split back out.

Split a day out (r50): on a job's Days section, owner and admin logins see "Split into its own job" on each later day that came from a Housecall
Pro segment. The day's visit, notes, photos and hours move to a new job (the Housecall Pro number becomes its job number when free); you may type its price.
Estimates, invoices and payments stay where they are, so check both totals afterwards. A note on each job records the split. The job's own first day cannot be split.

## Landing page (r52)

The bare address (for example app.topsidecrm.com/) shows the company name, logo and a Sign in button that goes to /app/. It shows nothing private. On the demo copy it also says DEMO.

## Job overview (r53)

Opening a job (from the list, search, the schedule, the customer page) now shows a read-only overview: customer and place with tap-to-call, text and
map links, the money (contract, invoiced, collected, still to collect, margin for people allowed to see costs), upcoming and earlier days, and recent
notes and photos. The Edit button opens the full form (`/app/core/job/<id>/change/?edit=1`). Saving returns to the overview; Save and continue
editing stays in the form. Money is hidden from logins that cannot see invoices. Code: `core/job_overview.py`, `core/job_overview_views.py`,
`core/templates/core/job_overview.html`, and the redirect in `JobAdmin.changeform_view`.

## Overview shortcuts and demo invoices (r56)

The shortcut bar on a job's overview now opens the edit form on the matching tab (Days = visits, Estimates, Invoices, Materials, Time, Subs, Notes).
On the demo copy, `demo_reset --load` also adds invoices and payments (`core/demo_seed.py`): finished jobs get a final invoice, paid in full
(one in six half paid), and in-progress jobs with a price get a paid 30% deposit. Real data is never touched; the command refuses unless CRM_DEMO=1.

## Customer page cards (r57)

The five cards at the top of a customer's page are links. Jobs and Sold jump to the Jobs list on the page; Invoiced, Collected and Balance due jump to a new
Invoices list for that customer (each invoice links to its printable page). Logins that cannot see invoices see plain cards and no Invoices list.

## Dashboard cards (r58)

The Results cards and the three Money cards on the main dashboard are links. Sold and Jobs sold open the Jobs list filtered to jobs sold in the period
shown; Jobs completed and New jobs started filter the same way on their dates; New customers opens the customer list filtered on the date added;
Collected opens invoices that received a payment in the period; Owed to you and Overdue open the Unpaid invoices page; Drafts not sent opens draft invoices.
The Jobs, Customers and Invoices lists gained date filters in the side panel for this (Sold, Completed and Created date on jobs, Created on customers,
Payment received on invoices). A card only links to a page the person may open.


## Phone layout, Field mode and pipeline links (r59)
- My day and the Photos page get much larger buttons, fields and text on phone-width screens (under 700px). Desktop is unchanged.
- New **Field mode** page (sidebar: "Field mode", shown to anyone with an employee record, at `/app/field/`): a few giant buttons. Clock in/out (opens My day at the clock), then for each of today's visits Take photos (opens the camera for that visit), Directions and Call customer, and Call the office (the phone number in Branding; hidden if none).
- Dashboard pipeline stage rows now link to the Jobs list filtered to that stage (only for people who can open Jobs).
- No migration.

- Field mode "View as" (r60): anyone who can change the schedule sees Field mode in the sidebar even without an employee record, and can pick a crew member to see their page (look only). Crew only ever see their own.

## Office can delete (r61)
The Office role can now delete customers, jobs, files and notes, estimates, claims, schedule visits, hours, materials, subs and permits/warranties. Invoices, payments and contracts still can only be deleted by the Owner; project managers, sales and dispatchers are unchanged. Migration 0019 adds these to your existing "Role - Office" group once (it does not reset anything else you changed by hand). Office could already see profit and costs.

## Employee and login in one step (r62)
On **Employees > Add**, the Owner sees a "New login" box: tick *Create a login for this person*, optionally type a username (default: the start of their email, or first.last from their name) and a temporary password (blank = a strong one is generated and shown once after saving). The login is created, linked, marked staff and put in the role's group in the same save. Existing employees without a login get the same box on their page. Only people who can add users (the Owner) see it; the old "User" choice is still there for linking an existing login. No migration.

r62 fix: the new-login fields were showing twice on the employee form; they now show once, in the New login box.

## Weather watch (r63)
A 7-day forecast (Open-Meteo, free, no key) flags risky days: 40% chance of rain or more, or wind of 25 mph or more. It shows as:
- a **Weather watch** card on the dashboard (Right now) listing roof visits on those days, each linking to the visit;
- a cloud note on the day headers of the **Schedule** board;
- a badge on visits in the **Visit list**;
- a heads-up banner on **My day** and **Field mode** when today is risky.
It only warns; rain-outs are still done with the umbrella button on the schedule. The forecast place is the middle of your customers' geocoded properties (run `python manage.py geocode_properties` if few have map locations), or set `WEATHER_LAT` and `WEATHER_LON` environment variables on Render. Results are kept 3 hours; if the service is down nothing is shown and nothing breaks. Switch off with `WEATHER_ENABLED=False` in settings. No migration.

## Offline photo queue (r64)
Photos taken with no signal are saved on the phone (browser storage) and upload by themselves when signal returns, even if the page was closed or the phone restarted. They are kept per login, so a shared phone never sends one person's photos as another.
- On the photo page, a photo shows "Saved, waiting" until it uploads; the top line says how many are waiting.
- My day and Field mode show a "photos waiting to upload" bar and send them in the background when signal returns.
- Limits: the photo page must already be open when signal drops (a page can't be opened fresh with no signal); and the browser may clear stored photos if the phone is nearly out of storage. Take the first photo while you still have a bar of signal, then carry on.
No migration.

## Video clips (r65)
On a job's **Photos** page: **Record video** (in the app, up to 60 seconds, at a modest quality so a minute is about 20 MB) and **Add video** (pick one already on the phone, up to 100 MB; MP4, MOV or WEBM). Clips show in a **Videos** section under the photos; tap to play, and Delete works like photos (people with delete permission, or the person who took it within 15 minutes). Videos are kept apart from photos, so they never appear in photo reports, compare or counts.
- Same offline queue as photos: a clip taken with no signal is saved on the phone and uploads by itself later, including from My day and Field mode.
- The thumbnail is a frame grabbed on the phone; if that fails a plain play tile shows.
- Videos are stored as sent (no conversion). iPhones send MP4/MOV, Android usually MP4 or WEBM; all play on a phone and in current browsers. If a phone records at very high quality, the 100 MB limit stops it: use the in-app recorder or a shorter clip.
- Migration 0020 (choice list only; no data changes).

## Work items per day (r66)
Each visit (day) can carry a short list of work: description, optional quantity and unit, and a done tick (for example "Tear off north slope - 14 squares").
- Add them on the visit's own page (Schedule list or board > open the visit > **Work items** at the bottom). Anyone who can change visits can edit them (Owner, Office, Dispatcher, Project manager; Sales can look).
- They show in the job's **Days** section (ticks for done), under upcoming visits on the **job overview**, and as **Work for this visit** on the crew's **My day** (crew can tick them from r67).
- If a visit is rained out and then rescheduled on the board, the work not yet ticked done comes along to the new day.
- No money on items: totals stay on the job. The demo gets sample work items on its visits (`demo_reset --load`).
- Migration 0021 adds the table and gives your existing Office, Dispatcher, PM and Sales groups the matching permissions (nothing else is changed).

## Ticking work items (r67)
- **My day:** each item under "Work for this visit" is a tap-to-tick button. Crew can only tick work on visits they are on; each tick is logged on the visit.
- **Schedule board:** the visit side panel now has a **Work** row. People who can change visits (Owner, Office, Dispatcher, Project manager) can tick; others see it read-only. The visit-list popup shows the list read-only.
- No migration.

## Import from QuickBooks (r68)
Setup > **Import from QuickBooks** (Owner only). Upload a QuickBooks Online / Intuit Enterprise Suite invoice report saved as CSV. It reads the title lines, finds columns by name (invoice number, customer, date, description, product/service, quantity, rate, amount, open balance, job/project), groups lines into invoices, and shows what matched before anything is created. Nothing is sent to QuickBooks.
- **Matching:** by Topside job number found in the invoice number, memo or a job/project column (best); otherwise by customer name when that customer has one job (or one job whose total equals the invoice). Customer-name matches are imported only if you tick the box. Unmatched invoices are listed with the reason and left alone.
- **Creates:** an invoice (marked Sent) with its lines per matched job, remembering the QuickBooks number (`source_ref`), so running it again skips what is already there. If the report has an open balance, the paid part is recorded as one payment (method unknown, marked Check with a note).
- Migration 0022 adds the `source_ref` field. Take a backup first. If your real report uses other column names, tell me the headings and I'll add them to the list in `core/qbo_import.py` (`ALIASES`).

### Purchase orders and bills (r69)
The same page now takes a **Purchase orders and bills** report (pick the kind before uploading). Each PO or bill becomes a material order on the matched job (supplier created by name if new, status Delivered, so its cost counts toward profit and margin), with its lines. Matching works as for invoices: Topside job number in the number, memo or customer/project column, else the billable customer. The QuickBooks number is remembered, so a second upload skips what's already in. Migration 0023 adds that field.

## Map locations (r70)
Setup > **Map locations** (Owner) finds the map position of customer addresses without using a command line: press the button and it works through every property still missing one in the background (free US Census lookup, a short pause between lookups; keep or leave the page, a bar shows progress). Addresses it can't find are listed afterwards. It only fills in missing ones and never overwrites a position set by hand. The weather watch's forecast location is the middle of these positions. The old command `python manage.py geocode_properties` still works. No migration.

## First-sign-in password change (r71)
A login created with Employees > Add > New login (temporary or typed password) is asked to choose its own password the first time it opens the app: every page sends it to the password page until it finishes (sign out always works). Also:
- Users list: tick users and use the action **Ask for a new password at next sign-in**.
- When an owner sets someone else's password on the user's page, that person is asked to change it too.
- Logins that already existed are not affected. Your own account is not asked unless you use the action on it.
Migration 0024 adds the small table that remembers this.

## Simpler adding of people (r72)
- **Employees > Add** now starts with a **Sign-in** box and "This person signs in to the app" is ticked by default: fill in a name and role, leave username/password blank, save, and the employee, the sign-in and the role permissions are all made. Untick it for someone who never signs in. The "link an existing login" dropdown is hidden on the Add page (it is still on the edit page).
- **Users list** has an Employee column (a link to the person, or "No employee" in orange), and the Add user page says most people should be added from Employees instead. Saving a user with no employee shows a reminder.
No migration.

## Field mode: clock buttons and job search (r73)
- **Clock in here:** under each of today's visits, a giant button clocks the person in on that job and visit (the visit is marked started, as on My day). When clocked in, a big red **Clock out** with an unpaid-break picker; it asks for a second tap so a thumb can't do it by accident. A banner shows the running time.
- **Find a job:** a search box (job number, customer name or street; every word must match) lists open jobs with **Clock in** and **Directions**, for work that isn't on today's list. Closed jobs aren't searched, and you must be clocked out to clock in somewhere else. It shows the same open jobs My day's job picker already offers.
- Look-only "View as" shows no buttons. Undo, fixing a time and the full list stay on My day (linked from Field mode). No migration.

## Crew leads see their crew (r74)
A crew lead (the person set as **Lead** on an active crew under Crews) now has **Crew days** in the sidebar, titled **My crew**: the crew's members, who has visits today and who is clocked in, and each person opens as their My day (and Field mode) page, look only. Leads see only the members of crews they lead; a plain crew member still sees only their own day. Managers who can change the schedule still see everyone. The lead sees the members' hours but never their pay. If a lead leads several crews, all members show. No migration, no new permissions.

## Dashboard "Right now" links through (r75)
On the dashboard, "N today" opens the schedule, "N in the next 7 days" opens the upcoming visit list, the customer in each of today's visits opens the job, "estimates waiting" opens the sent estimates, and the "On the clock" rows open the job (with an "open time entries" link). Links only appear for pages the signed-in person may open.

## Office can add people (r76)
The Office role can now add and edit employees, and create their sign-in in the same step (same Sign-in box and first-sign-in password change as the owner). Guard rails: Office cannot give anyone the Owner role, cannot open or edit an Owner's record, cannot link an existing login to a person, cannot delete people, and does not see pay rates (the "Current $/hr" column is hidden from anyone without pay-rate access). Migration 0025 adds the add/change permissions once to an existing "Role - Office" group.

## Offline shell (r77)
A small service worker (`/sw.js`, `core/templates/core/sw.js`) lets the crew pages open with no signal. It saves only My day, Field mode and the job photo pages, each time they are opened online (network first; if the network is silent for 4 seconds the saved copy is shown), plus the app's own `/static/` files. When Field mode or My day loads with signal, it also fetches that day's photo pages in the background. With no signal a red bar says the page is the last saved copy; photos still go into the phone's upload queue (r64) and send themselves later. Nothing else in the app is saved, so the office pages still need signal. Saved pages are wiped at sign-out and when a different person signs in on the same phone. Photo thumbnails that were not already loaded will not show offline. To change what is kept, edit `KEEP` in `sw.js`; bump `VERSION` there to force every phone to discard its saved copies.

## Email errors show the server's reason (r78)
When Email to customer (or a review request) fails, the message now includes what the mail server said, for example `SMTPDataError: 450 ...`, so a wrong From address or an unverified domain can be found at once. It also goes to the Render log as "Estimate email failed". Passwords and keys are never part of it.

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

