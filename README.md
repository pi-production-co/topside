# Roofing CRM

In-house job management for a roofing company: Django + admin first, custom screens later.

## Run it

```bash
pip install django
python manage.py migrate
python manage.py seed_stages        # default pipeline stages (safe to re-run)
python manage.py createsuperuser
python manage.py runserver          # http://127.0.0.1:8000/admin/
```

SQLite is used on your own computer. On the web host the app uses PostgreSQL: it switches
automatically when the `DATABASE_URL` environment variable is set (see `render.yaml`).
`manage.py backup_db --portable` makes a backup that loads into either database
(`manage.py restore_db FILE`), which is how the data moves from SQLite to Postgres.

## Design rules baked into the models

- **Money is integer cents.** No floats anywhere.
- **Snapshot, don't reference, rates and costs.** `TimeEntry.hourly_rate_cents`,
  `EstimateLine.unit_cost_cents`, `MaterialOrderLine.unit_cost_cents` are copied at
  creation so a raise or price-book change never rewrites old job costs.
- **No stored balances.** `Invoice.balance_cents` is total minus payments, computed.
- **Job = project, ScheduleEntry = visit.** Multi-day, multi-crew work is several entries.
- **Stage history is append-only** (`JobStageHistory`), written by the admin on every change.
- **Stages are data**, editable in the admin (`StageDefinition`), and track-aware
  (insurance-only stages don't apply to retail jobs).
- **Insurance is its own table** (`InsuranceClaim` + dated `ClaimAmount` rows) so supplements
  are a history, not an overwritten number.
- **Single tenant.** No `company_id`.

## Labor

- **In-house (hourly):** crews clock in through Housecall Pro. `TimeEntry` rows are meant to
  arrive by import (`source="hcp_import"`, `external_id` makes re-imports idempotent). Match
  people via `Employee.hcp_id` and jobs via `Job.hcp_id`. Entries need approval
  (admin action) and job costing flags any that are unapproved.
- **Subs (per square):** `SubWorkOrder` holds agreed vs. final (as-built) squares; payouts and
  chargebacks live in `SubPayment`.

## Job costing

`Job.cost_summary()` returns contract total, collected, materials, in-house labor, sub labor,
total cost, and margin. It is shown read-only on each job in the admin.

## Suggested build order

1. **Data in:** enter ~10 real jobs by hand in the admin; fix whatever feels wrong in the model.
2. **HCP time import:** a management command that reads a Housecall Pro time export (needs a
   sample file to get the columns right) into `TimeEntry`.
3. **Dispatch board:** a custom page over `ScheduleEntry` (week view by crew, drag to reschedule,
   conflict highlighting using `ScheduleEntry.conflicts()`).
4. **Pipeline board:** Kanban over `Job.stage`, filtered by job type.
5. **Estimates to PDF**, fed by `MeasurementReport` numbers and the price book.
6. **Photo upload for crews** (mobile-friendly web page writing `JobFile`).
7. **Payments** (Stripe) and **QuickBooks sync**, if needed.
8. **HCP data migration** (customers, properties, open jobs), then run both systems in parallel.

## Deliberately not built

Payroll (export approved hours instead), 1099 filing (export per-sub annual totals),
commission (add a `commission_rules` table once the rules are known; all inputs already exist),
multi-tenancy, customer portal, online booking.
