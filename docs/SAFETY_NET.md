# The safety net: tests before the live site changes (r343)

## What it is
Every push to `main` now starts a **Tests** run on GitHub (`.github/workflows/tests.yml`). It installs Topside on a clean computer, runs the Django checks, makes sure no database change was forgotten (`makemigrations --check`), and then runs the whole test suite (about 3,600 tests, a few minutes), twice side by side: on PostgreSQL, like the live site, and on SQLite, like a copy on your own computer (r369). Both must pass. A green tick on the commit means all of it passed. A red cross means something broke, with the failing test shown in the run's log.

By itself this only *warns*. Render still deploys every push as before, so the next step makes Render wait for the green tick.

## Make Render wait for the check (one-time, in Render)
1. Render dashboard > the web service (`roofing-crm`) > **Settings** > **Build & Deploy**.
2. Find **Auto-Deploy** and change it from "On Commit" to **After CI Checks Pass**.
3. Save. From then on a push that fails its tests is **not** deployed; fix it and push again. A push whose tests pass deploys as usual (a few minutes later than before, because it waits for the run).

If the check ever fails for a reason that has nothing to do with the code (GitHub having a bad day), the same setting page can switch Auto-Deploy back to On Commit, or you can use **Manual Deploy** on the service.

## Reading a run
GitHub > the repository > **Actions** > the newest "Tests" run. Each step is listed; the failing one is expanded with the message. The commit list also shows the tick or cross beside each commit.

## Later (not done)
A second "staging" copy of the site where changes are tried before the live one would add a further layer. The check above catches mistakes in the code; staging would also catch "it works but looks wrong".
