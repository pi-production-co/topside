"""
Estimate workflow for staff: copy the last version, and mark an estimate accepted when the customer
said yes on paper, by phone or by email (online acceptance has its own path in estimate_share.py).

Pure data layer; the pages are in core/estimate_workflow_views.py.
"""
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from . import estimates
from .models import Contract, Estimate, EstimateLine, Invoice, InvoiceLine, Job, Note

HOW = {"paper": "signed paper copy", "phone": "by phone", "email": "by email or text", "in_person": "in person"}


class WorkflowError(Exception):
    pass


def version_group(estimate):
    return list(Estimate.objects.filter(job=estimate.job, version=estimate.version).order_by("id"))


def copy_version(estimate):
    """Copies every option of this version (Good/Better/Best or the single one) as new drafts under the next
    version number, with the same lines, prices, costs, notes and tax. Nothing is sent or shared. Returns the
    copy of the estimate that was opened."""
    try:
        return _copy_version(estimate)
    except IntegrityError:
        # The job lock below makes this rare (it can't lock on SQLite); the unique version/tier rule still stops a clash, so say so plainly.
        raise WorkflowError("Someone else copied this job's estimate at the same moment. Open the job's estimates to see the new version, then try again if you still need another.")


def _copy_version(estimate):
    with transaction.atomic():
        # r367: two people copying at once both read the same highest version and both tried to make it, so the second got an error page.
        # Holding the job's row while picking the number makes the second one wait and take the next number instead.
        Job.objects.select_for_update().filter(pk=estimate.job_id).first()
        nxt = (Estimate.objects.filter(job=estimate.job).aggregate(v=Max("version"))["v"] or 0) + 1
        mine = None
        for old in version_group(estimate):
            new = Estimate.objects.create(job=old.job, version=nxt, tier=old.tier, status=Estimate.Status.DRAFT,
                                          tax_rate=old.tax_rate, notes=old.notes)
            EstimateLine.objects.bulk_create([
                EstimateLine(estimate=new, price_book_item_id=ln.price_book_item_id, description=ln.description,
                             quantity=ln.quantity, unit_price_cents=ln.unit_price_cents, unit_cost_cents=ln.unit_cost_cents,
                             sort_order=ln.sort_order)
                for ln in old.lines.all()])
            if old.pk == estimate.pk:
                mine = new
        return mine


def deposit_percent_ok(pct):
    return isinstance(pct, int) and 0 <= pct <= 100


def default_deposit_percent(estimate):
    """The usual deposit (50%) is pre-filled when marking an estimate accepted on a job over $1,000, unless the
    job already has an invoice (a deposit may have been asked for already) or uses progress billing."""
    from . import invoice_new
    from .models import Invoice

    if estimate.total_cents <= invoice_new.DEPOSIT_OVER_CENTS:
        return 0
    if Invoice.objects.filter(job=estimate.job).exists() or estimate.job.sov_lines.exists():
        return 0
    return invoice_new.DEFAULT_DEPOSIT_PCT


def accept_by_staff(estimate, user, how="paper", signer="", deposit_percent=0):
    """Marks this option accepted (the other options of its version are declined), sets the job's price and
    sold date, records a contract, moves the job to Contracted and, if asked, drafts a deposit invoice.
    Returns {"estimate", "moved", "deposit"}."""
    from .estimate_share import _contracted_stage
    from .pipeline import PipelineError, move_job

    if how not in HOW:
        raise WorkflowError("Choose how the customer accepted.")
    if not deposit_percent_ok(deposit_percent):
        raise WorkflowError("The deposit must be a whole number from 0 to 100.")
    signer = " ".join(str(signer or "").split())[:120]
    with transaction.atomic():
        group = list(Estimate.objects.select_for_update().filter(job=estimate.job, version=estimate.version))
        chosen = next((e for e in group if e.pk == estimate.pk), None)
        if chosen is None:
            raise WorkflowError("That estimate no longer exists.")
        if chosen.status == Estimate.Status.ACCEPTED:
            raise WorkflowError("This estimate is already accepted.")
        if any(e.status == Estimate.Status.ACCEPTED for e in group):
            raise WorkflowError("Another option of this estimate was already accepted.")
        if not chosen.lines.exists():
            raise WorkflowError("This estimate has no line items yet.")
        total = chosen.total_cents
        if total <= 0:
            raise WorkflowError("This estimate totals $0.00. Add prices before accepting it.")
        now = timezone.now()
        chosen.status, chosen.accepted_at, chosen.accepted_total_cents = Estimate.Status.ACCEPTED, now, total
        chosen.decided_name = signer
        chosen.save(update_fields=["status", "accepted_at", "accepted_total_cents", "decided_name", "updated_at"])
        for other in group:
            if other.pk != chosen.pk and other.status != Estimate.Status.DECLINED:
                other.status, other.declined_at = Estimate.Status.DECLINED, now
                other.save(update_fields=["status", "declined_at", "updated_at"])
        job = Job.objects.select_related("stage", "primary_contact").get(pk=chosen.job_id)
        job.contract_total_cents = total
        if not job.sold_at:
            job.sold_at = timezone.localdate()
        job.save(update_fields=["contract_total_cents", "sold_at", "updated_at"])
        Contract.objects.create(job=job, estimate=chosen, signed_at=now, signer_name=signer)
        label = chosen.get_tier_display() + " option" if chosen.tier != Estimate.Tier.SINGLE else "estimate"
        who = user.get_full_name() or user.get_username()
        Note.objects.create(job=job, author=user, body=f"{who} marked the {label} accepted ({estimates.number(chosen)}, {estimates.money(total)}), {HOW[how]}"
                                                       + (f", signed as \"{signer}\"." if signer else "."))
        deposit = None
        if deposit_percent:
            amount = total * deposit_percent // 100
            deposit = Invoice.objects.create(job=job, kind=Invoice.Kind.DEPOSIT, status=Invoice.Status.DRAFT)
            InvoiceLine.objects.create(invoice=deposit, description=f"Deposit ({deposit_percent}%)", quantity=1, unit_price_cents=amount)
        stage = _contracted_stage(job)
        moved = False
        if stage and job.stage_id != stage.pk:
            try:
                move_job(job, stage.pk)
                moved = True
            except PipelineError:
                pass
    return {"estimate": chosen, "moved": moved, "deposit": deposit}
