# Topside: slimmer menu (draft 2, for discussion)

Status: proposal only. Nothing in the app has been changed.

Decisions so far (from Sarah):
- All 12 roles are in use, and some people hold more than one (for example Office and Bookkeeper).
- **QuickBooks is the books.** Topside writes invoices, payments (and, wanted: purchase orders) to it. The full ledger suite is not the plan.
- The Housecall Pro move is not finished, so the import and cleanup tools stay available until rollout is done.
- "My day" as one merged page with tabs is wanted, and the same pattern should be used anywhere it fits.

## The idea in one paragraph

Today the left sidebar lists **128 links in 12 groups**. The proposal: the sidebar shows only about **15 front doors**; inside each door,
related pages sit behind a **tab strip** (the pattern you liked for My day); and one **Admin** door holds setup and data tools.
No feature is removed, no page address changes (bookmarks and phone shortcuts keep working), and every page stays within two clicks.

## The tab strip (the building block)

A small bar of tabs shown at the top of every page in a family, for example on Schedule: `Board | Visit list | Day sheet | On call | Weather | Reminder texts`.
Each tab is the existing page, so nothing is rewritten: the strip is added to the pages that already exist, and each tab appears only if that person may open it.
The hubs stay as optional overviews (they carry the red "waiting on you" counts, which are worth keeping), but they stop being a second menu.

Where it fits:

| Door | Tabs |
|---|---|
| **My day** | Today, Tasks, My work, Mentions (+ "Subscribe to my calendar" link, from Calendar feed) |
| **Jobs** | Pipeline, All jobs, Stuck and waiting, Timelines |
| **Job paperwork** (inside Jobs) | Change orders, Inspections, Insurance claims, Measurement reports |
| **Schedule** | Board, Visit list, Day sheet, On call, Weather, Reminder texts, Crew days |
| **Sales** | Prospects, Call queue, Texts, Storm texts, Import leads |
| **Estimates** | All, Follow-ups |
| **Invoices** | All, Unpaid |
| **Materials** | Orders, Deliveries, Suppliers, Price book |
| **People & time** | Employees, Crews, Subcontractors, Sub work orders, Time entries, Payroll hours, Time corrections |
| **Money** | Summary, Job profit, Quoted vs actual margin, then a "Sales reports" tab group: Sales report, Calls, Response times, Rep activity, Predicted vs actual, Lead sources |
| **Marketing** | Posts, Review requests, Settings |
| **QuickBooks** | Connection, Match, Invoices, Payments, Deposits, Settings (QuickBooks Desktop) |
| **Admin > Security and activity** | Activity, Failed sign-ins, Error alerts |

## Proposed sidebar (what the Owner would see): 15 doors

| # | Door | Notes |
|---|---|---|
| 1 | Dashboard | |
| 2 | My day | Tabs: Today, Tasks, My work, Mentions |
| 3 | Field mode | Crew roles only |
| 4 | Sales | Prospects, calls, texts, storm texts |
| 5 | Customers | |
| 6 | Estimates | |
| 7 | Jobs | Pipeline is the first tab |
| 8 | Schedule | Opens on the board |
| 9 | Invoices | |
| 10 | Materials | |
| 11 | People & time | |
| 12 | Money | Reports |
| 13 | Marketing | |
| 14 | QuickBooks | Only the QuickBooks pages (see below). The ledger suite is not shown |
| 15 | Admin | Setup (5 groups), Data tools, Security and activity |

**128 links become 15.** Pipeline is no longer its own door (it is the first tab of Jobs), which is one fewer than draft 1.

## What each role sees

Roles already control what each person may open, so each person's menu is simply the doors they have permission for. Rough expectation:

| Role | Doors |
|---|---|
| Owner | all 15 |
| Executive | 1, 2, 4-14 (no Admin) |
| Office | 1, 2, 4-9, 11 (time) |
| Dispatcher | 1, 2, 7, 8, 10 |
| Sales | 1, 2, 4-7, 9 |
| Project manager | 1, 2, 5-8, 10 |
| Warehouse | 1, 2, 10 |
| Marketing director | 1, 2, 4, 13 |
| Bookkeeper / Accountant | 1, 2, 9, 12, 14 |
| Crew lead | 2, 3, 8 (day sheet) |
| Laborer | 2, 3 |

(This table is my estimate from the permission rules, not tested against your real roles.)

### People with more than one role (needs a code change)

Today each employee has exactly **one** role. `Employee.role` is a single field, and the code that links a login to its role
(`roles.sync_user`) removes every role group and adds only that one. So an Office + Bookkeeper person is not possible: assigning a second
role by hand under Django groups would be undone the next time the employee record is saved.

**Built (r312).** Proposed fix, now in the app: keep `role` as the main role and add **"Also has these roles"** (a multi-select) on the employee. `sync_user` then adds all of them.
The menu needs no change, because it already shows whatever the person's combined permissions allow. This is a small migration.

## Where all 128 current links go

**Home (9):** Dashboard stays. My day, My tasks, My work, Mentions become the four tabs of My day. Field mode stays for crew roles.
Calendar feed becomes a link on My day. Crew days becomes a Schedule tab. All records moves to Admin.

**Jobs (7):** Jobs hub, Pipeline, Jobs, Stuck and waiting, Project timelines are tabs of Jobs. Inspections and Change orders sit on the Job paperwork tabs.

**Schedule & deliveries (7):** all tabs of Schedule.

**Sales (13):** Prospects, Call queue, Texts, Storm texts, Import leads are Sales tabs. Customers, Estimates, Invoices get their own doors.
Estimate follow-ups is an Estimates tab; Unpaid invoices is an Invoices tab. Measurement reports and Insurance claims go to Job paperwork.

**Marketing (4):** one door, three tabs.

**Accounting (18):** the ledger pages (Chart of accounts, Journal entries, Trial balance, General ledger, Ledger check, Profit and loss, Balance sheet,
Cash flow, Job profit (ledger), Opening balances, Month close, Bank accounts, Bank review, Reconcile, Bills owed, Accounting setup) leave the menu.
They stay in the code behind the existing switch, so nothing is deleted. "QuickBooks link" becomes the **QuickBooks** door. "Accountant package" is undecided (below).

**Reports (12):** Money door; Money summary, Job profit, Quoted vs actual margin are its tabs; the six sales reports become a "Sales reports" tab group.
Report emails and Report builder are tabs at the end.

**Crews & labor (5), Time & payroll (5):** People & time tabs. "Match visits to crews" and "Sort employees and subs" are cleanup tools and go to Admin > Data tools.

**Materials (5):** one door; Import price book becomes a button on the Price book tab.

**Setup (28):** Admin, in five groups on one page instead of one 28-item list:
- *People and access:* Users, Roles
- *Company:* Branding, Backups, API access, Ninety scorecard, Online payments
- *Talking to customers and leads:* Customer messages, Customer message log, Automations, New lead emails, New lead alerts, After-hours alerts, Email inbox, Snippets, Calling
- *Templates:* Job stages, Checklist templates, Task templates, Intake questions, Job kits, Phase templates, Material list templates
- *Security and activity:* Activity, Failed sign-ins, Error alerts
- Two-step sign-in is each person's own setting, so it moves to the account menu (top right).

**Imports & cleanup (15):** **stay fully available**, under Admin > Data tools in two blocks, "Bring data in" (Housecall Pro x2, QuickBooks import,
Map locations) and "Tidy up" (Merge duplicate customers, Merge job segments, Close out old imported jobs, Fix label names, Name jobs that have none, Job numbers,
Find insurance jobs, Review job types, Find PMP jobs, Put estimators back). Because rollout hasn't happened, nothing here is hidden or retired yet.
Revisit after rollout.

## QuickBooks (decided: QuickBooks Desktop is the books)

The ledger suite stays switched off and hidden. One **QuickBooks** door holds everything that talks to QuickBooks Desktop.

**QuickBooks door tabs** (all existing pages): `Connection | Match | Invoices | Payments | Deposits | Settings`
(the "Topside.qwc" file download for the Web Connector becomes a button on Connection).

**Because you use Desktop:**
- The **QuickBooks Online** live-connection pages are not used (QuickBooks connection, its payments page, cost and invoice settings, the log, "send notes").
  They are hidden from the menu behind a flag, not deleted. The one-time **Import from QuickBooks** (report files) stays in Data tools until rollout is over.
- The **"Send to QuickBooks" button on an invoice** belongs to the Online integration. It needs checking against how Desktop invoices are queued before the menu change
  shows or hides it, so I'd leave it alone for now.

**Two things found in the code (the first is now fixed: `CRM_QUICKBOOKS=on` turns on just the QuickBooks link, with the ledger suite still off):**
1. **The Desktop connection is currently turned off by the ledger switch.** The accounting switch blocks `/qbd/` and `/app/quickbooks-desktop/` together with the
   ledger pages. "Desktop is the books" needs the connection ON and the ledger OFF, which the single switch cannot express today.
   Fix: split it into two switches (ledger suite / QuickBooks Desktop link). **Question for production:** is `CRM_ACCOUNTING` set to `on` on Render today?
   If yes, the whole ledger suite is also visible to everyone with permission, and turning to the split switch will tidy that up.
2. **Purchase orders:** I could not find code that sends purchase orders to QuickBooks Desktop. Desktop currently sends three things: **invoices, payments and
   bank deposits** (`qbd_invoices`, `qbd_payments`, `qbd_payouts`). If you want purchase orders pushed, that is a new feature, not a menu change; it goes on the list after the menu work.

## How it would be built (so it stays safe)

1. **Page registry first.** The hub pages currently build their cards from the live sidebar list (`core/hubs.py` reads the sidebar settings), so deleting a sidebar item
   would also remove it from its hub. Create one registry of every page (title, address, permission, door, tab group) that the sidebar, hubs and tab strips all read.
2. **Tab strip component**, added to existing pages one family at a time, starting with My day (lowest risk, the one you asked for).
3. **Multiple roles** (migration + `sync_user`).
4. **Switch the sidebar to the 15 doors** behind a setting (`CRM_MENU=slim`) so it can be flipped back instantly on Render.
5. **Tests:** every registry page is reachable from exactly one door, and each role sees only pages its permissions allow.
6. Split the accounting switch in two: ledger suite and QuickBooks Desktop link.

Pages, addresses and permissions are untouched. This only changes what is shown where.

## Open questions

1. **Is `CRM_ACCOUNTING` set to `on` on Render today?** (Tells me what your staff currently see under Accounting.)
2. **Purchase orders:** do you want Topside to send them to QuickBooks (a new feature), or is that a wish for later?
3. **Accountant package:** useful when QuickBooks is the books (hand your accountant a bundle), or drop it?
4. **Order of work:** My day tabs first (quick win), then the rest? Or the page registry first?

**Update (r313-r314):** the menu, tabs, switch split and multiple roles are built, and page usage is now measured (Setup > Page usage), so any later hiding or retiring of pages can follow real numbers.
