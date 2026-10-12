# Upgrading Topside's packages on purpose

`requirements.txt` pins exact versions, so a deploy never pulls in a newer package by surprise. Upgrade deliberately, a little at a time.

## When to upgrade
- A security fix is announced for Django, Pillow, gunicorn, boto3 or psycopg (check Django's security releases a couple of times a year).
- You want a feature from a newer version.
Otherwise leave it alone. Pinned and boring is good.

## How (about 30 minutes, ask Claude to do the testing part)
1. Take a backup (Setup > Backups > Back up now) and press **Test restore** on it.
2. Change ONE package's version in `requirements.txt` (or Django plus its matching django-unfold together).
3. In the project folder (with the virtual environment active): `pip install -r requirements.txt`, then `python manage.py test --parallel 4`. Everything must pass.
4. Open the app locally and look at: the sign-in page, a job, the schedule board, an estimate and the Estimates dashboard.
5. Push to the DEMO service first (or a branch) and look again before the live one.
6. Push to live. If anything is wrong, put the old version number back in `requirements.txt` and push again.

## Things to check when these change
- **django-unfold:** `core/templates/core/login.html` is a copy of Unfold's sign-in page with the two-step code box added. Compare it with `admin/login.html` inside the installed Unfold package, and copy any new changes across.
- **Django:** read its release notes for removed features; the test suite catches most breakage.
- **psycopg / PostgreSQL:** upgrade the database version only with a fresh tested backup.
- **Python itself:** the host picks it. If the host changes its default Python, rebuild and watch the first deploy.
