# Testing purchase orders against your QuickBooks test file

For use **after** the purchase order feature is built (see `DESIGN_QBD_PURCHASE_ORDERS.md`). Nothing here touches your real company file. Do the steps in order and write down what you see; the "Tell me" lines say what I need back.

## Before you start (once)

1. **QuickBooks, on the work computer:** open your **test company file** (not the real one) as the admin user, and make sure it is the file with the vendors, items and jobs you want to use. Note the file's full path (File > Open or Restore Company shows it).
2. **Topside > QuickBooks link** (the Connection tab):
   - **Company file path:** type the test file's full path. This is the lock: while it is set, a send can only reach that file.
   - **Link is on:** ticked.
   - Press **Run the read-only check** once, and wait for the Web Connector to run, so Topside has the test file's vendors, items and customers.
3. **Match:** on the **Match** tab, make sure at least one **supplier** is matched to a vendor in the test file (use *Match by hand* if the names differ) and the **job** you will test with is matched to its customer:job.
4. **Material items** tab: match the materials you will use in the test order to items in the test file.

> Real-file safety check: before every step below, glance at **Topside > QuickBooks link** and confirm the Company file path still shows the **test** file's path.

## Test 1: one normal order

1. In Topside, make a small Material order for the test job: **2 or 3 lines**, from the price book, **with no prices** (the way you send them today), and place it (email it to yourself or mark it Placed).
2. **QuickBooks > Purchase orders:** the order should be under *Ready to send*. Set the "since" date so only today's orders show.
3. In **Link page > Setup**, untick **Read-only** and tick **Allow changes to QuickBooks**, and press Save. (This is the "switch writes on" step.)
4. Tick the one order and press **Send to QuickBooks**.
5. On the work computer, in the Web Connector, tick Topside and press **Update Selected**.
6. In **QuickBooks (test file)**, open **Vendors > Purchase Orders** (or the vendor's transactions) and find the PO.

Check in QuickBooks, and tell me what you see for each:
- [ ] The PO exists, on the right **vendor**, with the same **PO number** as in Topside.
- [ ] Each line is on the right **item**, with the right **quantity**.
- [ ] The lines are tied to the right **customer:job**.
- [ ] The **expected date** matches the delivery date (if the order had one).
- [ ] The **amounts**: with no prices, what did QuickBooks put (zero, or the item's own cost)?
- [ ] The memo reads "Made by Topside..."

Check in Topside:
- [ ] The Purchase orders tab shows **In QuickBooks**, and the order page shows its status line.

## Test 2: the same order cannot be sent twice

- [ ] Back on the Purchase orders tab, the order is **not** offered again ("Already in QuickBooks").

## Test 3: an order with prices

Make a second order with prices on the lines, send it the same way.
- [ ] QuickBooks shows the **rate and amount** for each line.

## Test 4: things that should be held back (no send happens)

For each, the order should show a plain reason under *Waiting* and **not** be sendable:
- [ ] A supplier that is **not matched** to a vendor.
- [ ] A line whose material has **no QuickBooks item** (and no "other materials" item chosen).
- [ ] A **draft** order (not placed yet).
- [ ] An order for a job that is **not matched** to a customer:job.

## Test 5: a refusal

In QuickBooks (test file), make the test vendor **inactive**, then send a fresh order for that vendor.
- [ ] Topside shows **Not made** with QuickBooks' own reason.
- [ ] After making the vendor active again, the order can be sent again and works.

## Test 6: the answer that never comes back (optional, only if you are comfortable)

Send an order, and **close QuickBooks** on the work computer before pressing Update Selected in the Web Connector; or end the Web Connector's run halfway.
- [ ] Topside shows **Check QuickBooks** and will not send it again until you reset it after looking in QuickBooks.

## Test 7: no duplicates after an import

In Topside, run **Import from QuickBooks** for purchase orders (if you use it).
- [ ] The POs Topside sent do **not** come back as second copies.

## Test 8: your accountant's step

In QuickBooks (test file), enter a **bill** against one of the test POs the way your accountant does.
- [ ] The bill matches the PO and the PO closes (or shows received), as expected.

## Test 9: the unit in QuickBooks' U/M column

QuickBooks only takes a unit in the U/M column when the line's **item has a unit set** (Lists > Unit of Measure Set List) that includes the unit; otherwise it refuses the whole order (error 3210). Topside now reads the unit sets and sends the unit in the column only when it fits; any other unit stays in the description.

1. In QuickBooks, give the test items a unit set (for example one set with Each/ea, Bundle/bnd, Roll/roll). Items can be set in bulk with Lists > Add/Edit Multiple List Entries.
2. On the **QuickBooks link** page run the **read-only check** again, so Topside learns the unit sets and each item's set. On **Material items**, matched items now show "units: <set>" (or "no unit set"), and the **Units** card lists the units typed on your orders. Where your spelling differs from QuickBooks' (for example "pkg"), pick the QuickBooks unit it means and Save.
3. On **Purchase orders**, tick **Send each line's unit in QuickBooks' U/M column** and Save.
4. Make a small order with lines that have units (bundle, sq, ea...), including one on an item with no unit set, place it, and send it.
- [ ] In QuickBooks, the **U/M column** shows the unit for lines whose item has a set that includes it, and the description no longer has it in brackets.
- [ ] A line whose item has no set, or whose unit is not in the set, still goes through, with the unit in brackets at the end of the description.
- [ ] If QuickBooks refused it (**Not made**), open **Show request and answer** and send me QuickBooks' exact message. Then untick the switch and send the order again; the unit goes back into the description.

## When you are done

1. In **Link page > Setup**, tick **Read-only** again and untick **Allow changes**, and Save.
2. Keep the **Company file path** set to the test file until you decide to go live.
3. Send me the notes from the checklists above. The three things I most need to hear are: **the amounts QuickBooks used for unpriced lines**, **whether the customer:job showed on each line**, and **anything QuickBooks refused** (with its message).

## Going live, later

Only after the notes above look right: change **Company file path** to the real file's path (or blank), open the real file in QuickBooks, send **one** real order first, check it in QuickBooks, and then carry on. I will remind you of this when we get there.
