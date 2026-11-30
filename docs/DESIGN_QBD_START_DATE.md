# Design: one saved QuickBooks start date, "entered by hand", and nothing left waiting unseen

Status: **built (r371)** with the suggested answers: the start date is set by an owner on QuickBooks > Settings; owners mark "entered by hand"; the date box stays for looking further back; the dashboard alert is for owners, after 3 days; a payout holding a hand-entered payment is held for hand entry. Code `core/qbd_start.py`.

## 1. The problem

Each of the five QuickBooks Desktop pages (Invoices, Payments, Stripe payouts, Purchase orders for material orders, and the subcontractor work orders under it) has an **"Only ... on or after"** date box. It is meant to keep old history out, so nothing your accountant already typed into QuickBooks by hand is sent a second time.

But that date is **not saved**. Every time a page opens, it resets to **today minus 14 days** (`since_from` in `core/qbd_views.py`). So:

- Anything not sent within two weeks **drops out of the "ready" list** and shows "Received before the start date" (or "Sent before...", "Placed before...").
- Those items are also **left out of the "waiting because..." summary** on purpose (that summary skips the date reason), so the page gives no sign that anything is still owed to QuickBooks.
- Each page only looks at the **latest 400 records**, so with a wider date, older ones could still be missed.

That is exactly what happened to two of the three Stripe card payments on the live site (r370's counts: 3 payments, 1 in QuickBooks). And since a Stripe payout is only sent once every payment in it is in QuickBooks, their payouts are held too.

## 2. What changes

### 2.1 One saved start date

- New setting on **QuickBooks > Settings** (owners): **"Start date: Topside sends what happened on or after this day."** It is the day the books start relying on Topside instead of hand entry. One date for all five kinds.
- Suggested the first time: the day of the earliest record already in QuickBooks from Topside (on the live site that is the first invoice, payment or purchase order sent), shown as a hint, never filled in silently.
- **Until it is set**, the pages work as today (last 14 days) with a notice at the top: "Set a start date on the Settings page, or anything not sent within two weeks drops off this list."
- Each record is compared using its own date, as today: an invoice's sent day, a payment's received day, a payout's arrival day, a material order's placed day, a work order's created day.

### 2.2 The pages list everything since the start date

- Ready and waiting lists cover **everything on or after the start date** that is not in QuickBooks yet, however old, instead of the latest 400 records. A long list shows the first 100 with "and N more".
- The **date box stays for looking further back** (see question 3): the default is the saved start date; choosing an earlier day shows older items too, with a warning above them: "Before your start date. Check that your accountant did not already enter these by hand." Those older items can be sent from there, as now.
- The Stripe payouts page asks Stripe for payouts since the start date (today it asks for the last 14 days).

### 2.3 "Entered by hand in QuickBooks"

- Each item waiting on any of the five pages gets **"Already in QuickBooks (entered by hand)"** (owners; see question 2). It asks for a confirming tick ("I checked QuickBooks: it is there") and records who and when.
- The item then shows **"Entered by hand in QuickBooks"** everywhere its status shows, is never sent, and stops counting as waiting. It can be undone (back to waiting) by an owner, with the undo written to Setup > Activity.
- Stored as a new outcome **"Entered by hand"** on the existing push records (`QbdPush`, `QbdPaymentPush`, `QbdOrderPush`, `QbdSubOrderPush`, `StripePayout`), so the existing "never send twice" rule covers it without new logic. Undo removes that record (only when its outcome is "Entered by hand").
- For a **Stripe payout**, a payment marked "entered by hand" counts as in QuickBooks, but the payout's deposit still needs Topside's id for each payment, so a payout containing one is held with: "A payment in this payout was entered by hand. Enter this deposit by hand too, then mark it." (see question 5).

### 2.4 Nothing waits unseen

- A **dashboard alert** for whoever can see the QuickBooks pages: "N things waiting to go to QuickBooks for more than 3 days", linking to the page with the most. It counts everything on or after the start date that is not in QuickBooks, not on its way, not entered by hand and not from QuickBooks: both "ready" and "can't go because..." (for example, a job not matched yet). Only shown while "Allow changes to QuickBooks" is on.
- Each page's summary shows the same count with the reasons, including the ones it skips today.

## 3. What does not change

- Topside still sends nothing automatically, except material orders when the existing "send as soon as placed" switch is on (still only orders placed today).
- Invoices that came from QuickBooks are still never sent (they are already there).
- A payment on an invoice that came from QuickBooks still cannot be sent: QuickBooks needs its own id for the invoice, which report-file imports do not bring. Fixing that (the Web Connector looks the invoice up by its number first) is a separate step after this one.
- Refunds, card-fee payments, taxed and progress invoices stay as they are (r370's counts show none in use).

## 4. How it is built

- `QbdLink.start_on` (date, empty until set) and the new outcome value on the push records: one migration (the outcome is a choice on existing fields).
- `core/qbd_start.py`: the start date, "waiting" for each kind, mark and undo, used by all five pages, the dashboard and the five modules' `blocked()` (which already take the date).
- Pages query by date instead of "latest 400". The dashboard count is one query per kind.
- `core/attention.py`: the new alert, like the existing money alerts.

## 5. Tests

- Saved date used by every page; unset means 14 days plus the notice; an earlier date in the box shows older items with the warning.
- Items older than 14 days but after the start date stay listed and counted (the bug).
- Mark and undo for each of the five kinds: never sent afterwards, permission, the tick required, Activity record, undo only for "entered by hand".
- Payout holding when one of its payments was entered by hand.
- Dashboard count: what counts, the 3-day threshold, hidden while changes to QuickBooks are off, who sees it.
- Lists past 400 records.

## 6. On the live site after it is built

1. Ask your accountant which of the two Stripe payments, if any, they already typed into QuickBooks.
2. Set the start date (Settings).
3. On Payments, mark any they entered as "entered by hand"; send the others.
4. Then the Stripe payouts page can send their deposits (or, where a payment was entered by hand, the deposit is entered by hand too and marked).

## 7. Questions for you

1. **What start date?** The day your office started relying on Topside to put things into QuickBooks. If you are not sure, I can show the date of the first thing Topside sent as a starting point.
2. **Who may mark "entered by hand"?** Owners only (like sending), or the bookkeeper role too?
3. **Keep the date box** for looking further back than the start date (my suggestion), or remove it so the start date is the only rule?
4. **The dashboard alert:** after 3 days (my suggestion) or another number? Owners only, or the bookkeeper too?
5. **Payouts with a hand-entered payment:** fine to have those held for hand entry (my suggestion), or should Topside send the deposit with that payment's line left for the accountant to fix?
