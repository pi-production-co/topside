# Design: subcontractor work orders to QuickBooks as purchase orders (stage 4)

Status: **built (r336)** with these choices: sent by hand by an owner from the Purchase orders page, Accepted or later, dated the day it is sent, one labor item for all subs, one line per work order. Code `core/qbd_sub_orders.py`, model `QbdSubOrderPush`. Prep that was already in place: a subcontractor can be matched to a QuickBooks vendor by hand (Match tab, same as suppliers), and a **"Item for subcontractor labor on purchase orders"** choice exists on the QuickBooks settings page (optional). Everything else reuses stage 1.

## 1. What a sub work order is

A Subcontractor work order (`SubWorkOrder`) is the labor PO you give a crew: a job, a subcontractor, a **scope** (tear-off, install, gutters...), **agreed squares** at a **rate per square**, an optional typed **breakdown** that is printed on the PO, an optional **PO total** that overrides squares times rate, install dates, and special instructions. It shares the PO number sequence with Material orders. Unlike a material order it is **always priced**.

## 2. What QuickBooks should get

A purchase order to the sub's **vendor**, tied to the **customer:job**, with **one labor line**:

| QuickBooks field | From |
|---|---|
| Vendor | the subcontractor's matched QuickBooks vendor |
| PO number | Topside's PO number (the same sequence, so no clashes) |
| Date | the date it is sent (a work order has no "placed" date today; see question 2) |
| Item | the "subcontractor labor" item from the settings page |
| Description | the scope, then the breakdown and install dates, as typed |
| Quantity and rate | agreed squares and rate per square; **or** quantity 1 and the PO total when a PO total is set and differs from squares times rate |
| Amount | the agreed total, or the PO total |
| Customer:job | the job's matched customer:job, so the cost lands on the job |
| Memo | "Made by Topside: subcontractor work for job J00123" |

Special instructions (the capitals note) stay in Topside; they are for the crew, not the books.

## 3. When it can be sent (same style of "blocked" reasons)

- Status is **Accepted or later** (an offer the sub has not accepted is not a commitment yet). See question 1.
- A PO number exists (claimed at send if missing), 11 characters or fewer.
- The **subcontractor is matched** to an active QuickBooks vendor and the **job** to a customer:job.
- The **labor item** is chosen, and the work order has a **positive total**.
- Not before the "since" date; not already sent, waiting or unknown.

## 4. How it is built

- Pull the shared parts of the Material order code into one small module (header, line, escaping, the "sent at most once" push logic) and have both kinds call it. The Material order behavior must not change; its 54 tests are the safety net.
- New model **`QbdSubOrderPush`** (one per work order), identical in shape to `QbdOrderPush`; same outcomes, same reset rule, same kept request and answer, same saved line ids.
- On the **Purchase orders** tab, a second section **Subcontractor orders** with the same ready / waiting / sent lists and the same owner-only send.
- A work order's own page shows its QuickBooks status, like a material order's.
- The automatic-send switch from stage 2 can later cover work orders too, as a separate choice.

## 5. What does not change in QuickBooks

As with material orders, Topside creates the PO and does not close it; payment to the sub happens in QuickBooks (bill, then payment), as your accountant does today. Topside's own pay-out tracking (final squares, Paid) is unrelated to this and is left as it is.

## 6. Questions for you

1. **When should a work order go to QuickBooks?** When it is **Accepted** (my default), when the PO is first printed or emailed to the sub, or only by hand whenever you choose?
2. **Date on the PO:** the day it is sent, the day it was accepted, or the first install date?
3. Does your accountant want **one line** per work order (proposed), or a line per breakdown item?
4. Do you use **one labor item** for all subs, or different items for different scopes (tear-off, install, gutters)? (Different items would mean matching scopes to items, like materials.)
5. Are your subcontractors already set up as vendors in the test file, with names close to Topside's?
