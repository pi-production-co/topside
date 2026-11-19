# The backup restore drill (r349)

A backup nobody has restored is a hope, not a backup. The drill proves, on a schedule, that a backup can really be turned back into a working Topside.

## 1. Every month: the button (2 minutes of your time)
**Setup > Backups > Restore drill > Run a restore drill on the newest backup.**
It loads the newest backup into a brand-new scratch database, checks that every kind of record came back in the right number and that no link between records is broken, then deletes the scratch copy. It takes a few minutes and you can leave the page: it shows the result when it is done (Passed with the record counts, or Failed with the reason). Nobody waits and nothing live is touched: the drill runs in a **separate process whose only database is the scratch file**, so it cannot read or change the live database.

Topside reminds you if it has been more than 35 days (or never, or the last drill failed): a red number on the Setup hub's Backups card, a line on the Backups page, and a line in the weekly executive summary.

Run it at a quiet time. Building the scratch copy uses the server's CPU for a minute or two, so pages can feel a little slower while it runs.

## 2. Every few months: a drill off the server (the "Render is gone" test)
This proves a backup works on a computer that has nothing to do with Render.
1. **Setup > Backups**: download the newest backup zip (or the newest copy in your Cloudflare bucket).
2. On a computer with Topside's code (the project folder), run
   `python manage.py verify_backup path\to\crm-backup-YYYYMMDD-HHMMSS.zip`
   It prints **DRILL PASSED** with the number of records, or **DRILL FAILED** with the reason. It never touches that computer's own database.
3. For a full "can I actually use it" check, restore into a scratch copy of the app on that computer: `python manage.py restore_db <zip>` (this one replaces that computer's database, so do it in a spare copy of the project folder), start it with `python manage.py runserver`, sign in, and look at a few customers, jobs and invoices you know.

## What a drill does NOT prove
- **Photos and files.** With Cloudflare R2 on, photos and documents live in the bucket, not in the backup. A drill proves the database. Check the bucket separately (Backups > Photos and files > Test the connection) and consider versioning on the bucket.
- **That a copy exists somewhere else.** Backups are kept on the server's disk. Make sure the **Off-site copies** card on the Backups page shows a recent copy in the bucket, so a lost server does not take the backups with it.
- **The hosting provider's own database backups.** In the Render dashboard, check what your PostgreSQL plan keeps and for how long. It is a second, independent safety net.
- **Restore speed at full size.** The drill reports how long it took; a much larger database will take longer, and a real restore also copies photos.

## If the drill fails
Read the reason on the Backups page. Common ones: the backup file is damaged (take a new one and drill again), or the numbers did not match (a kind of record did not load back; send the message to Claude). Do not rely on a backup that failed its drill: make a new one and drill it.

## How a real emergency restore goes (for reference)
1. Stop the site (or put it in maintenance) so nobody types new data.
2. In Render's Shell: `python manage.py restore_db crm-backup-YYYYMMDD-HHMMSS.zip` (it makes a safety backup of what is there first).
3. Redeploy so migrations match, check a few customers and invoices, then reopen.
4. Everyone's entries since that backup are gone, so tell the team what time the data is from.

## Code
`core/backup.py` (`drill_restore`), `core/management/commands/drill_worker.py` (runs inside the scratch process), `core/restore_drill.py` (runs, records and reminders), `RestoreTest`, `verify_backup`; tests in `core/tests/test_restore_drill.py`.
