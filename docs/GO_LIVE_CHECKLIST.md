# Topside go-live checklist

Tick each box as you go. The plan: **get your own eyes on it, run a one-week pilot with a few real people, then decide.** Nothing here needs a developer.

## 1. Before the pilot (this week, about an hour)
- [ ] **Restore drill.** Setup > Backups > *Run a restore drill*, at a quiet time. Wait for **Passed**. Tell Claude if it says Failed.
- [ ] **Off-site copy.** On the same page, the *Off-site copies* card shows a recent copy in the Cloudflare bucket.
- [ ] **Weekly executive summary.** Money > Report emails > *Set it up*, press *Email me a test*, read it. Do the numbers match what you know? Then *Switch on*.
- [ ] **Two-step sign-in, owners first.** Each owner and executive sets it up (My day > Two-step sign-in) and saves their recovery codes. At least **two owners** have it.
- [ ] **QuickBooks test file.** Send one subcontractor PO, and update one sent material PO. Open *Show request and answer* and send Claude what it says. Anything wrong: stop and ask.
- [ ] **Read the Privacy page** (the QuickBooks paragraph was reworded). Fix anything that isn't how you work.
- [ ] **Pick the feedback reader.** One person reads **Setup > Feedback** every day of the pilot.

## 2. Choose the pilot group (2 to 4 people)
- [ ] One **office** person, one **sales or project manager**, one **crew member on a phone**, and yourself.
- [ ] Each has a login with the right role (Setup > Employees). Ask each to sign in and finish the **welcome tour** (Getting started has *Play the welcome tour*).
- [ ] Tell them: "Use Topside for your real work this week. When something confuses you, press **Ask Topside**, then *Something confusing? Tell us*. Don't type passwords or customers' private details."

## 3. During the pilot (5 minutes a day)
- [ ] Read **Setup > Feedback**. Mark each *Seen*, then *Done* when handled, with a note.
- [ ] Keep a running list of "annoying but not urgent".
- [ ] Day 3 and day 7: ask each person the same five questions:
  1. What did you try to do that you couldn't find?
  2. What did you do twice because it didn't remember?
  3. What would you tell a new hire to ignore?
  4. Was anything faster than the old way? Slower?
  5. Would you be comfortable if everyone started tomorrow?
- [ ] End of week: open **Setup > Page usage** to see what they actually used.

## 4. Decide (end of the pilot)
**Go** if: no one lost work or data, no one was blocked for more than a day, the Feedback list has no open "something is not working", and each pilot person says yes to question 5.
- [ ] Not yet? List the blockers, ask Claude to fix them, and run another week with the same group.

## 5. Go-live week
- [ ] Decide whether to run **one last Housecall Pro import** just before the switch (customers and jobs), and who stops using Housecall Pro on which day.
- [ ] Take a manual backup (Setup > Backups > *Back up now*) the day before, and run a **restore drill** on it.
- [ ] Add everyone's login and role; send them the sign-in link and tell them to do the **welcome tour** first.
- [ ] **Two-step start date** (Setup > Branding > Sign-in security): set it at least a week out so the reminder reaches the owners, executives, bookkeepers and accountants.
- [ ] First week: read **Setup > Feedback** daily, and answer people the same day.

## 6. After go-live (week 2 to 4)
- [ ] **Retire the one-time tools** (Setup > Imports & cleanup): Import from Housecall Pro, Import HCP estimates & invoices, Merge duplicate customers, Merge job segments, Close out old imported jobs, Fix label names, Name jobs that have none, Find insurance jobs, Review job types, Find PMP jobs, Put estimators back. Take a backup first, then ask Claude to remove them in one planned change.
- [ ] **Render:** downgrade the plan back, set `HCP_FILES_WORKERS` back to 3 (or remove it). Keep `HCP_API_KEY` until the **Housecall Pro videos** are copied (Setup > Import files from Housecall Pro > tick *Include videos* with *Count only* first), then remove it.
- [ ] **Intuit:** if Topside was ever connected to QuickBooks Online, remove its authorisation in your Intuit developer account.
- [ ] **Email inbox** (Justin): connect info@ with the one-mailbox setup or forwarding, so report PDFs file themselves.
- [ ] Repeat the **restore drill monthly**; the Backups page reminds you after 35 days.

*If something goes wrong:* Setup > Backups has the latest backup; the emergency steps for two-step lockouts are in `docs/TWO_STEP.md`, and for restores in `docs/BACKUP_DRILL.md`.
