"""
Sales history, prospects and saved reports for the DEMO copy only (fictional people, fictional numbers).

The Housecall Pro demo files only cover about a year, so the Sales report's three-year comparison and the prospect conversion report would be thin.
This adds:
  * earlier jobs (the two years before this one, sold and finished) and, for every year, leads that never sold, each with a rep, a lead source and an accepted or declined estimate;
  * about two dozen prospects across the last months: some converted into the customers the demo already has (so conversion, days to convert and
    dollars sold show up), some not a fit, some still being vetted, a few with follow-ups due;
  * a few shared saved reports in the Report builder.
Never run on real data: the demo_reset / demo_add_pipeline commands are the only callers and they refuse unless CRM_DEMO=1. Safe to run twice.
"""
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.utils import timezone

from . import report_builder as rb
from .models import Contact, Employee, Estimate, Job, Property, Prospect, SavedReport, StageDefinition, Task, TaskTemplate, TaskTemplateItem

SOURCES = ("Website", "Canvass", "Referral", "Yard sign", "Google", "Facebook")
TYPES = ("retail", "retail", "retail", "repair", "insurance", "commercial")
FIRST = ("Alex", "Blair", "Casey", "Drew", "Emery", "Finley", "Gray", "Harper", "Jules", "Kendall", "Logan", "Morgan", "Noel", "Parker", "Quinn", "Reese", "Sage", "Tatum")
LAST = ("Archer", "Bishop", "Calloway", "Dalton", "Ellison", "Fairchild", "Granger", "Holloway", "Ingram", "Jennings", "Kearney", "Lockhart", "Mercer", "Nolan")


def _stage(key):
    return StageDefinition.objects.filter(key=key).first() or StageDefinition.objects.order_by("pk").first()


def _aware(d, hour=10):
    return timezone.make_aware(datetime(d.year, d.month, d.day, hour))


def add_history(today=None, seed=7):
    """Earlier-year jobs. Returns how many were made (0 when already there)."""
    from . import demo_seed

    today = today or timezone.localdate()
    if Job.objects.filter(hcp_id__startswith="demo-hist-").exists():
        return 0
    rnd = random.Random(seed)
    reps = list(Employee.objects.filter(role="sales").order_by("name")) or [Employee.objects.create(name="Dana Whitfield", role="sales")]
    contacts = list(Contact.objects.prefetch_related("properties").filter(properties__isnull=False).distinct().order_by("pk"))
    if not contacts:
        return 0
    made = 0
    for year, sold_n, lost_n in ((today.year - 2, 24, 13), (today.year - 1, 18, 8), (today.year, 0, 20)):
        for k in range(sold_n + lost_n):
            sold = k < sold_n
            c = contacts[rnd.randrange(len(contacts))]
            prop = c.properties.first()
            created = date(year, 1, 1) + timedelta(days=rnd.randrange(0, max(1, min(350, (today - date(year, 1, 1)).days - 12))))
            jtype = rnd.choice(TYPES)
            source = rnd.choices(SOURCES, weights=[3, 2, 3, 2, 2, 1])[0]
            rep = reps[rnd.randrange(len(reps))]
            price = rnd.randrange(65, 210) * 100 * 100 if sold else 0
            sold_at = created + timedelta(days=rnd.randrange(3, 28)) if sold else None
            done = sold_at + timedelta(days=rnd.randrange(14, 50)) if sold else None
            job = Job.objects.create(site=prop, primary_contact=c, job_type=jtype, stage=_stage("paid" if sold else "lost"), sales_rep=rep, lead_source=source,
                                     contract_total_cents=price, sold_at=sold_at, completed_at=done, hcp_id=f"demo-hist-{year}-{k}",
                                     name=f"{'Re-roof' if jtype == 'retail' else jtype.title()} {created:%Y.%m.%d}")
            Job.objects.filter(pk=job.pk).update(created_at=_aware(created))
            sent = created + timedelta(days=rnd.randrange(1, 6))
            e = Estimate.objects.create(job=job, version=1, status="accepted" if sold else "declined", sent_at=_aware(sent),
                                        accepted_at=_aware(sold_at) if sold else None, declined_at=None if sold else _aware(sent + timedelta(days=9)))
            demo_seed._lines(e, price or rnd.randrange(65, 210) * 10000)
            made += 1
    demo_seed.add_invoices(today)                       # paid invoices for the finished earlier jobs (only jobs without invoices get one)
    return made


def add_prospects(today=None, seed=11):
    """About two dozen prospects. Returns how many were made (0 when already there)."""
    today = today or timezone.localdate()
    if Prospect.objects.exists():
        return 0
    rnd = random.Random(seed)
    sold = list(Job.objects.filter(sold_at__isnull=False, sold_at__gte=today - timedelta(days=200), sales_rep__isnull=False).exclude(stage__key="lost")
                .select_related("primary_contact", "site").order_by("sold_at"))
    made = 0
    seen = set()
    for job in sold:                                    # converted: the customer the job already belongs to
        c = job.primary_contact
        if c.pk in seen or len(seen) >= 12:
            continue
        seen.add(c.pk)
        lead = max(2, rnd.randrange(3, 38))
        created = job.sold_at - timedelta(days=lead + rnd.randrange(1, 6))
        conv = _aware(min(job.sold_at - timedelta(days=1), created + timedelta(days=rnd.randrange(2, 12))))
        p = Prospect.objects.create(name=c.name, phone=c.phone, email=c.email, address=job.site.address, city=job.site.city, state=job.site.state, zip_code=job.site.zip_code,
                                    source=job.lead_source or rnd.choice(SOURCES), interest=job.job_type, status="converted", assigned_to=job.sales_rep,
                                    contact_verified=True, address_verified=True, decision_maker=True, converted_contact=c, converted_at=conv)
        Prospect.objects.filter(pk=p.pk).update(created_at=_aware(created))
        made += 1
    reps = list(Employee.objects.filter(role="sales").order_by("name"))
    plan = [("not_a_fit", 6, "Outside our service area."), ("not_a_fit", 4, "Wanted a price over the phone and went with someone cheaper."), ("not_a_fit", 3, "Renter, owner not reachable."),
            ("not_a_fit", 5, "Only wanted a repair under our minimum."), ("not_a_fit", 2, "Not the decision maker; spouse not interested."),
            ("qualified", 9, "Owner confirmed, roof is 18 years old. Ready for an estimate appointment."), ("qualified", 6, "Storm damage, adjuster visit next week."),
            ("qualified", 4, "Referred by a past customer; wants Good / Better / Best."), ("qualified", 2, "HOA approval needed, owner is working on it."),
            ("vetting", 8, "Left a voicemail twice. Confirming the address is theirs."), ("vetting", 5, "Property is a rental; asking for the owner's number."),
            ("vetting", 3, "Asked for photos of the leak."), ("contacted", 7, "Spoke briefly; call back Thursday."), ("contacted", 4, "Texted, waiting on a reply."),
            ("contacted", 2, "Wants an inspection first."), ("new", 1, ""), ("new", 1, ""), ("new", 0, "")]
    for i, (status, days_ago, note) in enumerate(plan):
        name = f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"
        ok = status in ("qualified",)
        p = Prospect.objects.create(
            name=name, phone=f"501-555-{1200 + i:04d}", email=name.lower().replace(" ", ".") + "@example.com", address=f"{100 + i * 37} {rnd.choice(('Oak', 'Maple', 'Cedar', 'Pine'))} Ln",
            city=rnd.choice(("Conway", "Little Rock", "Benton", "Cabot")), state="AR", source=rnd.choice(SOURCES), interest=rnd.choice(TYPES), status=status,
            assigned_to=reps[i % len(reps)] if reps else None, notes=note,
            follow_up_on=today + timedelta(days=(i % 5) - 1) if status in ("qualified", "vetting", "contacted", "new") else None,
            contact_verified=ok or status == "vetting", address_verified=ok, decision_maker=ok)
        Prospect.objects.filter(pk=p.pk).update(created_at=_aware(today - timedelta(days=days_ago + 1)))
        made += 1
    return made


def add_saved_reports():
    """Shared saved reports in the Report builder. Returns how many were made."""
    plans = [("Prospects to customers by source", {"subject": ["prospects"], "group": ["source"]}),
             ("Prospects to customers by estimator", {"subject": ["prospects"], "group": ["rep"]}),
             ("Unpaid invoices", {"subject": ["invoices"], "ff": ["status", "balance"], "fo": ["is", "gte"], "fv": ["sent", "0.01"], "sort": ["due"], "dir": ["asc"]}),
             ("Lost jobs, newest first", {"subject": ["jobs"], "ff": ["stage"], "fo": ["is"], "fv": ["lost"]})]
    made = 0
    for name, params in plans:
        if SavedReport.objects.filter(name=name, owner__isnull=True).exists():
            continue
        conf = rb.clean(params)
        SavedReport.objects.create(name=name, subject=conf["subject"], query=rb.to_query(conf), shared=True)
        made += 1
    return made


TASK_TEMPLATES = [
    ("Contracted: kickoff", "contracted", [("Call the customer with the schedule", 1, "sales_rep"), ("Order materials", 2, "project_manager"), ("Pull the permit", 3, "project_manager")]),
    ("Complete: wrap-up", "complete", [("Final walkthrough photos", 0, "project_manager"), ("Send the review request", 1, "sales_rep"), ("Send the final invoice", 2, "")]),
]
RECURRING_TASKS = [("Review estimates with no answer", "weekly", 2, "sales"), ("Check the truck and trailer tires", "monthly", 6, "office"), ("Renew the contractor license", "yearly", 40, "owner")]
LOOSE_TASKS = ["Call the adjuster about the supplement", "Confirm the dumpster drop", "Check the supplier's delivery window", "Follow up on the estimate", "Walk the roof before tear-off",
               "Text the customer a photo update", "Re-measure the back slope", "Get the HOA approval letter"]


def add_tasks(today=None, seed=13):
    """DEMO: two task templates (when a job is Contracted or Complete) plus tasks on open jobs: some overdue, some due today, some done. Safe to run twice. Returns how many tasks exist."""
    today = today or timezone.localdate()
    rng = random.Random(seed)
    from . import tasks as tk
    for name, key, items in TASK_TEMPLATES:
        stage = StageDefinition.objects.filter(key=key).first()
        if not stage:
            continue
        tpl, created = TaskTemplate.objects.get_or_create(name=name, defaults={"stage": stage})
        if created:
            for i, (title, days, who) in enumerate(items):
                TaskTemplateItem.objects.create(template=tpl, title=title, days_after=days, assign_to=who, sort_order=i)
    have_loose = Task.objects.filter(from_item__isnull=True, repeat="").exists()
    for title, repeat, days, role in RECURRING_TASKS:
        if not Task.objects.filter(title=title, repeat=repeat).exists():
            who = Employee.objects.filter(active=True, role=role).order_by("pk").first() or Employee.objects.filter(active=True).order_by("pk").first()
            Task.objects.create(title=title, repeat=repeat, due_on=today + timedelta(days=days), assigned_to=who)
    if have_loose:
        return Task.objects.count()

    def finish(t, days_ago):
        t.done_at = timezone.now() - timedelta(days=days_ago)
        t.save(update_fields=["done_at", "updated_at"])

    jobs = list(Job.objects.exclude(stage__key__in=("lost", "paid", "invoiced", "complete")).select_related("sales_rep", "project_manager").order_by("-pk")[:30])
    people = list(Employee.objects.filter(active=True).exclude(role__in=("crew_lead", "laborer")).order_by("pk")) or list(Employee.objects.filter(active=True))
    for job in jobs:
        for t in tk.create_from_templates(job, job.stage, today=today):
            t.due_on = today + timedelta(days=rng.choice([-5, -3, -1, 0, 0, 2, 4]))
            if t.assigned_to_id is None and people and rng.random() < 0.8:      # demo jobs often have no project manager
                t.assigned_to = rng.choice(people)
            t.save(update_fields=["due_on", "assigned_to", "updated_at"])
            if rng.random() < 0.3:
                finish(t, rng.randint(0, 5))
    crew = list(Employee.objects.filter(active=True, role__in=("crew_lead", "laborer")).order_by("pk")[:2])
    for i, job in enumerate(jobs[:16]):
        who = job.project_manager or job.sales_rep or (rng.choice(people) if people else None)
        t = Task.objects.create(title=LOOSE_TASKS[i % len(LOOSE_TASKS)], job=job, assigned_to=None if i % 7 == 6 else who, due_on=today + timedelta(days=rng.randint(-4, 9)))
        if rng.random() < 0.25:
            finish(t, rng.randint(0, 4))
    for e in crew:
        Task.objects.create(title="Check the ladders and tarps on the truck", assigned_to=e, due_on=today)
    return Task.objects.count()


HOLD_PLAN = [("insurance", "Adjuster approving the supplement", -3, 6), ("permit", "City permit review", 4, 5), ("materials", "Shingle color backordered", -2, 9),
             ("customer", "Signed contract and deposit", None, 12), ("weather", "", 3, 2), ("sub", "Gutter sub can't start until the roof is done", 8, 4)]


def add_holds(today=None, seed=17):
    """DEMO: a few open jobs marked "waiting on something" (some past their date, one with no date for a while) and one that has cleared. Safe to run twice."""
    from .models import JobHold
    if JobHold.objects.exists():
        return JobHold.objects.count()
    today = today or timezone.localdate()
    jobs = list(Job.objects.exclude(stage__key__in=("lost", "paid", "invoiced", "complete", "warranty")).order_by("-pk")[:12])
    for job, (reason, note, expect_days, ago) in zip(jobs, HOLD_PLAN):
        JobHold.objects.create(job=job, reason=reason, note=note, expected_on=None if expect_days is None else today + timedelta(days=expect_days),
                               started_at=timezone.now() - timedelta(days=ago))
    if len(jobs) > len(HOLD_PLAN):
        job = jobs[len(HOLD_PLAN)]
        JobHold.objects.create(job=job, reason="permit", note="Inspection scheduled", started_at=timezone.now() - timedelta(days=9), cleared_at=timezone.now() - timedelta(days=4))
    return JobHold.objects.count()


def add_deliveries(today=None):
    """DEMO: orders in every state (late, arriving after the crew, not placed, no date, on the way, delivered) so the Deliveries page has something to show. Safe to run twice."""
    from .models import MaterialOrder, MaterialOrderLine, ScheduleEntry, Supplier
    marker = "demo tracking"
    if MaterialOrder.objects.filter(delivery_note=marker).exists():
        return MaterialOrder.objects.filter(delivery_note=marker).count()
    today = today or timezone.localdate()
    now = timezone.now()
    jobs = list(Job.objects.exclude(stage__key__in=("lost", "paid", "invoiced", "complete", "warranty")).exclude(material_orders__isnull=False).order_by("pk")[:12])
    if len(jobs) < 6:
        return 0
    supplier = Supplier.objects.get_or_create(name="Summit Roofing Supply (demo)")[0]

    def visit(job, days):
        start = timezone.make_aware(datetime.combine(today + timedelta(days=days), datetime.min.time())) + timedelta(hours=8)
        ScheduleEntry.objects.create(job=job, kind="install", starts_at=start, ends_at=start + timedelta(hours=9))

    def order(job, status, due=None, placed_days=None, delivered_days=None, window="", conf=""):
        o = MaterialOrder.objects.create(job=job, supplier=supplier, status=status, delivery_date=due, delivery_window=window, delivery_note=marker, confirmation_no=conf,
                                         placed_at=now - timedelta(days=placed_days) if placed_days is not None else None,
                                         confirmed_at=now - timedelta(days=(placed_days or 1) - 1) if status in ("confirmed", "delivered") else None,
                                         delivered_at=now - timedelta(days=delivered_days) if delivered_days is not None else None)
        for text, qty in (("Architectural shingles (bundles)", 60), ("Synthetic underlayment (rolls)", 6), ("Ridge cap (bundles)", 10)):
            MaterialOrderLine.objects.create(order=o, description=text, quantity=Decimal(qty))
        return o

    order(jobs[0], "confirmed", due=today - timedelta(days=2), placed_days=6, window="7-10am", conf="C-48213")        # late
    visit(jobs[1], 3)
    late = order(jobs[1], "confirmed", due=today + timedelta(days=5), placed_days=4, conf="C-48377")                    # arrives after the crew
    MaterialOrder.objects.filter(pk=late.pk).update(promised_date=today + timedelta(days=1))                             # and it has slipped
    visit(jobs[2], 4)
    order(jobs[2], "draft")                                                                                             # work soon, never placed
    order(jobs[3], "placed", placed_days=4)                                                                             # placed, no date
    part = order(jobs[4], "confirmed", due=today + timedelta(days=3), placed_days=2, window="8-11am", conf="C-48402")  # on the way, and part of it already came
    from . import order_flow
    first = part.lines.order_by("pk").first()
    order_flow.receive(part, {first.pk: Decimal("40")}, None, "Truck 1 of 2", None, today)
    Supplier.objects.filter(pk=supplier.pk, email="").update(email="orders@summit-demo.example")
    order(jobs[5], "delivered", due=today - timedelta(days=3), placed_days=8, delivered_days=3, conf="C-48101")
    visit(jobs[6] if len(jobs) > 6 else jobs[5], 6)                                                                     # work coming, nothing ordered
    return MaterialOrder.objects.filter(delivery_note=marker).count()


PHASE_TEMPLATE = ("Commercial re-roof (TPO)", "commercial", [
    ("Mobilize and safety setup", 1, 0, False), ("Tear-off existing roof", 4, 0, False), ("Deck repairs and inspection", 2, 0, False), ("Insulation", 3, 0, False),
    ("TPO membrane install", 6, 0, False), ("Flashings, curbs and edges", 4, -3, False), ("Final inspection passed", 1, 0, True), ("Punch list and cleanup", 2, 0, False)])


def add_phases(today=None):
    """DEMO: a commercial phase template and project timelines on a few jobs (one running late, one finished, one not started). Safe to run twice."""
    from . import phases as ph
    from .models import JobPhase, PhaseTemplate, PhaseTemplateItem
    if JobPhase.objects.exists():
        return JobPhase.objects.count()
    today = today or timezone.localdate()
    name, kind, items = PHASE_TEMPLATE
    tpl, created = PhaseTemplate.objects.get_or_create(name=name, defaults={"job_type": kind})
    if created:
        for i, (title, days, lag, ms) in enumerate(items):
            PhaseTemplateItem.objects.create(template=tpl, name=title, days=days, lag_days=lag, milestone=ms, sort_order=i)
    jobs = list(Job.objects.filter(job_type="commercial").exclude(stage__key__in=("lost", "paid")).order_by("pk")[:3])
    if len(jobs) < 3:
        jobs += list(Job.objects.exclude(pk__in=[j.pk for j in jobs]).exclude(stage__key__in=("lost", "paid", "invoiced", "complete")).order_by("-pk")[:3 - len(jobs)])
    plans = [(-16, [100, 100, 100, 70, 20, 0, 0, 0]),       # running: insulation is behind, the membrane has barely started
             (8, [0] * 8),                                  # starts next week
             (-34, [100] * 8)]                              # finished
    from . import timeline_share
    from .models import Employee
    crews = list(Employee.objects.filter(active=True, role__in=("crew_lead", "laborer")).order_by("pk")[:3])
    crews = crews or list(Employee.objects.filter(active=True).order_by("pk")[:2])
    for job, (offset, progress) in zip(jobs, plans):
        start = ph.workday(today + timedelta(days=offset))
        made = ph.apply_template(job, tpl, start)
        for p in made:
            if crews and not p.milestone and ("Tear" in p.name or "membrane" in p.name or "Flash" in p.name):
                p.crew.set(crews[:2])
        if job is jobs[0]:
            timeline_share.turn_on(job)
        for p, pct in zip(made, progress):
            ph.set_percent(p, pct, today=p.start_on if pct else today)
            if pct == 100:
                JobPhase.objects.filter(pk=p.pk).update(actual_end=p.end_on)
    return JobPhase.objects.count()


def add_inspections(today=None):
    """DEMO: two inspections, one finished with notes and one half done. Safe to run twice."""
    from . import inspections as ins
    from .models import Employee, Inspection
    if Inspection.objects.filter(created_by__isnull=True, findings__startswith="Demo").exists() or Inspection.objects.filter(areas__notes__startswith="Demo").exists():
        return Inspection.objects.count()
    jobs = list(Job.objects.exclude(stage__key__in=("lost",)).order_by("pk")[:2])
    who = Employee.objects.filter(active=True, role__in=("sales", "pm", "owner")).order_by("pk").first()
    done = [("Roof surface", "damaged", "Demo: hail hits across the south and west slopes, about 12 per test square. Granule loss exposing the mat."),
            ("Ridge and hips", "fair", "Demo: ridge cap sealed but two tabs lifted near the east hip."),
            ("Flashing and chimneys", "poor", "Demo: step flashing at the chimney is rusted and pulling away. Needs replacing."),
            ("Gutters and drainage", "fair", "Demo: dents in the front gutter from hail. Downspouts clear."),
            ("Decking and attic", "good", "Demo: no soft spots. Attic dry, no daylight.")]
    for n, job in enumerate(jobs):
        insp = ins.start(job, type("U", (), {"pk": None})())
        insp.inspector = who
        insp.save(update_fields=["inspector"])
        areas = {a.name: a for a in insp.areas.all()}
        rows = done if n == 0 else done[:2]
        for name, cond, notes in rows:
            ins.save_area(areas[name], cond, notes)
        if n == 0:
            ins.save_summary(insp, "Demo: Storm damage on the south and west slopes is consistent with the March hail. Recommend full replacement; flashing at the chimney should be redone either way.",
                             "Demo: 12 hail hits per test square on the south slope, 9 on the west. Photos taken of each test square.")
            ins.set_complete(insp, True)
    return Inspection.objects.count()


def add_change_orders():
    """DEMO: on two jobs that are under way, one approved change order (decking) and one waiting for the customer. Safe to run twice."""
    from decimal import Decimal

    from . import change_orders as co
    from .models import ChangeOrder
    if ChangeOrder.objects.exists():
        return ChangeOrder.objects.count()
    jobs = list(Job.objects.filter(stage__key="in_progress", contract_total_cents__gt=0).order_by("pk")[:2])
    for n, job in enumerate(jobs):
        first = co.create(job, "Replace rotted decking", None, "Demo: soft plywood found under the old shingles on the north slope. Replacing about 8 sheets.")
        co.save(first, first.title, first.reason, "0", 0, None, co.parse_lines(["Plywood decking, 4x8 sheet (installed)", "Extra labor"], ["8", "1"], ["95.00", "250.00"]))
        if n == 0:
            co.make_live(first)
            co.approve(first, "phone", "Demo Customer")
        else:
            co.make_live(first)
    return ChangeOrder.objects.count()


def add_mentions_and_deps():
    """DEMO: a job note that @mentions someone, and two tasks where the second waits for the first. Safe to run twice."""
    from . import tasks as task_rules
    from .models import Employee, Note, Task
    if Task.objects.filter(title="Order materials (demo)").exists():
        return 0
    job = Job.objects.filter(stage__key="in_progress").order_by("pk").first() or Job.objects.order_by("pk").first()
    emps = list(Employee.objects.filter(active=True, role__in=("pm", "sales", "owner", "dispatcher")).order_by("pk")[:2])
    if not job or not emps:
        return 0
    first = Task.objects.create(title="Order materials (demo)", job=job, assigned_to=emps[0], due_on=timezone.localdate() + timedelta(days=1))
    second = Task.objects.create(title="Confirm install crew (demo)", job=job, assigned_to=emps[-1], due_on=timezone.localdate() + timedelta(days=2))
    task_rules.set_blockers(second, [first.pk])
    token = "".join(ch for ch in emps[-1].name if ch.isalpha())
    Note.objects.create(job=job, body=f"Demo: @{token} the customer wants a call before we start. Materials are ordered once the deck repair is priced.")
    return 2


def add_portal():
    """DEMO: turn the customer portal on for the job that has the most shared items. Safe to run twice."""
    from . import portal
    if Job.objects.filter(portal_token__isnull=False).exists():
        return 0
    job = Job.objects.filter(change_orders__share_token__isnull=False).order_by("pk").first() or Job.objects.filter(stage__key="in_progress").order_by("pk").first()
    if job:
        portal.turn_on(job)
        return 1
    return 0


def add_names_and_pmp():
    """DEMO: an apartment complex saved under a first name only (for the business-names review page) and a gutter-cleaning (PMP) job. Safe to run twice."""
    from .models import Contact, Property, StageDefinition
    if Contact.objects.filter(name="Willow").exists():
        return 0
    c = Contact.objects.create(name="Willow", phone="(501) 555-0177", source="Demo")
    site = Property.objects.create(contact=c, address="400 Willow Creek Dr", city="North Little Rock", state="AR", zip_code="72116")
    Job.objects.create(site=site, primary_contact=c, name="Gutter cleaning", job_type=Job.JobType.COMMERCIAL, stage=StageDefinition.objects.get(key="lead") if StageDefinition.objects.filter(key="lead").exists() else StageDefinition.objects.order_by("sort_order").first())
    first = Job.objects.exclude(primary_contact=c).order_by("pk").first()
    if first:
        Job.objects.create(site=first.site, primary_contact=first.primary_contact, name="Gutter cleaning", job_type=Job.JobType.PMP, stage=first.stage)
    return 2
