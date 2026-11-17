# Design: updating a purchase order that is already in QuickBooks (stage 3)

Status: **proposal, nothing built.** Builds on stage 1 (`core/qbd_orders.py`). Prep already in place: Topside keeps each PO's QuickBooks id (`txn_id`), its `edit_sequence`, the QuickBooks id of every line (`line_ids`), and a `fingerprint` of what was sent, so it can tell when an order has changed since.

## 1. The problem

An order is sent, then the real world moves: a quantity goes from 30 to 32 bundles, a material is swapped, the delivery date slips. Today Topside only *notices* ("Changed since it was sent: update it in QuickBooks by hand"). Stage 3 lets an owner press **Update in QuickBooks** instead of retyping it.

It is riskier than the first send, for reasons that shape the whole design:

- **QuickBooks refuses a change if the PO has changed there since we last looked** (its EditSequence moves every time anyone edits it, including your accountant). A stale EditSequence is rejected.
- **A PO the accountant has already matched a bill to, received items against, or closed is not ours to change.** Changing the lines under a bill is how books get confused.
- A modify request **replaces the line list**: any line not mentioned is deleted. Leaving one out by mistake silently removes it.

## 2. How it would work for the office

1. An order that was sent and has since changed shows **Changed since sent** on the Purchase orders page, with a button **Update in QuickBooks**. Nothing is ever updated automatically, even when automatic sending is on.
2. The owner presses it. Topside shows **what would change** first (old and new quantity, material, date) and asks to confirm.
3. On the next Web Connector run Topside **first reads the PO from QuickBooks** (a read-only query for that one transaction), checks it is still safe to change, and only then sends the change, using the freshly read EditSequence.
4. The result shows like any send: **Updated**, **Not changed** (QuickBooks refused, with its reason, safe to try again), or **Check QuickBooks** (no answer came back; look before trying again).

## 3. When Topside refuses, and says so in words

Update is refused, with the reason on the page and "update it in QuickBooks by hand", when the fresh read shows:

- the PO is **closed** (manually or because it is fully received);
- **any line has been received** or a **bill has been linked** to it;
- the **vendor on it is not the one Topside has** (someone changed it in QuickBooks);
- a line Topside knows about **no longer exists** in QuickBooks (someone deleted it there);
- the **customer:job or item** on a line no longer matches what Topside would send.

Changing the **supplier** of an order after it was sent is never done by Topside: a different supplier is a different purchase order, done by hand.

## 4. The request

A `PurchaseOrderModRq` with the transaction id and the **fresh** EditSequence, the changed header fields (expected date, memo), and **the full list** of lines: each existing line by its saved line id with its new quantity, description and item, and any new line with id `-1`. A line removed in Topside is simply left out (that deletes it in QuickBooks), but only after the confirmation screen has shown it as "will be removed".

## 5. The reading step (new machinery)

Stage 1 only writes; this stage also needs a **parameterised read** (one transaction by id, with its lines and what has been received or billed). The Web Connector queue already runs reads; it needs one new read kind whose request is built per order, never reaches QuickBooks unless the link is on, and does not need "Allow changes" (it changes nothing). The answer is kept like any other (stage 1 prep).

## 6. Data

- **`QbdOrderUpdate`**: one row per update attempt (`push`, `job`, `outcome`, `error`, `fingerprint_before`, `fingerprint_after`, `requested_by`, `finished_at`), so each attempt follows the same "never sent twice, unknown must be looked at" rules, and there is a history.
- On success the order's `fingerprint` and saved `line_ids`/`edit_sequence` are refreshed from QuickBooks' answer, so "changed since sent" clears.

## 7. Safety

- Owner only, writes on and read-only off, as for every change; one update in flight per PO.
- The read comes first and the change is built from its result, never from stale data.
- If anything about the read is surprising, Topside stops and says why; it never guesses.
- Test on your test file first (section 8).

## 8. What I need to verify on your test file

1. That QuickBooks accepts a modify with the full line list and the saved line ids, and what it does to a line left out.
2. What the PO query returns for received quantities and linked bills (so the refusal rules in section 3 read the right fields).
3. What happens when the accountant's edit has moved the EditSequence (we should see the refusal and the re-read work).

## 9. Questions for you

1. How often do sent orders change? (If rarely, the confirm screen and the by-hand fallback may be enough for a long time.)
2. Does your accountant edit purchase orders in QuickBooks, or only receive items and enter bills against them?
3. Is a confirmation screen with a before/after comfortable, or too heavy for a quantity change?

## 10. As built (r337)

Built for **Material orders** (subcontractor purchase orders are not covered yet). Code: `core/qbd_order_updates.py`; models `QbdOrderUpdate` and `QbdOrderPush.snapshot` (migration 0158); the confirmation page is `QuickBooks > Purchase orders > Update in QuickBooks` (`qbd_order_update`). The read and the change are two Web Connector jobs, `po_check` and `po_mod`, run one after the other in the same session. The refusal rules of section 3 are all in `evaluate()`. Two small choices beyond the design: a price the accountant put on a line in QuickBooks is kept when Topside has no price for it, and an order's delivery date is only sent when it has one (clearing a date in Topside does not clear it in QuickBooks).

**Still to verify on the test file (section 8):** that QuickBooks answers the read with the fields `evaluate()` looks at (`IsManuallyClosed`, `IsFullyReceived`, `LinkedTxn`, each line's `ReceivedQuantity`), and that it accepts the modify with the saved line ids. Until that has been seen once, treat the first update as a test: do it on the test copy of the company file, and read "Show request and answer".

## 11. Subcontractor work orders (r338)

The same update now covers a subcontractor work order's purchase order (`core/qbd_sub_order_updates.py`; the update rows are the same `QbdOrderUpdate`, with `sub_push` set instead of `push`, migration 0159). It uses the same two Web Connector jobs, `po_check` then `po_mod`, and the same refusal rules. A work order has exactly one labor line, so the check also refuses if QuickBooks no longer has exactly that one line, and the change sends that one line: description, quantity, rate and amount (squares times rate, or quantity 1 at the typed total). The line keeps the item QuickBooks has for it, even if the labor item on the settings page was changed since. The same "verify on the test file" note in section 10 applies.
