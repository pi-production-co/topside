# Design: Material orders to QuickBooks Desktop as purchase orders (version 2)

Status: **stage 1 is built (r315)**, not yet tried on a live QuickBooks file: run `TEST_QBD_PURCHASE_ORDERS.md` first. Version 2 folds in the answers to the first round of questions (below). Written after reading the existing QuickBooks Desktop link (`core/qbd.py`, `qbd_invoices.py`, `qbd_payments.py`, `qbd_payouts.py`, `qbd_match.py`, `qbd_settings.py`) and the Material order code (`models.MaterialOrder`, `material_lists.py`, `order_flow.py`, `po_numbers.py`, `qbo_import.py`).

## What you told me, and what it changes

| Your answer | Effect on the design |
|---|---|
| Several QuickBooks items: each material has to be specified | **Item mapping is part of stage 1.** Each price book item is mapped to a QuickBooks item (section 5). A line with no price book item uses an optional "other materials" item, otherwise it is held back with a plain reason |
| The accountant matches the supplier's bill to the PO in QuickBooks | **Topside never closes or changes a PO.** QuickBooks closes it when the bill is matched. "Closing POs" is dropped from the plan, and a Topside "Delivered" has no effect in QuickBooks |
| Unpriced orders are what goes to suppliers today; prices come back later | **Unpriced orders are allowed and are the normal case.** A line with no cost is sent with a quantity only; QuickBooks fills in what it knows. Costs filled in later in Topside are *not* treated as a change |
| Manual to start | Manual sending, as proposed. Automatic sending is a later, optional setting |
| Supplier matching is done, but some names differ from QuickBooks' | **Hand-matching for suppliers is added** (it does not exist today, see section 4). You will not have to rename anything |
| A test company file is available | A step-by-step **test procedure** (`docs/TEST_QBD_PURCHASE_ORDERS.md`) and a safety lock so test sends can only reach that file |

## 1. Goal

When the office places a Material order in Topside, QuickBooks Desktop gets the matching **purchase order** (PO) on the right vendor and customer:job, with each material on its own QuickBooks item, so the accountant can later match the supplier's bill to it and job costing in QuickBooks sees the commitment.

**Not in stage 1:** subcontractor work orders, changing a PO already in QuickBooks, automatic sending. See section 10.

## 2. What already exists, and gets reused

| Piece | Where | Reused for |
|---|---|---|
| The queue the Web Connector drains, "a request is sent at most once" | `qbd.py` (`QbdJob`, `enqueue_write`) | Every write, including POs |
| Safety gate: nothing is queued unless an owner switched writes on and read-only off | `qbd.writes_open` | Unchanged |
| One push row per document so it can never be queued twice; outcomes waiting / posted / refused / unknown | `QbdPush`, `QbdPaymentPush` | New `QbdOrderPush`, same rules |
| Plain-words "why this can't be sent" checks | `qbd_invoices.blocked` | New `qbd_orders.blocked` |
| Customer:job and vendor matching with confirm/reject and the Match page | `QbdMatch`, `qbd_match.py` | Jobs and suppliers (suppliers get hand-matching, section 4) |
| Choosing QuickBooks records by ListID on a settings page | `qbd_settings.py` | One new optional choice: the "other materials" item |
| A page that lists what is ready, sends a batch, shows results, resets an "unknown" | `qbd_views.invoices_page` | New **Purchase orders** page, same shape |
| PO numbers, one company-wide sequence | `po_numbers.claim()` | The QuickBooks PO number is Topside's own |

## 3. How it will work for the office

1. Place a Material order in Topside as today (emailed to the supplier, or marked Placed). Lines come from the job's material list, so most carry a price book item.
2. On **QuickBooks > Purchase orders** the order appears under "Ready to send", or "Waiting" with a plain reason ("The supplier is not matched to a QuickBooks vendor", "'Ridge cap' has no QuickBooks item", "The job is not matched to a customer:job").
3. An owner ticks orders and presses **Send to QuickBooks** (up to 25 at once). On the Web Connector's next run, QuickBooks creates the POs.
4. Each order shows the result: **In QuickBooks** (with its QuickBooks id), **Not made** (QuickBooks refused; fix and send again), or **Check QuickBooks** (the answer never came back; look in QuickBooks, then reset).
5. The order's page shows a one-line status ("In QuickBooks as PO 4521, sent Nov 20", or "Changed since it was sent, update it in QuickBooks").

## 4. Matching suppliers by hand (new)

Today the Match page matches suppliers to QuickBooks vendors automatically when the names are the same or close, but if they are not, it only says "add it in QuickBooks with the same name or fix the spelling in Topside"; unlike customers and jobs, **a supplier cannot be matched by hand**. That is why your mismatched names would block POs.

Stage 1 adds the same **Match by hand** box (type part of the QuickBooks name, pick the one hit) next to each unmatched supplier on the Match page. The match is remembered, so the names never need to agree. This uses the existing match table (it already has a supplier column), so no database rule changes.

## 5. Matching materials to QuickBooks items (new)

- New field **`PriceBookItem.qbd_item`**: the QuickBooks item (a `QbdRecord` of kind item) that material is bought as. A plain field, not a new kind of match, so the existing match table and its "exactly one target" rule stay untouched.
- A page **QuickBooks > Material items** lists the price book materials (those used on orders first). For each: the current item, a suggestion by name (same word-matching the Match page uses, shown as "Suggested: ... [Use it]"), and a **Match by hand** box. Items QuickBooks marks inactive are never offered.
- Allowed QuickBooks item types are the ones the settings page already allows (Service, Non-inventory, Other charge, Inventory).
- **Lines with no price book item** (typed by hand) use the optional `QbdLink.po_item` ("other materials") if one is chosen on the settings page; otherwise the order is held back with the line's name in the reason.

## 6. What must be true before an order can be sent (the "blocked" checks)

All must pass; each failure is a plain sentence:

- Status is **Placed, Confirmed, Partly delivered or Delivered** (not Draft).
- The order did **not come from QuickBooks** (`source_ref` empty).
- It has a **PO number** (claimed at send if missing) of **11 characters or fewer** (QuickBooks' limit; to confirm).
- The **supplier is matched to an active QuickBooks vendor**; the **job is matched to a customer:job**.
- At least one line, and **every line resolves to a QuickBooks item** (section 5).
- On or after the **"since" date** picked on the page (default: last 14 days), so old orders are not re-sent.
- Not already sent, waiting, or unknown.
- **Prices are not required.**

## 7. New data

- **`QbdOrderPush`**: one row per Material order (`OneToOne`, so it cannot be queued twice): `order`, `job` (the queue job), `outcome`, `txn_id`, `edit_sequence` (saved now for the future), `ref_number`, `amount_cents` (0 when unpriced), `fingerprint`, `error`, `posted_at`, `requested_by`.
- **`fingerprint`**: a short hash of the supplier, delivery date and each line's description, quantity and item **but not its cost**, so prices arriving later do not raise a false "changed since sent". A real change (a quantity, a material, the supplier) does.
- **`PriceBookItem.qbd_item`** and **`QbdLink.po_item`** (section 5). Two small migrations at most; no existing field changes meaning.

## 8. The request sent to QuickBooks

A `PurchaseOrderAddRq`, built like the invoice request (by ListID, never by name, every value escaped), in the order QuickBooks requires:

```
<PurchaseOrderAddRq requestID="{queue job id}">
  <PurchaseOrderAdd>
    <VendorRef><ListID>{matched vendor}</ListID></VendorRef>
    <TxnDate>{date placed}</TxnDate>
    <RefNumber>{Topside PO number}</RefNumber>
    <ExpectedDate>{delivery date}</ExpectedDate>                 (only when set)
    <Memo>Made by Topside: materials for job {job number}</Memo>
    one PurchaseOrderLineAdd per line:
      <ItemRef><ListID>{the material's QuickBooks item}</ListID></ItemRef>
      <Desc>{description, color, unit}</Desc>
      <Quantity>{quantity}</Quantity>
      <Rate>{unit cost}</Rate><Amount>{line total}</Amount>      (only when the line has a cost)
      <CustomerRef><ListID>{matched customer:job}</ListID></CustomerRef>
  </PurchaseOrderAdd>
</PurchaseOrderAddRq>
```

Not sent: tax, ship-to, class, print/email flags. **To verify in your test file (section 11):** the element order, the PO number length limit, that line-level `CustomerRef` is accepted, and what QuickBooks does with a line that has a quantity but no rate (expected: it uses the item's own cost, or zero).

## 9. Duplicates when importing from QuickBooks

**Import from QuickBooks** can bring QuickBooks purchase orders in as Placed Material orders, skipping ones it already knows by `(job, source_ref)`. A PO that Topside *sent* has a `po_number` but no `source_ref`, so a later import would create a second copy. Fix, in this work: the import also treats an existing order's `po_number` as already known, with a test.

## 10. Safety and rollout

- Same gates as invoices: owner-only sending; writes must be deliberately on and read-only off; each request is sent **at most once**; anything that might have been made but never confirmed is **Check QuickBooks**, never retried by itself.
- **A lock to the test file:** the QuickBooks link already has a "company file" setting. While testing, you set it to the test file's path, so a send can only ever reach that file even if the Web Connector were opened on the real one. Set it back (or blank) only when you decide to go live.
- Nothing is sent for orders before the "since" date, orders that came from QuickBooks, or unmatched suppliers, jobs or materials.
- Turning writes off drops anything still waiting (existing behavior): one off switch.

**Stages**

| Stage | What |
|---|---|
| **1** | Everything above: supplier hand-matching, material item matching, `QbdOrderPush`, the Purchase orders and Material items pages, status line on the order, import de-duplication, tests, docs, and the test procedure |
| 2 | Optional automatic queueing when an order becomes Placed; a badge on the Deliveries board |
| 3 | Update a sent PO when the order changes (`PurchaseOrderMod` with the saved EditSequence) |
| 4 | Subcontractor work orders as POs |

## 11. Tests

Automatic (no network, a simulated Web Connector, modeled on the invoice push tests): the request text for priced, unpriced and mixed orders; every "blocked" reason; refused vs unknown; never queued twice; reset only after unknown/refused; owner-only; the since-date; hand-matching of suppliers and items (including "more than one fits" and inactive records); the import no longer duplicating; the fingerprint ignoring costs but noticing real changes; escaping of odd characters. **Live**, on your test company file: `docs/TEST_QBD_PURCHASE_ORDERS.md`.

## 12. Still open

1. **Several items, how many?** About how many different materials do you order (price book size)? It tells me whether the Material items page needs search and filters from the start.
2. **Typed-in lines.** Do orders often include lines that are not from the price book? If so, is an "other materials" fallback item acceptable, or should the office pick an item on the order itself?
3. **Is the test file a recent copy of the real one** (so vendors, items and jobs match what Topside has pulled)?
