# Importing files from Housecall Pro (r324)

Copies the photos and documents attached to jobs in Housecall Pro onto the same jobs in Topside. Page: **Setup > Import from Housecall Pro > Import files from Housecall Pro** (owner only).

## What it does
- Looks only at jobs already in Topside that carry a Housecall Pro job ID: **every open job, plus finished (Paid) jobs from the last 1 to 5 years** (default 2).
- Reads Housecall Pro's job list page by page (`GET /jobs?page=N&page_size=100&expand[]=attachments`), matches each job to a Topside job **by job number** (Topside keeps the export's *Job #* as the Housecall Pro ID; the API's `invoice_number` is compared with it; a number used twice is not guessed) and downloads each file straight away. The page shows how many Housecall Pro jobs were read and how many matched; if none match it shows what each numbering style looks like (digits as 9, letters as A, no real numbers). The download links are short-lived Amazon links, fetched without the API key and never stored.
- Pictures (JPEG, PNG, WEBP) are shrunk and given a thumbnail like any photo taken in the app. PDFs and other files are kept as they are (a file name with *contract*, *permit*, *receipt* or *report* in it gets that kind). Videos are skipped and counted unless the run includes them (see Videos below). Files over 30 MB are skipped and counted.
- Safe to stop and continue: each saved file keeps its Housecall Pro attachment ID, so nothing is copied twice, even across separate runs.
- Refuses to save files unless Cloudflare R2 is on (the web host's disk is only 2 GB). A **count only** run needs no storage.

## Before the first run
1. **Cloudflare R2** (photo and file storage) must be on. Checklist below.
2. **Housecall Pro API key**: in Render, open the service > Environment, add `HCP_API_KEY` = your key, and save (Render restarts the service). The key is never shown or stored by Topside.

## Cloudflare R2 checklist
1. Cloudflare dashboard > **R2 Object Storage**. You should see your bucket. Click it > **Settings**: *Public access* (the r2.dev subdomain and any custom domain) should be **off**. Topside gives people short-lived links itself.
2. R2 overview page: copy the **Account ID** (the long ID in the S3 API address `<id>.r2.cloudflarestorage.com`).
3. R2 > **Manage R2 API Tokens**: make sure a token exists with **Object Read & Write**, limited to that one bucket. The Secret Access Key is shown only once when the token is made; if it is lost, make a new token and replace the Render value.
4. Render > the service > **Environment**: all four of `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` present, with no spaces or quotes around the values. (If only some are set, Topside quietly keeps using the disk.)
5. In Topside: **Setup > Backups > Photo & file storage > Test the connection**. It should say it works.
6. Optional but wise before a big import: on the same card, **Copy older files to the bucket**, then **Free up the disk**, so the 2 GB disk is not holding photos.
7. Cost to expect: R2 includes 10 GB free, then about $0.015 per GB per month, with no charge for downloading.

## Running it
1. Pick how many years of finished jobs. Leave **Count only** ticked and press Start. It reads every job's file list and saves nothing. The result shows how many jobs have files, how many files, and how many are videos.
2. For the first real copy use the **Trial batch** box (for example 25 jobs) with the tick removed. Look at those jobs in Topside and at the MB shown, multiply by the number of jobs with files, then do the full run (it skips what the trial saved).
3. Run again with the tick removed and no trial size to copy the files. A run reads the whole Housecall Pro job list (about 400 pages), so expect several minutes even for a count. Watch progress on the page (it refreshes itself). **Stop** and **Continue** are safe at any time.
3. A summary on each run: files copied and MB, already here, videos skipped, over 30 MB, files that would not download, jobs that could not be read.

## Notes
- Housecall Pro gives no capture date for files, so imported photos have no "taken" date.
- Files attached only to a customer: none were seen (customers had no attachments in the first 50 checked).
- `python manage.py hcp_probe` (read-only) shows how the API answers, with `HCP_API_KEY` set in the window.
- Code: `core/hcp_files.py`, `core/hcp_files_views.py`, `core/templates/core/hcp_files.html`; tests in `core/tests/test_hcp_files.py`.

## Videos (r339)
Videos are skipped and counted unless the run ticks **Include videos** (with a size limit of 100, 250 or 500 MB each).
- **Count only + Include videos** reads each video link's size (a request for the first byte only; nothing is downloaded or saved) and reports how many videos there are, how many fit the limit and how many MB that is, plus how many are bigger. Use it to see the storage before copying.
- **A real run with Include videos** copies each video one at a time, streamed through a temporary file so a long clip never sits in memory. Only MP4, MOV and WEBM are kept (the kinds the app can play); a bigger or other kind is skipped and counted. A video has no preview picture.
- It is safe to run on top of the photo copy: files already here are recognised by their Housecall Pro attachment id, so only the videos are new. A video skipped earlier comes with the next video run.
- Code: `download_video`, `video_size`, `fetch_video`, `do_videos` in `core/hcp_files.py`; tests in `core/tests/test_hcp_videos.py`. Migration 0160 (`HcpFileImport.videos`, `max_video_mb`).
