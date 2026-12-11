"""
Roofing company CRM: core data model.

Conventions
-----------
* Money is stored as integer cents. Never floats.
* Rates and costs are *snapshotted* onto the rows that use them (time entries,
  estimate lines, material order lines) so later price changes never rewrite
  history.
* There is no mutable "balance" column anywhere. Balances are computed from
  invoices minus payments.
* Single tenant on purpose: there is no company_id.
"""
import string
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.utils import timezone

from . import branding, people_photos


REMINDER_FIELDS = ("first_name", "company", "kind", "day", "time", "address")
REMINDER_DEFAULT = "Hi {first_name}, this is {company}. A reminder that your {kind} is scheduled for {day} starting around {time} at {address}. Reply STOP to opt out."
REVIEW_FIELDS = ("first_name", "company", "link")
REVIEW_DEFAULT = "Hi {first_name}, thank you for choosing {company}! If you were happy with our work, would you take a minute to leave us a review? It really helps a small business: {link}"


def cents(**kwargs):
    """Integer-cents money column."""
    kwargs.setdefault("default", 0)
    return models.BigIntegerField(**kwargs)


class Timestamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


# --------------------------------------------------------------------------
# Lookups
# --------------------------------------------------------------------------
class StageDefinition(Timestamped):
    """Editable job pipeline stages (no migration needed to add or reorder)."""

    class AppliesTo(models.TextChoices):
        RETAIL = "retail", "Not insurance"            # r396: the office never says Retail
        INSURANCE = "insurance", "Insurance"
        BOTH = "both", "Both"

    key = models.SlugField(unique=True)
    label = models.CharField(max_length=80)
    sort_order = models.PositiveSmallIntegerField(default=0)
    applies_to = models.CharField(max_length=10, choices=AppliesTo.choices, default=AppliesTo.BOTH)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self):
        return self.label


# --------------------------------------------------------------------------
# People and places
# --------------------------------------------------------------------------
class Contact(Timestamped):
    class Channel(models.TextChoices):
        SMS = "sms", "Text"
        CALL = "call", "Call"
        EMAIL = "email", "Email"

    name = models.CharField(max_length=200, help_text="For a business, the business name.")
    contact_person = models.CharField(max_length=200, blank=True, help_text="For a business: the person you deal with.")
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    merge_reviewed = models.BooleanField(default=False, editable=False, help_text="The office looked at this customer on the merge page and said it is not a duplicate.")
    name_reviewed = models.BooleanField(default=False, editable=False, help_text="The office looked at this name on the business-names review page and it is fine as it is.")
    qb_name_kept = models.CharField(max_length=300, blank=True, editable=False, help_text="r409: the QuickBooks name the office chose not to use for this customer. If QuickBooks' name changes, it is offered again.")
    back_to_prospect_at = models.DateTimeField(null=True, blank=True, editable=False, help_text="Set when this customer did not go ahead and was moved back to the prospect list. They stay here for history.")
    preferred_contact = models.CharField(max_length=10, choices=Channel.choices, default=Channel.CALL)          # r396: Call unless they say otherwise
    no_review = models.BooleanField("Do not ask for reviews", default=False, help_text="Never send this customer a review request.")
    no_deposit_link = models.BooleanField("Do not send deposit links automatically", default=False, help_text="Someone asks for the deposit in person.")
    sms_opt_out = models.BooleanField("Do not text", default=False, help_text="Ticked for you if they reply STOP.")
    sms_consent_at = models.DateTimeField("Agreed to texts on", null=True, blank=True, help_text="Filled in for you.")
    sms_consent_how = models.CharField("How they agreed", max_length=10, blank=True, choices=[("web", "Text sign-up page"), ("verbal", "Said yes out loud"), ("written", "Signed or ticked a form"), ("reply", "Replied YES to a text")])
    sms_ask_sent_at = models.DateTimeField("Asked by text on", null=True, blank=True, editable=False)       # r401: the one text asking them to agree
    source = models.CharField(max_length=100, blank=True, help_text="Referral, canvass, Roofr, ...")
    hcp_id = models.CharField(max_length=100, blank=True, help_text="Housecall Pro customer ID")
    qbo_id = models.CharField(max_length=30, blank=True, editable=False, help_text="This customer's id in QuickBooks, once Topside has found or made them there.")

    def __str__(self):
        return self.name

    @property
    def greeting_name(self):
        """The first name for 'Hi ...' in texts and emails: the contact person for a business, otherwise the customer's own first name."""
        return ((self.contact_person or self.name or "").split(" ")[0]) or "there"


class ContactPerson(Timestamped):
    """r393: another person to reach at a customer, with their own role and numbers. A business often has several: someone in accounting, the person on site,
    a maintenance manager. The customer's own Contact person, phone and email stay the main ones (texts and emails still go there)."""
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="people")
    name = models.CharField(max_length=200)
    role = models.CharField(max_length=80, blank=True, help_text="Accounting, On-site contact, Maintenance manager, Property manager...")
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    notes = models.CharField(max_length=300, blank=True, help_text="Best time to call, extension, what to send them...")

    class Meta:
        ordering = ["pk"]
        verbose_name = "point of contact"
        verbose_name_plural = "other points of contact"

    def __str__(self):
        return f"{self.name} ({self.role})" if self.role else self.name


class TextSignup(Timestamped):
    """One use of the public text sign-up page: who, from where, what they agreed to, and whether the confirmation text went out. Kept as proof of consent and to limit abuse."""
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="text_signups")
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=20)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    consent_text = models.TextField()
    confirmation = models.CharField(max_length=20, blank=True, help_text="sent, failed, blocked, already_sent or not_set_up")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} {self.phone}"


class Property(Timestamped):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="properties")
    address = models.CharField(max_length=200)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=2, blank=True)
    zip_code = models.CharField(max_length=10, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    # r400: where Google's nearest street photo was taken and which way to face the house (core/streetview.py). street_for is the position
    # these were worked out for; when the property's position changes they are looked up again.
    street_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True, editable=False)
    street_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True, editable=False)
    street_heading = models.SmallIntegerField(null=True, blank=True, editable=False)
    street_state = models.CharField(max_length=8, blank=True, default="", editable=False, help_text="ok, none (no street photos here), or empty (not looked up yet)")
    street_for = models.CharField(max_length=40, blank=True, default="", editable=False)
    notes = models.TextField(blank=True, help_text="Gate code, dogs, access notes...")

    class Meta:
        verbose_name_plural = "properties"

    def __str__(self):
        return f"{self.address}, {self.city}".strip(", ")


class ContactAlias(Timestamped):
    """A Housecall Pro customer id that now belongs to another customer, because the two were merged. Imports look here so a merged-away customer is never made again."""

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="aliases")
    hcp_id = models.CharField(max_length=100, unique=True)
    old_name = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.old_name or self.hcp_id} -> {self.contact}"


class Building(Timestamped):
    """One building at an address (Building C at an apartment complex, the gym at a college). Jobs can optionally point at one."""

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="buildings")
    name = models.CharField(max_length=120, help_text="How the office says it: Building C, Clubhouse, Gym, Unit 4-6.")
    notes = models.TextField(blank=True, help_text="Roof type, access, anything worth knowing about this building.")

    class Meta:
        ordering = ["property_id", "name"]
        constraints = [models.UniqueConstraint(fields=["property", "name"], name="uniq_building_name_per_property")]

    def __str__(self):
        return f"{self.name} ({self.property})"


class Employee(Timestamped):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        EXECUTIVE = "executive", "Executive"
        OFFICE = "office", "Office"
        DISPATCHER = "dispatcher", "Dispatcher"
        SALES = "sales", "Sales"
        PROJECT_MANAGER = "pm", "Project manager"
        WAREHOUSE = "warehouse", "Warehouse"
        MARKETING = "marketing", "Marketing director"
        BOOKKEEPER = "bookkeeper", "Bookkeeper"
        ACCOUNTANT = "accountant", "Accountant"
        CREW_LEAD = "crew_lead", "Crew lead"
        LABORER = "laborer", "Laborer"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    name = models.CharField(max_length=200)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.LABORER)
    extra_roles = models.CharField(max_length=200, blank=True, default="", help_text="Other roles this person also has, as role keys separated by commas. Set it on the employee page (Also has these roles). The role above stays the main one.")
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    active = models.BooleanField(default=True)
    qb_rep = models.CharField("QuickBooks rep initials", max_length=5, blank=True, help_text="This person's Rep initials in QuickBooks Desktop (the Rep column on a customer or job). Used to fill in Estimators from QuickBooks (r395).")
    photo = models.FileField("Picture", upload_to="people/%Y/%m/", blank=True, validators=[people_photos.validate_photo], help_text="Optional. Any JPG, PNG or WebP; it is cut to a small square. Shown in the top corner when this person is signed in, and in the Employees list.")
    hcp_id = models.CharField(max_length=100, blank=True, help_text="Housecall Pro employee ID (matches time imports)")
    task_email = models.BooleanField("Email me my task list", default=True, help_text="A morning email with this person's overdue and due-today tasks, when task reminders are on (Setup > Branding). Uses the email above, or their login's email.")
    uses_time_clock = models.BooleanField("Uses the time clock", default=False, help_text="Tick for hourly office staff: they get Clock in / Clock out on the dashboard (as Office time). "
                                          "Crew always have the clock on My day and Field mode, ticked or not.")
    task_text = models.BooleanField("Text me my task list", default=False, help_text="A short morning text to the phone number above. Tick it only for someone who asked for it; they can reply STOP at any time. Needs a Twilio number.")

    def __str__(self):
        return self.name

    # --- more than one role (Office and Bookkeeper, say). The role above is the main one: it names the person and decides schedule lanes. The
    # extra roles add what those roles may see and do (a login is in every one of its role groups, so permissions are simply combined). ---
    @property
    def extra_role_list(self):
        valid = dict(self.Role.choices)
        seen = dict.fromkeys(x.strip() for x in (self.extra_roles or "").split(","))
        return [r for r in seen if r in valid and r != self.role]

    @property
    def all_roles(self):
        return [self.role] + self.extra_role_list

    def has_role(self, *roles):
        return any(r in self.all_roles for r in roles)

    @property
    def roles_label(self):
        names = dict(self.Role.choices)
        return ", ".join(names[r] for r in self.all_roles)

    @classmethod
    def with_role(cls, role):
        """Everyone who has the role, as their main role or as an extra one."""
        return cls.objects.filter(models.Q(role=role) | models.Q(extra_roles__regex=rf"(^|,)\s*{role}\s*(,|$)"))



class EmployeePayRate(Timestamped):
    """No longer used (r332): pay is kept in QuickBooks. The rows are kept so nothing is lost; no page shows them and no cost is worked out from them."""
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="pay_rates")
    hourly_rate_cents = cents()
    effective_from = models.DateField()

    class Meta:
        ordering = ["-effective_from"]

    def __str__(self):
        return f"{self.employee} ${self.hourly_rate_cents / 100:.2f}/hr from {self.effective_from}"


class Crew(Timestamped):
    name = models.CharField(max_length=100)
    lead = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="led_crews")
    members = models.ManyToManyField(Employee, blank=True, related_name="crews")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Subcontractor(Timestamped):
    company = models.CharField(max_length=200)
    trade = models.CharField(max_length=100, blank=True, help_text="Roofing, gutters, ...")
    contact_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    default_rate_per_square_cents = cents()
    w9_on_file = models.BooleanField(default=False)
    coi_expires_on = models.DateField(null=True, blank=True, help_text="Certificate of insurance expiry")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.company


SUB_DOC_TYPES = {".pdf", ".png", ".jpg", ".jpeg", ".heic", ".doc", ".docx"}
SUB_DOC_MAX = 15 * 1024 * 1024


def _check_sub_doc(f):
    import os
    from django.core.exceptions import ValidationError
    if os.path.splitext(f.name)[1].lower() not in SUB_DOC_TYPES:
        raise ValidationError("Upload a PDF, a photo (png, jpg, heic) or a Word file.")
    if f.size > SUB_DOC_MAX:
        raise ValidationError("That file is over 15 MB.")


class SubDocument(Timestamped):
    """A copy of a paper a subcontractor gave us: W-9, certificate of insurance, license, signed agreement (r197).
    Files live under sub_docs/, which only people who may see subcontractors can open (views.media_file)."""
    class Kind(models.TextChoices):
        W9 = "w9", "W-9"
        INSURANCE = "insurance", "Certificate of insurance"
        LICENSE = "license", "License"
        AGREEMENT = "agreement", "Signed agreement"
        OTHER = "other", "Other"

    subcontractor = models.ForeignKey(Subcontractor, on_delete=models.CASCADE, related_name="documents")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.W9)
    file = models.FileField(upload_to="sub_docs/%Y/%m/", validators=[_check_sub_doc])
    expires_on = models.DateField(null=True, blank=True, help_text="For insurance and licenses: the day it runs out.")
    note = models.CharField(max_length=300, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, editable=False)

    class Meta:
        ordering = ["subcontractor", "kind", "-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} - {self.subcontractor}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        sub = self.subcontractor           # keep the sub's quick flags in step with the papers on file
        changed = []
        if self.kind == self.Kind.W9 and not sub.w9_on_file:
            sub.w9_on_file = True
            changed.append("w9_on_file")
        if self.kind == self.Kind.INSURANCE and self.expires_on and (not sub.coi_expires_on or self.expires_on > sub.coi_expires_on):
            sub.coi_expires_on = self.expires_on
            changed.append("coi_expires_on")
        if changed:
            sub.save(update_fields=changed + ["updated_at"])


# --------------------------------------------------------------------------
# The job
# --------------------------------------------------------------------------
class Job(Timestamped):
    # r396: the form no longer shows this. People pick a Job type (Work type below: Re-roof, Repair, General construction, PMP),
    # Residential or Commercial, and Insurance claim; this is worked out from those (core/job_class.job_type_for) and still decides
    # the stages, the insurance steps and whether materials are needed. "retail" is kept as the stored value but never shown as Retail.
    class JobType(models.TextChoices):
        RETAIL = "retail", "Re-roof"
        INSURANCE = "insurance", "Insurance"
        REPAIR = "repair", "Repair"
        CONSTRUCTION = "construction", "General construction"
        COMMERCIAL = "commercial", "Commercial"
        PMP = "pmp", "PMP"

    job_number = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    site = models.ForeignKey(Property, on_delete=models.PROTECT, related_name="jobs")
    building = models.ForeignKey("Building", null=True, blank=True, on_delete=models.SET_NULL, related_name="jobs",
                                 help_text="Optional.")
    primary_contact = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="jobs")
    name = models.CharField("Job name", max_length=100, blank=True,
                            help_text="Filled in for you. QuickBooks uses the same name.")
    job_type = models.CharField(max_length=12, choices=JobType.choices, default=JobType.RETAIL)
    # Reporting labels, kept apart from Job type (which still drives stages, insurance steps and names). Blank until someone fills them in
    # (Reports > Review job types helps do it in bulk).
    class WorkType(models.TextChoices):
        REROOF = "reroof", "Re-roof"
        REPAIR = "repair", "Repair"
        CONSTRUCTION = "construction", "General construction"
        PMP = "pmp", "PMP"
        EMERGENCY = "emergency", "Emergency tarp"       # r405: always $500, and its visit goes first on the crew's day (core/job_class.py)

    class CustomerType(models.TextChoices):
        RESIDENTIAL = "residential", "Residential"
        COMMERCIAL = "commercial", "Commercial"

    work_type = models.CharField("Job type", max_length=14, choices=WorkType.choices, blank=True)         # r396: what the office calls Job type
    customer_type = models.CharField("Customer type", max_length=12, choices=CustomerType.choices, blank=True)
    is_callback = models.BooleanField("Callback", default=False, help_text="We went back to fix our own work.")
    callback_cost_cents = cents(verbose_name="Callback cost", help_text="What it cost us.")
    close_confidence = models.PositiveSmallIntegerField(null=True, blank=True, editable=False, help_text="The estimator's latest guess (percent) that this job will be sold. See core/close_forecast.py.")
    close_confidence_at = models.DateTimeField(null=True, blank=True, editable=False)
    needs_materials = models.BooleanField("Needs materials", default=True, help_text="Untick if nothing needs ordering.")
    stage = models.ForeignKey(StageDefinition, on_delete=models.PROTECT, related_name="jobs")
    sales_rep = models.ForeignKey(Employee, verbose_name="Estimator", null=True, blank=True, on_delete=models.SET_NULL, related_name="sold_jobs")
    project_manager = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="managed_jobs")
    lead_source = models.CharField(max_length=100, blank=True)
    heads_up = models.CharField("Heads-up", max_length=300, blank=True, help_text="Shown to everyone going to this job, like \"Call before arriving\".")
    qbo_cost_cents = models.BigIntegerField(null=True, blank=True, editable=False, help_text="Actual job cost from the QuickBooks Job Profitability report (replaces what Topside adds up when set)")
    qbo_cost_as_of = models.DateField(null=True, blank=True, editable=False)
    qbo_detail = models.JSONField(null=True, blank=True, editable=False, help_text="Cost split (cents) from this job's QuickBooks Job Profitability Detail report")
    contract_total_cents = cents()
    sold_at = models.DateField(null=True, blank=True)
    completed_at = models.DateField(null=True, blank=True)
    hcp_id = models.CharField(max_length=100, blank=True, help_text="Housecall Pro job ID")
    photos_ok = models.BooleanField("OK to show photos", default=False, help_text="The homeowner said we may show photos of their home in our marketing. Nothing is posted without this.")
    photos_ok_on = models.DateField("OK to show photos on", null=True, blank=True, editable=False)
    photos_ok_by = models.CharField(max_length=150, blank=True, editable=False)
    qbo_id = models.CharField(max_length=30, blank=True, editable=False, help_text="This job's sub-customer id in QuickBooks (invoices are filed under it).")
    qbo_notes_hash = models.CharField(max_length=40, blank=True, editable=False)
    qbo_notes_error = models.CharField(max_length=300, blank=True, editable=False)
    qbo_notes_synced_at = models.DateTimeField(null=True, blank=True, editable=False)
    retainage_pct = models.DecimalField("Retainage %", max_digits=4, decimal_places=1, default=10, editable=False, help_text="Held back from each progress-billing application until released (core/pay_apps.py).")

    # The customer's private link to the project timeline (see core/timeline_share.py). No token means no link. The token is a secret.
    timeline_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    portal_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False, help_text="The customer's one link to everything shared on this job (core/portal.py).")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.job_number or 'new'} {self.name + ' ' if self.name else ''}{self.site}"

    @property
    def no_materials(self):
        """True for work that needs nothing ordered: a PMP job, or any job with Needs materials unticked."""
        return self.job_type == self.JobType.PMP or not self.needs_materials

    @property
    def track(self):
        """Which stage track applies: insurance jobs use extra stages."""
        return "insurance" if self.job_type == self.JobType.INSURANCE else "retail"

    @property
    def is_insurance(self):
        return self.job_type == self.JobType.INSURANCE

    @property
    def type_label(self):
        """r396: what the office calls the Job type ("Re-roof", "PMP"), with " · Insurance" for an insurance claim."""
        if not self.work_type:
            return self.get_job_type_display()
        return self.get_work_type_display() + (" · Insurance" if self.is_insurance else "")

    def clean(self):
        if self.building_id and self.site_id and self.building.property_id != self.site_id:
            raise ValidationError({"building": "That building belongs to a different address. Pick one at this job's address, or leave it empty."})
        if self.stage_id and self.stage.applies_to not in ("both", self.track):
            raise ValidationError({"stage": f"'{self.stage}' does not apply to {self.get_job_type_display()} jobs."})
        if self.pk and self.stage_id:
            was = Job.objects.filter(pk=self.pk).values_list("stage_id", flat=True).first()
            if was is not None and was != self.stage_id:
                from . import checklists
                held = checklists.blocker_message(self, self.stage)
                if held:
                    raise ValidationError({"stage": held})

    def save(self, *args, **kwargs):
        is_new = not self.pk
        if not self.pk and not (self.name or "").strip():
            from . import job_names
            self.name = job_names.suggest(self.job_type, work_type=self.work_type)            # a new job starts with the usual name; existing jobs are never renamed
        if is_new:
            from . import job_class
            job_class.fill_new_job(self)                            # only what the old job type settles for sure
        super().save(*args, **kwargs)
        if not self.job_number:
            from . import job_numbers
            self.job_number = job_numbers.claim() or f"J{self.pk:05d}"
            super().save(update_fields=["job_number"])
        if is_new and self.primary_contact_id and self.primary_contact.back_to_prospect_at:
            from . import customer_moves
            customer_moves.make_customer_again(self.primary_contact)       # a prospect that got a job is a customer again

    def qbo_costs(self, counted=None):
        """None when QuickBooks gave no cost for this job. Otherwise the figure that counts (card fees left out unless Branding says to count them) and the split, if there is one."""
        if self.qbo_cost_cents is None:
            return None
        d = self.qbo_detail or {}
        fees = int(d.get("fees", 0))
        if counted is None:                          # a report doing many jobs asks the setting once and passes it in
            counted = bool(BrandSettings.objects.filter(pk=1).values_list("card_fees_in_margin", flat=True).first())
        left_out = 0 if counted else fees
        return {"total": self.qbo_cost_cents - left_out, "quickbooks_total": self.qbo_cost_cents, "split": bool(d), "fees": fees, "fees_left_out": left_out,
                "materials": int(d.get("materials", 0)), "labor": int(d.get("labor", 0)), "subs": int(d.get("subs", 0)), "other": int(d.get("other", 0))}

    def cost_summary(self):
        """True job cost and margin, computed live from source rows."""
        collected = Payment.objects.filter(invoice__job=self).aggregate(t=Sum("amount_cents"))["t"] or 0

        mat = (
            MaterialOrderLine.objects.filter(order__job=self)
            .exclude(order__status=MaterialOrder.Status.DRAFT)
            .aggregate(
                t=Sum(
                    ExpressionWrapper(
                        F("quantity") * F("unit_cost_cents"),
                        output_field=DecimalField(max_digits=20, decimal_places=2),
                    )
                )
            )["t"]
            or Decimal(0)
        )
        materials = int(Decimal(mat).quantize(Decimal(1)))
        from . import job_bill_cost                        # bills replace what their purchase orders said, unlinked job-coded bill lines add on top,
        bc = job_bill_cost.bulk([self.pk])[self.pk]        # and sub cost counts when a sub bills us (accrual), not when we pay
        materials += bc["materials_delta"]
        other_costs = bc["other"]
        subs = bc["subs"]

        entries = list(TimeEntry.objects.filter(job=self, clock_out__isnull=False))
        in_house_hours = sum((e.hours for e in entries), Decimal(0))      # in-house labor is counted in hours; its dollars come from QuickBooks (below) or are not tracked here
        in_house = 0
        unapproved = sum(1 for e in entries if not e.approved_at)

        tracked_cost = materials + in_house + subs + other_costs
        q = self.qbo_costs()
        total_cost = tracked_cost if q is None else q["total"]      # QuickBooks' figure already covers materials, subs, payroll and the rest
        if q and q["split"]:
            materials, in_house, subs = q["materials"], q["labor"], q["subs"]
        margin = self.contract_total_cents - total_cost
        pct = round(margin / self.contract_total_cents * 100, 1) if self.contract_total_cents else None
        return {
            "contract_total_cents": self.contract_total_cents,
            "collected_cents": collected,
            "materials_cents": materials,
            "other_costs_cents": other_costs if q is None or not q["split"] else 0,
            "in_house_labor_cents": in_house,
            "in_house_hours": in_house_hours,
            "sub_labor_cents": subs,
            "total_cost_cents": total_cost,
            "tracked_cost_cents": tracked_cost,
            "qbo_cost_cents": self.qbo_cost_cents,
            "qbo_split": q,
            "qbo_cost_as_of": self.qbo_cost_as_of,
            "margin_cents": margin,
            "margin_pct": pct,
            "unapproved_time_entries": unapproved,
        }


class SavedReport(Timestamped):
    """A report from the report builder, kept by name: just the settings (the cleaned query string), run fresh every time it is opened."""
    name = models.CharField(max_length=120)
    subject = models.CharField(max_length=20)
    query = models.TextField()
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="saved_reports")
    shared = models.BooleanField(default=False, help_text="Everyone who can see this kind of report can open it.")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Prospect(Timestamped):
    """A possible customer who has not been vetted yet: a lighter record than a customer. Once qualified it is converted into a
    customer (contact and property), and only then does it get jobs and estimates."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        VETTING = "vetting", "Being vetted"
        QUALIFIED = "qualified", "Qualified (ready for a customer record)"
        NOT_A_FIT = "not_a_fit", "Not a fit"
        CONVERTED = "converted", "Became a customer"

    class Level(models.TextChoices):                                 # r377: Value and Priority, as sales lists rate a lead
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        LOW = "low", "Low"

    name = models.CharField(max_length=200, help_text="For a business, the business name (for example A Lot by Marriott), with the person you deal with in Contact person. Otherwise the person's name.")
    contact_person = models.CharField(max_length=200, blank=True, help_text="For a business: who you deal with. Emails to this lead say Hi and this person's first name.")
    contact_title = models.CharField("Title", max_length=100, blank=True, help_text="The contact person's job title, for example Estimating Coordinator.")
    customer_type = models.CharField("Type", max_length=60, blank=True, help_text="What kind of customer, as your lists call it: Direct customer, General contractor, Property manager...")
    deal_value = models.CharField("Value", max_length=6, blank=True, choices=Level.choices, help_text="How much work this lead could be worth.")
    priority = models.CharField(max_length=6, blank=True, choices=Level.choices, help_text="How soon to work this lead.")
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=2, blank=True)
    zip_code = models.CharField(max_length=10, blank=True)
    source = models.CharField(max_length=100, blank=True, help_text="Referral, canvass, Roofr, ...")
    interest = models.CharField("Looking for", max_length=20, blank=True, choices=[("", "Not sure yet"), *Job.JobType.choices])
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW)
    assigned_to = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="prospects", limit_choices_to={"active": True})
    follow_up_on = models.DateField(null=True, blank=True, help_text="When to reach out next.")
    contact_verified = models.BooleanField("Reached them", default=False, help_text="We have spoken with this person and the phone or email works.")
    address_verified = models.BooleanField("Property confirmed", default=False, help_text="The address is a real property we can roof.")
    decision_maker = models.BooleanField("Decision maker", default=False, help_text="This person owns the property or can approve the work.")
    notes = models.TextField(blank=True, help_text="What they asked for, what you learned when vetting, why they are not a fit.")
    first_contact_at = models.DateTimeField(null=True, blank=True, editable=False, help_text="When the first call to this person was logged (Log a call). Used by the Response times report.")
    email_opt_out = models.BooleanField("Do not email", default=False, help_text="They asked to stop (or you were asked to). The automatic emails never go to them.")
    ai_summary = models.TextField(blank=True, editable=False, help_text="A short summary of this lead written by the writing helper (r247).")
    ai_summary_at = models.DateTimeField(null=True, blank=True, editable=False)
    sequence_stopped = models.BooleanField("Stop the automatic emails", default=False, help_text="Ticked automatically once you speak with them; tick it yourself to stop the emails for this person.")
    sms_opt_out = models.BooleanField("Do not text", default=False, help_text="They replied STOP, or asked not to get texts. Topside will not text this person.")
    converted_contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="from_prospects", editable=False)
    converted_at = models.DateTimeField(null=True, blank=True, editable=False)
    alert_pending = models.BooleanField(default=False, editable=False, help_text="A web inquiry the team has not been alerted about yet (core/lead_alerts.py).")
    alerted_at = models.DateTimeField(null=True, blank=True, editable=False)
    nudged_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def greeting_name(self):
        """The first name for 'Hi ...': the contact person for a business, otherwise the lead's own first name (same rule as customers)."""
        return ((self.contact_person or self.name or "").split(" ")[0]) or "there"

    @property
    def vetted(self):
        return self.contact_verified and self.address_verified and self.decision_maker

    @property
    def is_open(self):
        return self.status not in (self.Status.NOT_A_FIT, self.Status.CONVERTED)

    def convert(self):
        """Make (or find) the customer record. Returns (contact, created). Needs to be qualified first."""
        from django.db import transaction
        from django.utils import timezone

        if self.status == self.Status.CONVERTED and self.converted_contact_id:
            return self.converted_contact, False
        if self.status != self.Status.QUALIFIED:
            raise ValueError("Mark the prospect Qualified before making them a customer.")
        with transaction.atomic():
            contact = self.converted_contact if self.converted_contact_id else None      # a customer moved back to prospects: reuse their own record
            if contact and contact.back_to_prospect_at:
                contact.back_to_prospect_at = None
                contact.save(update_fields=["back_to_prospect_at", "updated_at"])
            if not contact and self.phone:
                contact = Contact.objects.filter(phone=self.phone).first()
            if not contact and self.email:
                contact = Contact.objects.filter(email__iexact=self.email).first()
            created = contact is None
            if created:
                contact = Contact.objects.create(name=self.name, contact_person=self.contact_person, phone=self.phone, email=self.email, source=self.source)
            if self.address and not contact.properties.filter(address__iexact=self.address).exists():
                Property.objects.create(contact=contact, address=self.address, city=self.city, state=self.state, zip_code=self.zip_code)
            self.converted_contact, self.converted_at, self.status = contact, timezone.now(), self.Status.CONVERTED
            self.save(update_fields=["converted_contact", "converted_at", "status", "updated_at"])
        return contact, created


class JobStageHistory(models.Model):
    """Append-only log of stage changes (pipeline analytics for free)."""

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="stage_history")
    from_stage = models.ForeignKey(StageDefinition, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    to_stage = models.ForeignKey(StageDefinition, on_delete=models.PROTECT, related_name="+")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["changed_at"]
        indexes = [models.Index(fields=["-changed_at"], name="stagehist_changed_idx")]
        verbose_name_plural = "job stage history"

    def __str__(self):
        return f"{self.job_id}: {self.from_stage} -> {self.to_stage}"


# --------------------------------------------------------------------------
# Checklists (core/checklists.py has the rules)
# --------------------------------------------------------------------------
class ChecklistTemplate(Timestamped):
    """A reusable list the office writes once ("Roof inspection", "Final walkthrough"). Adding it to a job copies it, so editing it later never changes jobs already started."""
    name = models.CharField(max_length=120, unique=True)
    must_finish_before = models.ForeignKey(
        "StageDefinition", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", verbose_name="Finish before this stage",
        help_text="Optional. A job can't be moved into this stage until the checklist is finished (for example Complete, for a final walkthrough).")
    active = models.BooleanField(default=True, help_text="Untick to stop offering it on jobs without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class ChecklistTemplateItem(models.Model):
    template = models.ForeignKey(ChecklistTemplate, on_delete=models.CASCADE, related_name="items")
    text = models.CharField(max_length=300)
    needs_photo = models.BooleanField("Photo required", default=False, help_text="The item can't be ticked until a photo is attached.")
    is_heading = models.BooleanField("Section heading", default=False, help_text="A title that splits the list into parts (for example Step One). It has no tick box.")
    required = models.BooleanField(default=True, help_text="Untick for items that are nice to do but shouldn't hold up finishing the checklist. If none are required, every item is.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.text


class JobChecklist(Timestamped):
    """One checklist on one job: a copy of a template (or typed in) with who ticked what, when."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="checklists")
    name = models.CharField(max_length=120)
    template = models.ForeignKey(ChecklistTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    must_finish_before = models.ForeignKey("StageDefinition", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    visit = models.ForeignKey("ScheduleEntry", null=True, blank=True, on_delete=models.SET_NULL, related_name="checklists")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    completed_at = models.DateTimeField(null=True, blank=True)
    # The customer's link to a read-only copy (see core/checklist_share.py). No token means no link. The token is a secret: whoever has the address can open the page.
    share_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.name} ({self.job_id})"


class JobChecklistItem(models.Model):
    checklist = models.ForeignKey(JobChecklist, on_delete=models.CASCADE, related_name="items")
    text = models.CharField(max_length=300)
    needs_photo = models.BooleanField(default=False)
    is_heading = models.BooleanField(default=False)
    required = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    done = models.BooleanField(default=False)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    done_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)
    photo = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.text


# --------------------------------------------------------------------------
# Tasks (r166): things someone has to do, with a due date
# --------------------------------------------------------------------------
class TaskTemplate(Timestamped):
    """"When a job enters this stage, add these tasks." The office writes it once (Setup > Task templates); editing it later never changes tasks already created."""
    name = models.CharField(max_length=120, unique=True)
    stage = models.ForeignKey("StageDefinition", on_delete=models.CASCADE, related_name="task_templates", verbose_name="When a job enters this stage",
                              help_text="The tasks below are added to a job the moment it moves into this stage.")
    active = models.BooleanField(default=True, help_text="Untick to stop adding these tasks without deleting the template.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class TaskTemplateItem(models.Model):
    class Assign(models.TextChoices):
        NOBODY = "", "Nobody (anyone can pick it up)"
        SALES_REP = "sales_rep", "The job's estimator"
        PROJECT_MANAGER = "project_manager", "The job's project manager"

    template = models.ForeignKey(TaskTemplate, on_delete=models.CASCADE, related_name="items")
    title = models.CharField(max_length=200)
    days_after = models.PositiveSmallIntegerField("Due (days later)", default=0, help_text="Due this many days after the job enters the stage. 0 means the same day.")
    assign_to = models.CharField("Give it to", max_length=20, choices=Assign.choices, blank=True, default="")
    employee = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", verbose_name="Or a specific person",
                                 help_text="Optional. If set, this person gets the task instead of the rep or project manager.")
    sort_order = models.PositiveSmallIntegerField(default=0)
    after = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="followers", verbose_name="Only after",
                              help_text="Optional. The task made from this item waits until the task made from the chosen item (in the same template) is finished.")

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.title


class Task(Timestamped):
    """One thing to do: who, by when, and (usually) for which job. A task nobody has finished is open; finishing it stamps who and when."""
    class Repeat(models.TextChoices):
        NEVER = "", "Does not repeat"
        WEEKLY = "weekly", "Every week"
        BIWEEKLY = "biweekly", "Every 2 weeks"
        MONTHLY = "monthly", "Every month"
        QUARTERLY = "quarterly", "Every 3 months"
        YEARLY = "yearly", "Every year"

    title = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.CASCADE, related_name="tasks", help_text="Optional. Leave empty for a task that is not about one job.")
    assigned_to = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks", verbose_name="Assigned to")
    due_on = models.DateField("Due", null=True, blank=True)
    repeat = models.CharField("Repeats", max_length=10, choices=Repeat.choices, blank=True, default="",
                              help_text="When this task is finished, the next one is added automatically, counted from the due date.")
    repeated_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    done_at = models.DateTimeField(null=True, blank=True, editable=False)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    from_item = models.ForeignKey(TaskTemplateItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    stage_history = models.ForeignKey("JobStageHistory", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    # r178: tasks on the same job that must be finished first (see core/tasks.py). A task with unfinished blockers cannot be finished.
    blocked_by = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="blocking", editable=False)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.title

    @property
    def is_done(self):
        return self.done_at is not None


class TaskReminder(Timestamped):
    """One morning task email or text to one person, sent or tried. Stops the same person being reminded twice in a day (core/task_reminders.py)."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        TEXT = "text", "Text"

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="task_reminders")
    day = models.DateField()
    channel = models.CharField(max_length=5, choices=Channel.choices)
    status = models.CharField(max_length=6, choices=Status.choices)
    to = models.CharField(max_length=200, blank=True)
    overdue = models.PositiveSmallIntegerField(default=0)
    due_today = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    manual = models.BooleanField(default=False, help_text="Sent by the person pressing Send me my tasks now, not by the schedule.")

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["employee", "day", "channel"], condition=Q(status="sent", manual=False), name="uniq_task_reminder_sent_per_day")]

    def __str__(self):
        return f"{self.get_status_display()} task {self.channel} to {self.employee_id} on {self.day}"


# --------------------------------------------------------------------------
# Inspections and measurements
# --------------------------------------------------------------------------
class JobPerson(Timestamped):
    """r394: someone else who worked on a job, and as what: a site inspector, the service tech, a second estimator. The job's own Estimator and Project manager
    stay where they are (on the job); the people page and the credit report add these to them, with whoever did the job's inspections (core/job_team.py)."""

    class Role(models.TextChoices):
        ESTIMATOR = "estimator", "Estimator"
        INSPECTOR = "inspector", "Site inspector"
        SERVICE = "service", "Service tech"
        PM = "pm", "Project manager"
        OTHER = "other", "Other"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="people")
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="job_roles")
    role = models.CharField(max_length=12, choices=Role.choices)
    note = models.CharField(max_length=120, blank=True, help_text="What they did, if it helps: \"initial walk-through\", \"warranty visit\"...")

    class Meta:
        ordering = ["pk"]
        verbose_name = "person on this job"
        verbose_name_plural = "people on this job"
        constraints = [models.UniqueConstraint(fields=["job", "employee", "role"], name="job_person_once_per_role")]

    def __str__(self):
        return f"{self.employee} ({self.get_role_display()})"


class Inspection(Timestamped):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="inspections")
    inspector = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    findings = models.TextField(blank=True, help_text="The overall summary.")
    damage_notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    # The customer's private link to the report (see core/inspections.py). No token means no link. The token is a secret.
    share_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)

    def __str__(self):
        return f"Inspection for {self.job}"


class InspectionArea(Timestamped):
    """One part of the roof or house looked at during an inspection (r173): its condition and what was seen."""
    class Condition(models.TextChoices):
        GOOD = "good", "Good"
        FAIR = "fair", "Fair"
        POOR = "poor", "Poor"
        DAMAGED = "damaged", "Damaged"
        NA = "na", "Not applicable"

    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="areas")
    name = models.CharField(max_length=120)
    condition = models.CharField(max_length=10, choices=Condition.choices, blank=True)
    notes = models.TextField(blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} ({self.get_condition_display() or 'not rated'})"


class VoiceLog(Timestamped):
    """One voice-to-text request (r173): who, how big, whether it worked. Never the audio and never the words. Used for the hourly limit and for cost."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    context = models.CharField(max_length=60, blank=True)
    audio_bytes = models.PositiveIntegerField(default=0)
    chars = models.PositiveIntegerField(default=0)
    ok = models.BooleanField(default=True)
    error = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {'ok' if self.ok else 'failed'}"


class NinetySettings(models.Model):
    """One row. Whether the weekly scorecard push runs by itself (core/ninety_sync.py)."""
    auto_push = models.BooleanField("Send the scorecard every Monday", default=False)
    last_auto_week = models.DateField(null=True, blank=True, editable=False, help_text="The week the automatic push last covered, so it never runs twice for one week.")

    class Meta:
        verbose_name_plural = "Ninety settings"

    def __str__(self):
        return "Ninety settings"


class NinetyLink(models.Model):
    """Which Ninety scorecard row (measurable) receives which Topside number. One number may feed several rows (the same title sits on more than one scorecard); a row takes only one number."""
    measure_key = models.CharField(max_length=40)
    kpi_id = models.CharField("Ninety row id", max_length=40, unique=True)
    kpi_title = models.CharField("Ninety row title", max_length=200, blank=True)

    def __str__(self):
        return f"{self.measure_key} -> {self.kpi_title or self.kpi_id}"


class NinetyPush(Timestamped):
    """One number sent to Ninety (or refused). Kept so the page can show what went out and what failed."""
    week_start = models.DateField()
    measure_key = models.CharField(max_length=40)
    kpi_id = models.CharField(max_length=40, blank=True)
    value = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    ok = models.BooleanField(default=True)
    error = models.CharField(max_length=200, blank=True)
    auto = models.BooleanField(default=False)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.week_start} {self.measure_key} {'ok' if self.ok else 'failed'}"


class MeasurementReport(Timestamped):
    class Provider(models.TextChoices):
        EAGLEVIEW = "eagleview", "EagleView"
        ROOFR = "roofr", "Roofr"
        ROOFORDERS = "rooforders", "RoofOrders"
        HOVER = "hover", "Hover"
        MANUAL = "manual", "Manual"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="measurement_reports")
    provider = models.CharField(max_length=12, choices=Provider.choices, default=Provider.MANUAL)
    file = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ordered_at = models.DateField(null=True, blank=True)
    total_squares = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    waste_percent = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    predominant_pitch = models.CharField(max_length=10, blank=True, help_text="e.g. 6/12")
    ridge_ft = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    hip_ft = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    valley_ft = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    eave_ft = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    rake_ft = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    raw_json = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.get_provider_display()} report for {self.job}"

    @property
    def squares_with_waste(self):
        if self.total_squares is None:
            return None
        return (self.total_squares * (1 + self.waste_percent / 100)).quantize(Decimal("0.01"))


class MeasurementInbox(Timestamped):
    """A roof measurement report PDF that has arrived (by email or an upload) and is waiting for, or has been given, its job (core/measurement_inbox.py)."""

    class Status(models.TextChoices):
        NEW = "new", "Waiting for a job"
        ATTACHED = "attached", "Attached"
        IGNORED = "ignored", "Ignored"

    file = models.FileField(upload_to="measurement_inbox/%Y/%m/")
    file_name = models.CharField(max_length=200, blank=True)
    sha256 = models.CharField(max_length=64, unique=True, help_text="So the same PDF is never taken in twice.")
    provider = models.CharField(max_length=12, blank=True, help_text="roofr, rooforders, or blank when the layout is not one we read.")
    parsed = models.JSONField(default=dict, blank=True)
    address = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW, db_index=True)
    source = models.CharField(max_length=10, default="upload", help_text="upload or email")
    from_addr = models.CharField(max_length=200, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    message_id = models.CharField(max_length=300, blank=True)
    received_at = models.DateTimeField(default=timezone.now)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    report = models.ForeignKey(MeasurementReport, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    job_file = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    attached_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    attached_at = models.DateTimeField(null=True, blank=True)
    auto = models.BooleanField(default=False, help_text="Attached by Topside itself because exactly one open job is at that address.")
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-received_at", "-id"]

    def __str__(self):
        return f"{self.provider or 'Measurement'} report {self.file_name or self.pk}"


class RoofSection(models.Model):
    report = models.ForeignKey(MeasurementReport, on_delete=models.CASCADE, related_name="sections")
    label = models.CharField(max_length=50)
    squares = models.DecimalField(max_digits=7, decimal_places=2)
    pitch = models.CharField(max_length=10, blank=True)
    stories = models.PositiveSmallIntegerField(default=1)
    notes = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.label} ({self.squares} sq)"


# --------------------------------------------------------------------------
# Estimates and pricing
# --------------------------------------------------------------------------
class PriceBookItem(Timestamped):
    class Category(models.TextChoices):
        SHINGLE = "shingle", "Shingles"
        UNDERLAYMENT = "underlayment", "Underlayment"
        FLASHING = "flashing", "Flashing"
        VENTILATION = "ventilation", "Ventilation"
        DECKING = "decking", "Decking"
        ACCESSORY = "accessory", "Accessories"
        LABOR = "labor", "Labor"
        OTHER = "other", "Other"

    class Unit(models.TextChoices):
        SQUARE = "sq", "Square"
        LINEAR_FT = "lf", "Linear ft"
        EACH = "ea", "Each"
        HOUR = "hr", "Hour"
        BUNDLE = "bundle", "Bundle"

    name = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    unit = models.CharField(max_length=10, choices=Unit.choices, default=Unit.EACH)
    cost_cents = cents()
    price_cents = cents()
    active = models.BooleanField(default=True)
    qbd_item = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False,
                                 help_text="The QuickBooks item this material is bought as on a purchase order. Chosen on QuickBooks > Material items.")

    class Meta:
        ordering = ["category", "name"]

    def __str__(self):
        return self.name


class Estimate(Timestamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"
        ACCEPTED = "accepted", "Accepted"
        DECLINED = "declined", "Declined"
        NO_ANSWER = "no_answer", "No answer"      # an old estimate nobody ever answered (brought in from QuickBooks); not counted as waiting

    class Tier(models.TextChoices):
        SINGLE = "single", "Single option"
        GOOD = "good", "Good"
        BETTER = "better", "Better"
        BEST = "best", "Best"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="estimates")
    version = models.PositiveSmallIntegerField(default=1)
    tier = models.CharField(max_length=10, choices=Tier.choices, default=Tier.SINGLE)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=4, default=0, help_text="0.0825 = 8.25%")
    sent_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, help_text="Printed under the line items for the customer: what is included, materials, anything to know. Do not put private notes here.")
    # The customer's online link (see core/estimate_share.py). The token is a secret: whoever has the address can open the page.
    share_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    share_only = models.BooleanField(default=False, editable=False, help_text="The link shows just this option, not the other Good/Better/Best options.")
    first_viewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_viewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    view_count = models.PositiveIntegerField(default=0, editable=False)
    decided_name = models.CharField(max_length=120, blank=True, editable=False, help_text="Name the customer typed when accepting online.")
    decided_ip = models.GenericIPAddressField(null=True, blank=True, editable=False)
    accepted_total_cents = models.PositiveIntegerField(null=True, blank=True, editable=False, help_text="The total the customer saw when they accepted.")
    declined_at = models.DateTimeField(null=True, blank=True, editable=False)
    source_ref = models.CharField(max_length=60, blank=True, editable=False, help_text="QuickBooks estimate number, when brought in from QuickBooks")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["job", "version", "tier"], name="uniq_estimate_version_tier")]

    def __str__(self):
        return f"Estimate v{self.version} ({self.get_tier_display()}) for {self.job}"

    @property
    def subtotal_cents(self):
        return sum(line.total_cents for line in self.lines.all())

    @property
    def tax_cents(self):
        return int((Decimal(self.subtotal_cents) * self.tax_rate).quantize(Decimal(1)))

    @property
    def total_cents(self):
        return self.subtotal_cents + self.tax_cents

    @property
    def cost_cents(self):
        return sum(line.cost_total_cents for line in self.lines.all())


class EstimateLine(models.Model):
    estimate = models.ForeignKey(Estimate, on_delete=models.CASCADE, related_name="lines")
    price_book_item = models.ForeignKey(PriceBookItem, null=True, blank=True, on_delete=models.SET_NULL)
    description = models.CharField(max_length=300)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_price_cents = cents()
    unit_cost_cents = cents(help_text="Snapshot of cost at quote time (for margin)")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.description

    def save(self, *args, **kwargs):
        if self.price_book_item_id and not self.unit_price_cents and not self.unit_cost_cents:
            self.unit_price_cents = self.price_book_item.price_cents
            self.unit_cost_cents = self.price_book_item.cost_cents
        if self.price_book_item_id and not self.description:
            self.description = self.price_book_item.name
        super().save(*args, **kwargs)

    @property
    def total_cents(self):
        return int((self.quantity * self.unit_price_cents).quantize(Decimal(1)))

    @property
    def cost_total_cents(self):
        return int((self.quantity * self.unit_cost_cents).quantize(Decimal(1)))


class Contract(Timestamped):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="contracts")
    estimate = models.ForeignKey(Estimate, null=True, blank=True, on_delete=models.SET_NULL)
    file = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    signed_at = models.DateTimeField(null=True, blank=True)
    signer_name = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"Contract for {self.job}"


# --------------------------------------------------------------------------
# Insurance (only used on insurance jobs)
# --------------------------------------------------------------------------
class InsuranceClaim(Timestamped):
    class Status(models.TextChoices):
        FILED = "filed", "Filed"
        SCHEDULED = "scheduled", "Adjuster scheduled"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Denied"
        SUPPLEMENTING = "supplementing", "Supplementing"
        CLOSED = "closed", "Closed (paid)"

    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="claim")
    carrier = models.CharField(max_length=200)
    claim_number = models.CharField(max_length=100, blank=True)
    policy_number = models.CharField(max_length=100, blank=True)
    adjuster_name = models.CharField(max_length=200, blank=True)
    adjuster_phone = models.CharField(max_length=40, blank=True)
    adjuster_email = models.EmailField(blank=True)
    date_of_loss = models.DateField(null=True, blank=True)
    filed_on = models.DateField(null=True, blank=True, help_text="The day the claim was filed with the insurance company.")
    adjuster_visit_on = models.DateField(null=True, blank=True, help_text="The day the adjuster is coming (or came) to the roof.")
    next_follow_up = models.DateField(null=True, blank=True, help_text="The next day someone should call or email the insurance company about this claim.")
    follow_up_note = models.CharField(max_length=300, blank=True, help_text="What to ask about on that day.")
    last_contact_on = models.DateField(null=True, blank=True, help_text="The last day someone talked to the insurance company about this claim.")
    deductible_cents = cents()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.FILED)

    def __str__(self):
        return f"{self.carrier} claim {self.claim_number}"


class ClaimAmount(models.Model):
    """Dated negotiation history: supplements are entries, not an overwritten total."""

    class Kind(models.TextChoices):
        INITIAL_RCV = "initial_rcv", "Initial RCV"
        INITIAL_ACV = "initial_acv", "Initial ACV"
        SUPPLEMENT = "supplement", "Supplement"
        FINAL_RCV = "final_rcv", "Final RCV"
        DEPRECIATION = "depreciation", "Depreciation holdback"

    claim = models.ForeignKey(InsuranceClaim, on_delete=models.CASCADE, related_name="amounts")
    kind = models.CharField(max_length=15, choices=Kind.choices)
    amount_cents = cents()
    recorded_at = models.DateField()
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["recorded_at", "id"]

    def __str__(self):
        return f"{self.get_kind_display()} ${self.amount_cents / 100:,.2f}"


# --------------------------------------------------------------------------
# Materials
# --------------------------------------------------------------------------
class ExpenseAccount(Timestamped):
    """
    One place money goes out: Materials, Fuel, Insurance... Every bill line (Phase A of accounting) is filed under one, and when the
    general ledger arrives these become its expense accounts. Edit the list under Setup > Accounting setup; renaming never rewrites
    history because bill lines point at the account, not at its name.
    """

    class Kind(models.TextChoices):
        JOB_COST = "job_cost", "Job cost (materials, subs, labor on a job)"
        OVERHEAD = "overhead", "Overhead (costs of running the company)"
        OTHER = "other", "Other"

    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=10, blank=True, help_text="Optional account number your accountant uses, like 5100.")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OVERHEAD)
    active = models.BooleanField(default=True, help_text="Untick to stop offering it on new bills without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)
    ledger_account = models.ForeignKey("Account", null=True, blank=True, on_delete=models.PROTECT, related_name="expense_accounts",
                                       help_text="The ledger account bills filed here post to. Set from Setup > Chart of accounts.")

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return f"{self.code} {self.name}".strip()


class Account(Timestamped):
    """
    A ledger account (the chart of accounts): Checking, Accounts Receivable, Sales, Materials expense... Every journal line points at one.
    Imported from QuickBooks' account list (core/chart.py) or added by hand. Never deleted once used: switch it inactive instead.
    """

    class Kind(models.TextChoices):
        ASSET = "asset", "Asset"
        LIABILITY = "liability", "Liability"
        EQUITY = "equity", "Equity"
        INCOME = "income", "Income"
        EXPENSE = "expense", "Expense"

    code = models.CharField(max_length=20, blank=True, help_text="Account number, like 1000. Optional.")
    name = models.CharField(max_length=150, unique=True, help_text="The full name. QuickBooks sub-accounts read Parent:Child.")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    detail = models.CharField("QuickBooks detail type", max_length=80, blank=True, help_text="The detail type as QuickBooks calls it. Kept for reference.")
    qbo_type = models.CharField("QuickBooks type", max_length=40, blank=True, help_text="QuickBooks' account type (Bank, Cost of Goods Sold, Other Income...). Decides where the account sits on the statements. Filled by the import.")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code", "name"]

    def __str__(self):
        return f"{self.code} {self.name}".strip()

    @property
    def debit_normal(self):
        """Assets and expenses grow with debits; everything else grows with credits."""
        return self.kind in (self.Kind.ASSET, self.Kind.EXPENSE)


class AccountMap(models.Model):
    """Which ledger account each automatic posting uses (accounts receivable, accounts payable, sales, the bank...). One row per role."""

    class Role(models.TextChoices):
        RECEIVABLE = "receivable", "Accounts receivable (what customers owe)"
        PAYABLE = "payable", "Accounts payable (what we owe suppliers and subs)"
        INCOME = "income", "Sales income (invoices)"
        TAX = "tax", "Sales tax payable"
        BANK = "bank", "Bank (where customer payments land and bills are paid from)"

    role = models.CharField(max_length=12, choices=Role.choices, unique=True)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="+")

    def __str__(self):
        return f"{self.get_role_display()} -> {self.account}"


class JournalEntry(Timestamped):
    """
    One balanced entry in the ledger: the debits and credits on its lines are equal. Made by the system when a bill, payment, invoice or credit is
    recorded (source says which), or by hand. Never edited or deleted: a mistake is reversed by a second entry that swaps every line.
    """

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual entry"
        BILL = "bill", "Bill"
        BILL_PAYMENT = "bill_payment", "Bill payment"
        INVOICE = "invoice", "Invoice"
        PAYMENT = "payment", "Customer payment"
        CREDIT = "credit", "Credit memo"
        OPENING = "opening", "Opening balance"
        BANK = "bank", "Bank entry"
        REVERSAL = "reversal", "Reversal"

    date = models.DateField(db_index=True)
    memo = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=14, choices=Source.choices, default=Source.MANUAL, db_index=True)
    source_key = models.CharField(max_length=40, blank=True, db_index=True, help_text="Which record made this entry (like bill:12), so one record never posts twice. Blank for manual entries.")
    reversal_of = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name_plural = "journal entries"
        constraints = [models.UniqueConstraint(fields=["source_key"], condition=~models.Q(source_key=""), name="journal_source_key_once")]

    def __str__(self):
        return f"{self.number} {self.date}"

    @property
    def number(self):
        return f"JE-{self.pk:05d}" if self.pk else "JE-new"


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="lines")
    debit_cents = models.PositiveBigIntegerField(default=0)
    credit_cents = models.PositiveBigIntegerField(default=0)
    memo = models.CharField(max_length=300, blank=True)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.PROTECT, related_name="journal_lines")

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=(models.Q(debit_cents__gt=0, credit_cents=0) | models.Q(credit_cents__gt=0, debit_cents=0)), name="journal_line_one_side"),
        ]

    def __str__(self):
        return f"{self.account} Dr {self.debit_cents / 100:,.2f} Cr {self.credit_cents / 100:,.2f}"


class MonthClose(Timestamped):
    """
    The record of a closed month: who closed it (which also locked the books through it) and, later, the accountant's sign-off. Rules in core/close.py.
    The lock itself lives in BrandSettings.books_locked_through; this row carries the who, when and notes.
    """
    month_end = models.DateField(unique=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    note = models.CharField(max_length=300, blank=True, help_text="What was acknowledged when the month was closed.")
    signed_off_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    signed_off_at = models.DateTimeField(null=True, blank=True, editable=False)
    signoff_note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-month_end"]

    def __str__(self):
        return f"Books closed through {self.month_end}"


# --------------------------------------------------------------------------
# QuickBooks Desktop link (rules in core/qbd.py). Topside never reaches into the office: QuickBooks' Web Connector calls us, picks up queued work, and
# reports back. QbdLink is the one-row setup, QbdJob is the queue (and the record of what happened), QbdRecord is what QuickBooks said it holds.
# --------------------------------------------------------------------------
class QbdLink(Timestamped):
    username = models.CharField(max_length=60, default="topside")
    password_hash = models.CharField(max_length=200, blank=True, editable=False)
    enabled = models.BooleanField(default=False, help_text="When off, the Web Connector is turned away.")
    read_only = models.BooleanField(default=True, help_text="Tells QuickBooks itself to refuse any change from this link. Leave on until the matching is checked.")
    company_file = models.CharField(max_length=300, blank=True, help_text="Full path of the company file as the Web Connector computer sees it. Blank means whichever file is open.")
    writes_allowed = models.BooleanField(default=False, help_text="Topside refuses to queue anything that changes QuickBooks unless this is on (and Read-only is off).")
    start_on = models.DateField("Start date", null=True, blank=True, help_text="Topside sends what happened on or after this day (invoices sent, payments received, payouts arrived, orders placed, work orders made). Older history is left to the books. Empty means the pages only look back 14 days. r371, core/qbd_start.py.")
    refresh_hours = models.PositiveSmallIntegerField(default=6, help_text="Pull QuickBooks' lists again on its own after this many hours. 0 = only when asked.")
    invoice_item = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    deposit_item = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ar_account = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    undeposited_account = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    fee_account = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    bank_account = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    po_item = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                help_text="The QuickBooks item for purchase order lines typed in by hand (not from the price book). Optional.")
    po_sub_item = models.ForeignKey("QbdRecord", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                    help_text="The QuickBooks item for subcontractor labor on a purchase order (used when subcontractor purchase orders are sent). Optional.")
    job_label = models.CharField("Job name in QuickBooks", max_length=60, default="Roofing", help_text="Used to name a job that has no name of its own when matching it to QuickBooks: \"Roofing 2026.07.16\".")
    send_units = models.BooleanField(default=False, help_text="Send each purchase order line's unit in QuickBooks' U/M column instead of at the end of the description.")
    auto_send_orders = models.BooleanField(default=False, help_text="Send a Material order to QuickBooks as a purchase order as soon as it is placed. Off means an owner sends them by hand.")
    owner_id = models.CharField(max_length=40, editable=False)
    file_id = models.CharField(max_length=40, editable=False)
    last_contact = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=500, blank=True, editable=False)
    failed_signins = models.PositiveIntegerField(default=0, editable=False)
    last_failed_signin = models.DateTimeField(null=True, blank=True, editable=False)
    qb_product = models.CharField(max_length=120, blank=True, editable=False)
    qb_company = models.CharField(max_length=200, blank=True, editable=False)
    qbxml_version = models.CharField(max_length=10, blank=True, editable=False)
    qbxml_supported = models.CharField(max_length=200, blank=True, editable=False)

    def __str__(self):
        return "QuickBooks Desktop link"


class QbdJob(Timestamped):
    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SENT = "sent", "Sent to QuickBooks"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    kind = models.CharField(max_length=30)
    body = models.TextField(blank=True, help_text="The request, without the qbXML wrapper.")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED, db_index=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    finished_at = models.DateTimeField(null=True, blank=True, editable=False)
    result_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)
    response = models.TextField(blank=True, editable=False)
    chain = models.CharField(max_length=80, blank=True, editable=False, help_text="The iterator id of a long list, so its batches can be told apart from another run of the same list.")
    batch_sig = models.CharField(max_length=120, blank=True, editable=False, help_text="First and last record and how many came back; the same signature twice in a row means QuickBooks is repeating itself.")
    remaining = models.IntegerField(null=True, blank=True, editable=False, help_text="How many QuickBooks said were still to come after this batch.")

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.kind} #{self.pk}"


class QbdSession(models.Model):
    ticket = models.CharField(max_length=40, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    current_job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    finished = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=500, blank=True)


class QbdRecord(Timestamped):
    """One list item as QuickBooks holds it: an account, customer or job, vendor, or item. The ListID is what later writes refer to."""
    kind = models.CharField(max_length=12, db_index=True)
    list_id = models.CharField(max_length=60)
    full_name = models.CharField(max_length=300, db_index=True)
    name = models.CharField(max_length=200, blank=True)
    parent_name = models.CharField(max_length=300, blank=True, db_index=True)
    edit_sequence = models.CharField(max_length=40, blank=True)
    active = models.BooleanField(default=True)
    detail = models.CharField(max_length=120, blank=True, help_text="Account type, item type, and the like.")
    number = models.CharField(max_length=40, blank=True)
    unit_set = models.CharField(max_length=120, blank=True, help_text="For an item: the name of its unit of measure set in QuickBooks.")
    units = models.TextField(blank=True, help_text="For a unit set: its units, one per line as Name|Abbreviation.")
    rep = models.CharField(max_length=41, blank=True, help_text="For a customer or job: its Rep in QuickBooks (initials). For a sales rep: its initials are the name, and detail is who it is (r395).")
    # r409: for a customer or job, what tells it apart besides its name, so a Topside customer filed under another name can still be found (core/qb_name_check.py)
    phones = models.CharField(max_length=120, blank=True, help_text="For a customer or job: its phone numbers, digits only, separated by spaces.")
    emails = models.CharField(max_length=300, blank=True, help_text="For a customer or job: its email addresses, separated by spaces.")
    contact_name = models.CharField(max_length=200, blank=True, help_text="For a customer or job: the Contact (or first and last name) QuickBooks keeps.")
    addresses = models.TextField(blank=True, help_text="For a customer or job: its bill and ship addresses, one per line as street|city|zip.")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "list_id"], name="qbd_record_unique")]
        ordering = ["kind", "full_name"]

    def __str__(self):
        return self.full_name


class QbdUnitMap(Timestamped):
    """Which QuickBooks unit one of our own spellings means on a purchase order line ("bnd" -> "Bundle"). `unit` is stored in the loose form core/qbd_units.norm gives."""
    unit = models.CharField(max_length=40, unique=True)
    qb_unit = models.CharField(max_length=31)

    def __str__(self):
        return f"{self.unit} -> {self.qb_unit}"


class QbdMatch(Timestamped):
    """
    Which QuickBooks Desktop record a Topside customer or job is. Exactly one of contact / job / supplier / subcontractor is set. `confirmed` is false for a suggestion waiting for a person
    to say yes; `rejected` remembers a "no" so the same suggestion does not come back. Nothing is ever created in QuickBooks from a guess (rules in core/qbd_match.py).
    """

    class How(models.TextChoices):
        EXACT = "exact", "Same name"
        CLOSE = "close", "Looks the same"
        MAYBE = "maybe", "Might be"
        MANUAL = "manual", "Picked by hand"

    contact = models.ForeignKey("Contact", null=True, blank=True, on_delete=models.CASCADE, related_name="qbd_matches")
    job = models.ForeignKey("Job", null=True, blank=True, on_delete=models.CASCADE, related_name="qbd_matches")
    supplier = models.ForeignKey("Supplier", null=True, blank=True, on_delete=models.CASCADE, related_name="qbd_matches")
    subcontractor = models.ForeignKey("Subcontractor", null=True, blank=True, on_delete=models.CASCADE, related_name="qbd_matches")
    record = models.ForeignKey(QbdRecord, on_delete=models.CASCADE, related_name="matches")
    how = models.CharField(max_length=8, choices=How.choices, default=How.EXACT)
    confirmed = models.BooleanField(default=False, db_index=True)
    rejected = models.BooleanField(default=False)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["contact", "record"], condition=models.Q(contact__isnull=False), name="qbd_match_contact_record"),
            models.UniqueConstraint(fields=["job", "record"], condition=models.Q(job__isnull=False), name="qbd_match_job_record"),
            models.UniqueConstraint(fields=["supplier", "record"], condition=models.Q(supplier__isnull=False), name="qbd_match_supplier_record"),
            models.UniqueConstraint(fields=["subcontractor", "record"], condition=models.Q(subcontractor__isnull=False), name="qbd_match_sub_record"),
            models.CheckConstraint(condition=(
                models.Q(contact__isnull=False, job__isnull=True, supplier__isnull=True, subcontractor__isnull=True)
                | models.Q(contact__isnull=True, job__isnull=False, supplier__isnull=True, subcontractor__isnull=True)
                | models.Q(contact__isnull=True, job__isnull=True, supplier__isnull=False, subcontractor__isnull=True)
                | models.Q(contact__isnull=True, job__isnull=True, supplier__isnull=True, subcontractor__isnull=False)), name="qbd_match_one_target_v2"),
        ]

    def __str__(self):
        return f"{self.contact or self.job or self.supplier or self.subcontractor} -> {self.record}"


class QbdPush(Timestamped):
    """
    One Topside invoice sent (or being sent) to QuickBooks Desktop. One row per invoice, so an invoice can never be queued twice.
    `outcome` says what is known: waiting (queued or with QuickBooks), posted (QuickBooks made it; txn_id is its id), refused (QuickBooks or Topside said no before
    anything was made, so it is safe to send again) or unknown (the answer never came back; check QuickBooks by hand before sending again).
    """

    class Outcome(models.TextChoices):
        WAITING = "waiting", "Waiting"
        POSTED = "posted", "In QuickBooks"
        REFUSED = "refused", "Not made"
        UNKNOWN = "unknown", "Check QuickBooks"
        MANUAL = "manual", "Entered by hand"        # r371: someone typed it into QuickBooks themselves; never sent (core/qbd_start.py)

    invoice = models.OneToOneField("Invoice", on_delete=models.CASCADE, related_name="qbd_push")
    job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="pushes")
    outcome = models.CharField(max_length=8, choices=Outcome.choices, default=Outcome.WAITING, db_index=True)
    txn_id = models.CharField(max_length=40, blank=True)
    ref_number = models.CharField(max_length=20, blank=True)
    amount_cents = models.BigIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    def __str__(self):
        return f"{self.invoice} -> QuickBooks ({self.get_outcome_display()})"


class QbdPaymentPush(Timestamped):
    """
    One Topside customer payment sent (or being sent) to QuickBooks Desktop as a Receive Payment, landing in Undeposited Funds and applied to the invoice it paid.
    Same outcomes and the same "never send twice" rule as QbdPush (core/qbd_payments.py).
    """
    payment = models.OneToOneField("Payment", on_delete=models.CASCADE, related_name="qbd_push")
    job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="payment_pushes")
    outcome = models.CharField(max_length=8, choices=QbdPush.Outcome.choices, default=QbdPush.Outcome.WAITING, db_index=True)
    txn_id = models.CharField(max_length=40, blank=True)
    amount_cents = models.BigIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    def __str__(self):
        return f"{self.payment} -> QuickBooks ({self.get_outcome_display()})"


class QbdOrderPush(Timestamped):
    """
    One Material order sent (or being sent) to QuickBooks Desktop as a purchase order. One row per order, so an order can never be queued twice. Same outcomes and the same
    "never send twice" rule as QbdPush (core/qbd_orders.py). `fingerprint` is a hash of what was sent (supplier, delivery date, each line's text, quantity and item, not its cost),
    so a later change to the order can be noticed; Topside never changes or closes a purchase order in QuickBooks (the accountant's bill does that).
    """
    order = models.OneToOneField("MaterialOrder", on_delete=models.CASCADE, related_name="qbd_push")
    job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="order_pushes")
    outcome = models.CharField(max_length=8, choices=QbdPush.Outcome.choices, default=QbdPush.Outcome.WAITING, db_index=True)
    txn_id = models.CharField(max_length=40, blank=True)
    edit_sequence = models.CharField(max_length=40, blank=True)
    ref_number = models.CharField(max_length=20, blank=True)
    amount_cents = models.BigIntegerField(default=0)
    fingerprint = models.CharField(max_length=40, blank=True)
    line_ids = models.TextField(blank=True, editable=False, help_text="What QuickBooks made of each line, as JSON: its line id, item, quantity, rate and amount. A later update needs the line ids.")
    snapshot = models.TextField(blank=True, editable=False, help_text="What was sent, as JSON: the expected date and, for each line, the Topside line, its text, quantity and item. Lets an update show a before and after, and pair each line with QuickBooks' line.")
    error = models.CharField(max_length=500, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    def __str__(self):
        return f"{self.order} -> QuickBooks ({self.get_outcome_display()})"

    def line_info(self):
        """The saved line answers as a list of dicts ([] when there are none or they cannot be read)."""
        import json
        try:
            data = json.loads(self.line_ids or "[]")
        except ValueError:
            return []
        return data if isinstance(data, list) else []


class QbdOrderUpdate(Timestamped):
    """
    One attempt to change a Material order's purchase order that is already in QuickBooks (core/qbd_order_updates.py; design in docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md).
    Two steps, so a change is never built from stale data: the Web Connector first reads the purchase order from QuickBooks (`check_job`), Topside decides from that fresh answer whether
    it is safe, and only then queues the change (`change_job`). Outcomes: waiting (in progress), posted (updated), refused (nothing was changed, safe to try again, `error` says why),
    unknown (no answer came back to the change: look in QuickBooks before trying again).
    """
    push = models.ForeignKey(QbdOrderPush, null=True, blank=True, on_delete=models.CASCADE, related_name="updates")
    sub_push = models.ForeignKey("QbdSubOrderPush", null=True, blank=True, on_delete=models.CASCADE, related_name="updates", help_text="Set instead of `push` when the purchase order is a subcontractor work order's (core/qbd_sub_order_updates.py).")
    check_job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="order_update_checks")
    change_job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="order_update_changes")
    outcome = models.CharField(max_length=8, choices=QbdPush.Outcome.choices, default=QbdPush.Outcome.WAITING, db_index=True)
    stage = models.CharField(max_length=8, default="check", help_text="check = waiting for QuickBooks' answer to the read; change = the change itself is queued or sent.")
    error = models.CharField(max_length=500, blank=True)
    fingerprint_before = models.CharField(max_length=40, blank=True)
    fingerprint_after = models.CharField(max_length=40, blank=True)
    plan = models.TextField(blank=True, editable=False, help_text="What was asked of QuickBooks, as JSON (the line each Topside line was paired with), kept so the answer can refresh the saved line ids.")
    finished_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-id"]

    def __str__(self):
        return f"Update of {self.push or self.sub_push} ({self.get_outcome_display()})"


class OnboardingProgress(Timestamped):
    """One person's place in the welcome tour and the Getting started checklist (core/onboarding.py). No row yet = a brand new login, who is shown the tour once. Everyone who
    already had a login when this was added got a row marked as done, so only people added later see the tour on their own (anyone can replay it from Getting started)."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="onboarding")
    tour_done_at = models.DateTimeField(null=True, blank=True)
    tour_skipped = models.BooleanField(default=False)
    done_keys = models.JSONField(default=list, blank=True, help_text="The Getting started steps this person has ticked off.")
    # r399: which schedule page the Schedule menu opens for this person (core/schedule_pref.py). Empty = not picked yet: they are asked once.
    schedule_view = models.CharField(max_length=10, blank=True, default="", choices=[("board", "Lanes"), ("day", "Columns"), ("week", "Week by hour")])

    def __str__(self):
        return f"Getting started for {self.user}"


class Feedback(Timestamped):
    """Something a person told the office about Topside itself: a page that confused them, something that did not work, an idea (core/feedback_views.py). Only the page's address
    (never its query, which can hold a search or a name) and title are kept with it, plus the person who sent it. Read by owners on Setup > Feedback."""

    class Kind(models.TextChoices):
        CONFUSING = "confusing", "Something is confusing"
        BROKEN = "broken", "Something is not working"
        IDEA = "idea", "An idea"

    class Status(models.TextChoices):
        NEW = "new", "New"
        SEEN = "seen", "Seen"
        DONE = "done", "Done"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    who = models.CharField(max_length=150, blank=True, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CONFUSING)
    message = models.TextField(max_length=2000)
    page = models.CharField("Page", max_length=300, blank=True, editable=False, help_text="The address of the page they were on (without anything after a ?).")
    page_title = models.CharField(max_length=200, blank=True, editable=False)
    screen = models.CharField(max_length=10, blank=True, editable=False, help_text="phone or computer, from the width of the screen.")
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.NEW, db_index=True)
    note = models.TextField(blank=True, help_text="For the office only: what was done about it.")

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name_plural = "feedback"

    def __str__(self):
        return f"{self.get_kind_display()}: {self.message[:60]}"


class RestoreTest(Timestamped):
    """One restore drill (core/restore_drill.py): a backup loaded into a brand-new scratch database, checked, and thrown away. The live data is never touched. The newest passed one
    tells the Backups page, the Setup hub and the executive summary whether backups have been proven lately."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"

    backup_name = models.CharField(max_length=120)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.RUNNING, db_index=True)
    records = models.PositiveIntegerField(default=0)
    kinds = models.PositiveIntegerField(default=0, help_text="How many kinds of record (tables) the backup held.")
    seconds = models.FloatField(default=0)
    message = models.CharField(max_length=500, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    run_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return f"Restore drill of {self.backup_name} ({self.get_status_display()})"


class QbdSubOrderPush(Timestamped):
    """
    One Subcontractor work order sent (or being sent) to QuickBooks Desktop as a purchase order to the sub's vendor, with one labor line (core/qbd_sub_orders.py; design in
    docs/DESIGN_QBD_SUBCONTRACTOR_POS.md). Same shape and same "never send twice" rule as QbdOrderPush. `fingerprint` is a hash of what was sent so a later change can be noticed;
    Topside never changes or closes the purchase order in QuickBooks (the accountant's bill does that).
    """
    work_order = models.OneToOneField("SubWorkOrder", on_delete=models.CASCADE, related_name="qbd_push")
    job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="sub_order_pushes")
    outcome = models.CharField(max_length=8, choices=QbdPush.Outcome.choices, default=QbdPush.Outcome.WAITING, db_index=True)
    txn_id = models.CharField(max_length=40, blank=True)
    edit_sequence = models.CharField(max_length=40, blank=True)
    ref_number = models.CharField(max_length=20, blank=True)
    amount_cents = models.BigIntegerField(default=0)
    fingerprint = models.CharField(max_length=40, blank=True)
    line_ids = models.TextField(blank=True, editable=False, help_text="What QuickBooks made of the labor line, as JSON: its line id, item, quantity, rate and amount.")
    error = models.CharField(max_length=500, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    def __str__(self):
        return f"{self.work_order} -> QuickBooks ({self.get_outcome_display()})"

    def line_info(self):
        import json
        try:
            data = json.loads(self.line_ids or "[]")
        except ValueError:
            return []
        return data if isinstance(data, list) else []


class StripePayout(Timestamped):
    """
    One Stripe payout as Stripe reported it, and what became of it in QuickBooks. Topside sends ONE bank deposit per payout: the customer payments it covered
    (moved out of Undeposited Funds) less Stripe's fee. One row per Stripe payout id, so a payout can never be queued twice. `lines` is Stripe's own list of what the
    payout held: [{id, type, gross, fee, net, pi}] in cents (pi = the payment_intent that matches Payment.provider_ref). Rules in core/qbd_payouts.py.
    """
    po_id = models.CharField(max_length=60, unique=True)
    arrived_on = models.DateField()
    amount_cents = models.BigIntegerField(help_text="What Stripe sent to the bank.")
    lines = models.JSONField(default=list)
    outcome = models.CharField(max_length=8, blank=True, db_index=True, help_text="Blank until queued. Then the same words as QbdPush: waiting, posted, refused, unknown, or manual (entered by hand, r371).")
    job = models.ForeignKey(QbdJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="payouts")
    txn_id = models.CharField(max_length=40, blank=True)
    error = models.CharField(max_length=500, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-arrived_on", "-id"]

    def __str__(self):
        return f"Stripe payout {self.po_id} ${self.amount_cents / 100:,.2f} on {self.arrived_on}"


class BankAccount(Timestamped):
    """
    A real-world account we import statements for: the checking account or a credit card. Points at the ledger account its money lives in (an asset for
    checking, a liability for a card). Rules in core/banking.py.
    """

    class Kind(models.TextChoices):
        CHECKING = "checking", "Checking or savings"
        CARD = "card", "Credit card"

    name = models.CharField(max_length=100, unique=True)
    account = models.OneToOneField(Account, on_delete=models.PROTECT, related_name="bank_account")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CHECKING)
    charges_positive = models.BooleanField("Charges are positive in the file", default=False,
                                           help_text="Most card statements list purchases as positive amounts. Tick this for those; leave it off for statements that show purchases as negative.")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class BankImport(Timestamped):
    """One statement file that was imported (kept so you can see what came from where)."""
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="imports")
    filename = models.CharField(max_length=200, blank=True)
    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    rows_in_file = models.PositiveIntegerField(default=0)
    rows_added = models.PositiveIntegerField(default=0)
    rows_skipped = models.PositiveIntegerField(default=0, help_text="Rows already imported earlier.")

    class Meta:
        ordering = ["-id"]


class Reconciliation(Timestamped):
    """A month-end check of one account against its bank or card statement. Finished only when the cleared items add up to the statement exactly."""

    class Status(models.TextChoices):
        OPEN = "open", "In progress"
        DONE = "done", "Finished"

    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="reconciliations")
    statement_date = models.DateField()
    beginning_cents = models.BigIntegerField(help_text="What the account held at the start of the statement, in the account's own sign (a card owing money is negative).")
    ending_cents = models.BigIntegerField(help_text="What the statement says the account holds at its end, same sign.")
    status = models.CharField(max_length=5, choices=Status.choices, default=Status.OPEN, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    completed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-statement_date", "-id"]

    def __str__(self):
        return f"{self.bank_account} statement {self.statement_date}"


class BankTransaction(Timestamped):
    """
    One line from a statement. amount_cents is the movement in the account's own sign: money into a bank account is positive; a card purchase is negative
    (it grows what we owe). Statuses: new (needs a home), matched (a payment we already recorded), posted (entered here as a ledger entry), ignored.
    Once a reconciliation includes it, it is locked.
    """

    class Status(models.TextChoices):
        NEW = "new", "Needs review"
        MATCHED = "matched", "Matched"
        POSTED = "posted", "Entered"
        IGNORED = "ignored", "Ignored"

    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="transactions")
    imported = models.ForeignKey(BankImport, on_delete=models.PROTECT, related_name="transactions")
    date = models.DateField(db_index=True)
    description = models.CharField(max_length=300, blank=True)
    amount_cents = models.BigIntegerField()
    balance_cents = models.BigIntegerField(null=True, blank=True)
    fingerprint = models.CharField(max_length=64, editable=False)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.NEW, db_index=True)
    customer_payment = models.ForeignKey("Payment", null=True, blank=True, on_delete=models.SET_NULL, related_name="bank_transactions")
    bill_payment = models.ForeignKey("BillPayment", null=True, blank=True, on_delete=models.SET_NULL, related_name="bank_transactions")
    entry = models.ForeignKey(JournalEntry, null=True, blank=True, on_delete=models.PROTECT, related_name="bank_transactions", help_text="The ledger entry this made (or its card/bank reclass).")
    note = models.CharField(max_length=200, blank=True)
    reconciliation = models.ForeignKey(Reconciliation, null=True, blank=True, on_delete=models.SET_NULL, related_name="transactions")

    class Meta:
        ordering = ["-date", "-id"]
        constraints = [models.UniqueConstraint(fields=["bank_account", "fingerprint"], name="bank_txn_once")]

    def __str__(self):
        return f"{self.date} {self.description[:40]} {self.amount_cents / 100:,.2f}"


class Supplier(Timestamped):
    name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    account_number = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True, help_text="Where purchase orders are emailed. Leave empty to type one each time.")

    def __str__(self):
        return self.name


class Bill(Timestamped):
    """
    A bill we owe: from a supplier or a subcontractor, optionally tied to one of our purchase orders. Lines say what it was for
    (an expense account each, and the job if it belongs to one). Never edited into a different bill and never deleted: a mistake is
    voided and entered again, so the books keep the trail. Voiding and entering are blocked in a locked month (core/books.py).
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        VOID = "void", "Void"

    class Terms(models.TextChoices):
        RECEIPT = "receipt", "Due on receipt"
        NET15 = "net15", "Net 15"
        NET30 = "net30", "Net 30"
        NET45 = "net45", "Net 45"
        NET60 = "net60", "Net 60"

    TERM_DAYS = {"receipt": 0, "net15": 15, "net30": 30, "net45": 45, "net60": 60}

    supplier = models.ForeignKey(Supplier, null=True, blank=True, on_delete=models.PROTECT, related_name="bills")
    subcontractor = models.ForeignKey(Subcontractor, null=True, blank=True, on_delete=models.PROTECT, related_name="bills")
    purchase_order = models.ForeignKey("MaterialOrder", null=True, blank=True, on_delete=models.SET_NULL, related_name="bills")
    bill_number = models.CharField("Vendor's invoice number", max_length=40, blank=True)
    bill_date = models.DateField()
    due_date = models.DateField()
    terms = models.CharField(max_length=10, choices=Terms.choices, default=Terms.NET30)
    memo = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=5, choices=Status.choices, default=Status.OPEN, db_index=True)
    voided_at = models.DateTimeField(null=True, blank=True, editable=False)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    void_reason = models.CharField(max_length=200, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    receipt = models.FileField(upload_to="receipts/%Y/%m/", blank=True, editable=False, help_text="Photo of the receipt, kept by Quick expense. Served only to logins that may view bills.")

    class Meta:
        ordering = ["-bill_date", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(supplier__isnull=False, subcontractor__isnull=True) | models.Q(supplier__isnull=True, subcontractor__isnull=False)),
                name="bill_one_vendor"),
        ]

    def __str__(self):
        return f"Bill {self.bill_number or self.pk} from {self.vendor_name}"

    @property
    def vendor_name(self):
        return str(self.supplier or self.subcontractor or "")

    @property
    def total_cents(self):
        return sum(line.amount_cents for line in self.lines.all())

    @property
    def paid_cents(self):
        return sum(p.amount_cents for p in self.payments.all() if p.status == BillPayment.Status.OK)

    @property
    def balance_cents(self):
        return 0 if self.status == self.Status.VOID else self.total_cents - self.paid_cents


class BillPayment(Timestamped):
    """Money we paid toward a bill. Never edited or deleted: a mistake is voided (and the bill's balance comes back)."""

    class Method(models.TextChoices):
        CHECK = "check", "Check"
        ACH = "ach", "ACH / bank transfer"
        CARD = "card", "Card"
        CASH = "cash", "Cash"

    class Status(models.TextChoices):
        OK = "ok", "Paid"
        VOID = "void", "Void"

    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=5, choices=Method.choices)
    amount_cents = models.PositiveBigIntegerField()
    paid_on = models.DateField()
    reference = models.CharField(max_length=100, blank=True, help_text="Check number, last 4 of the card, confirmation number.")
    status = models.CharField(max_length=4, choices=Status.choices, default=Status.OK, db_index=True)
    voided_at = models.DateTimeField(null=True, blank=True, editable=False)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    void_reason = models.CharField(max_length=200, blank=True, editable=False)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["paid_on", "id"]

    def __str__(self):
        return f"{self.get_method_display()} ${self.amount_cents / 100:,.2f} on {self.paid_on}"


class BillLine(models.Model):
    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="lines")
    description = models.CharField(max_length=300, blank=True)
    account = models.ForeignKey(ExpenseAccount, on_delete=models.PROTECT, related_name="bill_lines")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.PROTECT, related_name="bill_lines")
    work_order = models.ForeignKey("SubWorkOrder", null=True, blank=True, on_delete=models.PROTECT, related_name="bill_lines",
                                   help_text="Subcontractor bills only: the work order this line pays for. Paying the bill then records a sub payment on it, so job cost stays right.")
    amount_cents = models.PositiveBigIntegerField()

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.description or self.account} {self.amount_cents / 100:,.2f}"


class MaterialOrder(Timestamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PLACED = "placed", "Placed"
        CONFIRMED = "confirmed", "Confirmed"
        PARTIAL = "partial", "Partly delivered"
        DELIVERED = "delivered", "Delivered"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="material_orders")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    placed_at = models.DateTimeField(null=True, blank=True)
    delivery_date = models.DateField(null=True, blank=True)
    delivery_window = models.CharField(max_length=50, blank=True, help_text="e.g. 7-10am")
    delivery_address_override = models.CharField(max_length=300, blank=True)
    source_ref = models.CharField(max_length=40, blank=True, db_index=True, editable=False, help_text="PO or bill number in QuickBooks, when imported from there.")
    po_number = models.CharField("PO number", max_length=20, blank=True, db_index=True, help_text="The purchase order number printed on the order. Filled in automatically from the counter on Setup > Job numbers.")
    delivery_note = models.CharField(max_length=300, blank=True)
    confirmation_no = models.CharField("Supplier confirmation #", max_length=40, blank=True, help_text="The number the supplier gave when they confirmed the order.")
    confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False, help_text="When it actually arrived (set when marked delivered).")
    delivered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    promised_date = models.DateField(null=True, blank=True, editable=False, help_text="The first delivery date given, so a slipped date shows.")
    emailed_at = models.DateTimeField(null=True, blank=True, editable=False, help_text="When the purchase order was last emailed to the supplier.")
    emailed_to = models.CharField(max_length=200, blank=True, editable=False)

    def __str__(self):
        return f"{self.supplier} order for {self.job}"

    def save(self, *args, **kwargs):
        if self.delivery_date and not self.promised_date:
            self.promised_date = self.delivery_date                      # the first date given is the promise; later changes show as a slip
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list(kwargs["update_fields"]) + ["promised_date"]
        super().save(*args, **kwargs)


class MaterialOrderLine(models.Model):
    order = models.ForeignKey(MaterialOrder, on_delete=models.CASCADE, related_name="lines")
    price_book_item = models.ForeignKey(PriceBookItem, null=True, blank=True, on_delete=models.SET_NULL)
    description = models.CharField(max_length=300, blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_cost_cents = cents()
    color = models.CharField(max_length=100, blank=True, help_text="Color / spec selection. Wrong color = expensive mistake.")
    unit = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return self.description or str(self.price_book_item)

    def save(self, *args, **kwargs):
        if self.price_book_item_id:
            if not self.unit_cost_cents:
                self.unit_cost_cents = self.price_book_item.cost_cents
            if not self.description:
                self.description = self.price_book_item.name
        super().save(*args, **kwargs)


class OrderReceipt(Timestamped):
    """One delivery that arrived against a purchase order (a truck can bring only part of it). Rules in core/order_flow.py."""
    order = models.ForeignKey(MaterialOrder, on_delete=models.CASCADE, related_name="receipts")
    received_on = models.DateField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["received_on", "id"]


class OrderReceiptLine(models.Model):
    receipt = models.ForeignKey(OrderReceipt, on_delete=models.CASCADE, related_name="lines")
    order_line = models.ForeignKey(MaterialOrderLine, on_delete=models.CASCADE, related_name="receipt_lines")
    quantity = models.DecimalField(max_digits=10, decimal_places=2)


# --------------------------------------------------------------------------
# Material lists: what a job needs, before (and alongside) the orders to suppliers
# --------------------------------------------------------------------------
class MaterialTemplate(Timestamped):
    """A standard list the office writes once ("Standard re-roof"). Starting a job's list from it copies it, so editing it later never changes jobs already started."""
    name = models.CharField(max_length=120, unique=True)
    active = models.BooleanField(default=True, help_text="Untick to stop offering it on jobs without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class MaterialTemplateItem(models.Model):
    template = models.ForeignKey(MaterialTemplate, on_delete=models.CASCADE, related_name="items")
    price_book_item = models.ForeignKey(PriceBookItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    description = models.CharField(max_length=300, blank=True, help_text="Use {shingle} or {fixture} where the color goes, like \"Ridge cap, {shingle}\"; the job's colors fill them in.")
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit = models.CharField(max_length=20, blank=True, help_text="sq, bnd, ea, roll, can, pc ...")
    note = models.CharField(max_length=200, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.description or str(self.price_book_item or "")

    def save(self, *args, **kwargs):
        if self.price_book_item_id:
            if not self.description:
                self.description = self.price_book_item.name
            if not self.unit:
                self.unit = UNIT_SHORT.get(self.price_book_item.unit, self.price_book_item.unit)
        super().save(*args, **kwargs)


UNIT_SHORT = {"sq": "sq", "lf": "lf", "ea": "ea", "hr": "hr", "bundle": "bnd"}      # price book unit -> the short form used on purchase orders


class MaterialList(Timestamped):
    """The materials one job needs. Office edits it and checks items off; crews see it read-only."""
    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="material_list")
    shingle_color = models.CharField(max_length=100, blank=True)
    fixture_color = models.CharField(max_length=100, blank=True, help_text="Pipe boots, vents, drip edge and the like.")
    delivery_note = models.CharField(max_length=300, blank=True, help_text="Where and when to deliver, like \"driveway, not blocking cars, Friday 9/25\".")

    def __str__(self):
        return f"Materials for {self.job}"


class MaterialListItem(models.Model):
    material_list = models.ForeignKey(MaterialList, on_delete=models.CASCADE, related_name="items")
    price_book_item = models.ForeignKey(PriceBookItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    description = models.CharField(max_length=300, blank=True, help_text="{shingle} and {fixture} are replaced by the list's colors.")
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit = models.CharField(max_length=20, blank=True)
    note = models.CharField(max_length=200, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    checked_at = models.DateTimeField(null=True, blank=True)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    order = models.ForeignKey("MaterialOrder", null=True, blank=True, on_delete=models.SET_NULL, related_name="list_items", editable=False)   # the purchase order this line went on

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.description or str(self.price_book_item or "")

    @property
    def checked(self):
        return self.checked_at is not None

    def save(self, *args, **kwargs):
        if self.price_book_item_id:
            if not self.description:
                self.description = self.price_book_item.name
            if not self.unit:
                self.unit = UNIT_SHORT.get(self.price_book_item.unit, self.price_book_item.unit)
        super().save(*args, **kwargs)


# --------------------------------------------------------------------------
# Scheduling and labor
# --------------------------------------------------------------------------
class ScheduleEntry(Timestamped):
    """One visit. A job produces many entries; a multi-day install is several."""

    class Kind(models.TextChoices):
        ESTIMATE = "estimate", "Estimate appointment"
        INSPECTION = "inspection", "Inspection"
        DELIVERY = "delivery", "Material delivery"
        TEAROFF = "tearoff", "Tear-off"
        INSTALL = "install", "Install"
        CLEANUP = "cleanup", "Cleanup"
        WALKTHROUGH = "walkthrough", "Final walkthrough"
        PUNCH_LIST = "punch_list", "Punch list"
        PMP = "pmp", "PMP"                               # r408: a preventive maintenance visit
        EMERGENCY = "emergency", "Emergency tarp"       # r405: added on top of the crew's day, never a clash, shown first

    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        CONFIRMED = "confirmed", "Confirmed"
        IN_PROGRESS = "in_progress", "In progress"
        DONE = "done", "Done"
        RAINED_OUT = "rained_out", "Rained out"
        CANCELLED = "cancelled", "Cancelled"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="schedule_entries")
    kind = models.CharField(max_length=15, choices=Kind.choices)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    assigned_crew = models.ForeignKey(Crew, null=True, blank=True, on_delete=models.SET_NULL, related_name="schedule_entries")
    assigned_subcontractor = models.ForeignKey(Subcontractor, null=True, blank=True, on_delete=models.SET_NULL, related_name="schedule_entries")
    employees = models.ManyToManyField(Employee, blank=True, related_name="schedule_entries")
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PLANNED)
    rescheduled_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="rescheduled_to")
    notes = models.TextField(blank=True)
    hcp_ref = models.CharField(max_length=100, blank=True, help_text="Housecall Pro job number")         # the day it came from, like 1800-3 (see core/job_merge.py)

    class Meta:
        ordering = ["starts_at"]
        verbose_name_plural = "schedule entries"

    def __str__(self):
        return f"{self.get_kind_display()} {self.starts_at:%b %d} ({self.job})"

    def clean(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({"ends_at": "End must be after start."})
        if self.assigned_crew_id and self.assigned_subcontractor_id:
            raise ValidationError("Assign either an in-house crew or a subcontractor, not both.")

    def conflicts(self):
        """Other active entries overlapping this one for the same crew or sub.

        Surfaced as a warning in the admin rather than blocked, because a
        dispatcher can legitimately stack a short delivery on a busy crew.
        """
        if not (self.starts_at and self.ends_at):
            return ScheduleEntry.objects.none()
        qs = (
            ScheduleEntry.objects.exclude(pk=self.pk)
            .exclude(status__in=[self.Status.RAINED_OUT, self.Status.CANCELLED])
            .filter(starts_at__lt=self.ends_at, ends_at__gt=self.starts_at)
        )
        if self.assigned_crew_id:
            return qs.filter(assigned_crew_id=self.assigned_crew_id)
        if self.assigned_subcontractor_id:
            return qs.filter(assigned_subcontractor_id=self.assigned_subcontractor_id)
        return qs.none()


class TimeEntry(Timestamped):
    """In-house hours. Crews clock in through Housecall Pro; rows arrive by import."""

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual"
        HCP_IMPORT = "hcp_import", "Housecall Pro import"
        CLOCK = "clock", "Time clock"

    class Activity(models.TextChoices):
        JOB = "job", "On a job"
        SHOP = "shop", "Shop / yard"
        TRAVEL = "travel", "Travel"
        TRAINING = "training", "Training / meeting"
        OFFICE = "office", "Office"            # r372: hourly office staff clocking in from the dashboard

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="time_entries")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.CASCADE, related_name="time_entries", help_text="Leave empty for shop, travel or training time.")
    activity = models.CharField(max_length=10, choices=Activity.choices, default=Activity.JOB, help_text="Time that is not on a job still counts as paid time on the clock.")
    schedule_entry = models.ForeignKey(ScheduleEntry, null=True, blank=True, on_delete=models.SET_NULL, related_name="time_entries")
    clock_in = models.DateTimeField()
    clock_out = models.DateTimeField(null=True, blank=True)
    break_minutes = models.PositiveSmallIntegerField(default=0)
    hourly_rate_cents = cents(help_text="No longer used (r332). Kept so nothing is lost; pay is kept in QuickBooks.")
    approved_by = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_time_entries")
    approved_at = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.MANUAL)
    external_id = models.CharField(max_length=100, blank=True, help_text="ID from the source system, to make re-imports idempotent")
    # r272 geofencing: where the phone was at the moment of the punch (never tracked in between), and how far that was from the job site
    in_lat = models.FloatField(null=True, blank=True, editable=False)
    in_lng = models.FloatField(null=True, blank=True, editable=False)
    in_accuracy_m = models.PositiveIntegerField(null=True, blank=True, editable=False)
    in_distance_m = models.PositiveIntegerField(null=True, blank=True, editable=False)
    out_lat = models.FloatField(null=True, blank=True, editable=False)
    out_lng = models.FloatField(null=True, blank=True, editable=False)
    out_accuracy_m = models.PositiveIntegerField(null=True, blank=True, editable=False)
    out_distance_m = models.PositiveIntegerField(null=True, blank=True, editable=False)
    geo_flag = models.CharField(max_length=12, blank=True, default="", editable=False, help_text="far = punched away from the job site; no_location = the phone would not say where it was.")
    geo_reviewed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-clock_in"]
        verbose_name_plural = "time entries"
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"],
                condition=~Q(external_id=""),
                name="uniq_time_entry_source_external_id",
            ),
            # Nobody can be clocked in twice at once (also stops a double-tap on the time clock).
            models.UniqueConstraint(
                fields=["employee"],
                condition=Q(clock_out__isnull=True),
                name="one_open_time_entry_per_employee",
            ),
            # A job entry has a job; shop, travel and training time has none.
            models.CheckConstraint(
                condition=(Q(activity="job", job__isnull=False) | (~Q(activity="job") & Q(job__isnull=True))),
                name="time_entry_job_matches_activity",
            ),
        ]

    def __str__(self):
        return f"{self.employee} {self.clock_in:%b %d}"

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.activity == self.Activity.JOB and not self.job_id:
            raise ValidationError({"job": "Pick the job, or choose shop, travel or training as the kind of time."})
        if self.activity != self.Activity.JOB and self.job_id:
            raise ValidationError({"activity": "Shop, travel and training time has no job. Clear the job, or set the kind to 'On a job'."})

    @property
    def where(self):
        """The job number, or the kind of non-job time."""
        return self.job.job_number if self.job_id else self.get_activity_display()

    @property
    def hours(self):
        if not self.clock_out:
            return Decimal(0)
        secs = (self.clock_out - self.clock_in).total_seconds() - self.break_minutes * 60
        return Decimal(max(secs, 0)) / Decimal(3600)


class TimeCorrection(Timestamped):
    """
    A crew member's request to fix their hours: change a finished time entry, or add a shift they
    forgot to clock. Nothing changes until the office approves it (see core/corrections.py).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Denied"
        WITHDRAWN = "withdrawn", "Withdrawn"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="time_corrections")
    time_entry = models.ForeignKey(TimeEntry, null=True, blank=True, on_delete=models.SET_NULL, related_name="corrections", help_text="The entry to fix. Empty means a shift that was never clocked.")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.CASCADE, related_name="time_corrections", help_text="Empty when the entry being fixed is shop, travel or training time.")
    clock_in = models.DateTimeField(help_text="The times the person says are right.")
    clock_out = models.DateTimeField()
    break_minutes = models.PositiveSmallIntegerField(default=0)
    old_clock_in = models.DateTimeField(null=True, blank=True, help_text="What the entry said when the request was made.")
    old_clock_out = models.DateTimeField(null=True, blank=True)
    old_break_minutes = models.PositiveSmallIntegerField(default=0)
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee} {self.clock_in:%b %d} ({self.get_status_display()})"

    @property
    def hours(self):
        secs = (self.clock_out - self.clock_in).total_seconds() - self.break_minutes * 60
        return Decimal(max(secs, 0)) / Decimal(3600)

    @property
    def old_hours(self):
        if not (self.old_clock_in and self.old_clock_out):
            return Decimal(0)
        secs = (self.old_clock_out - self.old_clock_in).total_seconds() - self.old_break_minutes * 60
        return Decimal(max(secs, 0)) / Decimal(3600)


class SubWorkOrder(Timestamped):
    class Status(models.TextChoices):
        OFFERED = "offered", "Offered"
        ACCEPTED = "accepted", "Accepted"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETE = "complete", "Complete"
        PAID = "paid", "Paid"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="sub_work_orders")
    subcontractor = models.ForeignKey(Subcontractor, on_delete=models.PROTECT, related_name="work_orders")
    scope = models.CharField(max_length=100, help_text="Tear-off, install, gutters...")
    agreed_squares = models.DecimalField(max_digits=7, decimal_places=2)
    rate_per_square_cents = cents()
    po_number = models.CharField("PO number", max_length=20, blank=True, db_index=True, help_text="Filled in the first time you print the purchase order (from the counter on Setup > Job numbers).")
    po_breakdown = models.TextField("Job description and breakdown", blank=True, help_text="Printed on the purchase order, one line per item, for example: Tear off and replace 51 squares...  - 26 squares 7 pitch or less ($1,820).")
    po_total_cents = models.PositiveBigIntegerField("PO total", null=True, blank=True, help_text="The total printed on the purchase order. Leave empty to print squares times rate.")
    po_schedule = models.CharField("Install dates", max_length=200, blank=True, help_text="For example: Monday 10/19 and Tuesday 10/20.")
    po_notes = models.TextField("Special instructions", blank=True, help_text="Printed in capitals under the project manager, for example: ice and water shield in valleys.")
    final_squares = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True, help_text="As-built. Payout follows this, not the report.")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OFFERED)

    def __str__(self):
        return f"{self.subcontractor} {self.scope} ({self.job})"

    def save(self, *args, **kwargs):
        if not self.rate_per_square_cents:
            self.rate_per_square_cents = self.subcontractor.default_rate_per_square_cents
        super().save(*args, **kwargs)

    @property
    def agreed_total_cents(self):
        return int((self.agreed_squares * self.rate_per_square_cents).quantize(Decimal(1)))

    @property
    def final_total_cents(self):
        sq = self.final_squares if self.final_squares is not None else self.agreed_squares
        return int((sq * self.rate_per_square_cents).quantize(Decimal(1)))


class SubPayment(Timestamped):
    class Kind(models.TextChoices):
        DRAW = "draw", "Draw"
        FINAL = "final", "Final"
        CHARGEBACK = "chargeback", "Chargeback (deducted)"

    work_order = models.ForeignKey(SubWorkOrder, on_delete=models.CASCADE, related_name="payments")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.DRAW)
    amount_cents = cents(help_text="Always positive. Chargebacks are subtracted by kind.")
    paid_at = models.DateField()
    reference = models.CharField(max_length=100, blank=True)
    bill_payment = models.ForeignKey("BillPayment", null=True, blank=True, on_delete=models.CASCADE, related_name="sub_payments", editable=False,
                                     help_text="Set when this came from paying a subcontractor bill (core/bills.py). Voiding that payment removes this row.")
    bill_line = models.ForeignKey("BillLine", null=True, blank=True, on_delete=models.CASCADE, related_name="sub_payments", editable=False)

    def __str__(self):
        return f"{self.get_kind_display()} ${self.amount_cents / 100:,.2f}"


# --------------------------------------------------------------------------
# Money in
# --------------------------------------------------------------------------
class Invoice(Timestamped):
    class Kind(models.TextChoices):
        DEPOSIT = "deposit", "Deposit"
        PROGRESS = "progress", "Progress"
        FINAL = "final", "Final"
        SUPPLEMENT = "supplement", "Supplement"
        DEPRECIATION = "depreciation", "Depreciation release"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"
        VOID = "void", "Void"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="invoices")
    kind = models.CharField(max_length=15, choices=Kind.choices, default=Kind.FINAL)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.DRAFT)
    due_date = models.DateField(null=True, blank=True)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=4, default=0)
    sent_at = models.DateTimeField(null=True, blank=True)
    source_ref = models.CharField(max_length=40, blank=True, db_index=True, editable=False, help_text="Invoice number in QuickBooks, when imported from there.")
    # The customer's private link to this invoice (see core/invoice_share.py). The token is a secret: whoever has the address can open the page.
    share_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    first_viewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_viewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    view_count = models.PositiveIntegerField(default=0, editable=False)
    qbo_id = models.CharField(max_length=30, blank=True, db_index=True, editable=False, help_text="QuickBooks' internal id for this invoice (set when payments are pulled, and when Topside creates the invoice there).")
    qbo_sync_token = models.CharField(max_length=20, blank=True, editable=False)
    qbo_hash = models.CharField(max_length=64, blank=True, editable=False, help_text="Fingerprint of what was last sent to QuickBooks, to tell whether it changed since.")
    qbo_synced_at = models.DateTimeField(null=True, blank=True, editable=False)
    qbo_error = models.CharField(max_length=300, blank=True, editable=False)
    qbo_pay_url = models.CharField(max_length=600, blank=True, editable=False, help_text="QuickBooks' online payment page for this invoice.")
    # Progress billing (AIA-style pay application, core/pay_apps.py): set only on invoices made as an application for payment.
    application_no = models.PositiveSmallIntegerField(null=True, blank=True, editable=False)
    period_to = models.DateField(null=True, blank=True, editable=False)
    app_data = models.JSONField(null=True, blank=True, editable=False, help_text="The application's figures as they were when it was made, so later changes never rewrite an earlier application.")

    def __str__(self):
        return f"{self.get_kind_display()} invoice for {self.job}"

    @property
    def subtotal_cents(self):
        return sum(line.total_cents for line in self.lines.all())

    @property
    def total_cents(self):
        sub = self.subtotal_cents
        return sub + int((Decimal(sub) * self.tax_rate).quantize(Decimal(1)))

    @property
    def paid_cents(self):
        if "payments" in getattr(self, "_prefetched_objects_cache", {}):          # a list page that already loaded the payments: no query per invoice
            return sum(p.amount_cents for p in self.payments.all())
        return self.payments.aggregate(t=Sum("amount_cents"))["t"] or 0

    @property
    def credit_cents(self):
        """Credit memos still standing (voided ones do not count)."""
        if "credits" in getattr(self, "_prefetched_objects_cache", {}):
            return sum(c.amount_cents for c in self.credits.all() if c.status == CreditMemo.Status.OK)
        return self.credits.filter(status=CreditMemo.Status.OK).aggregate(t=Sum("amount_cents"))["t"] or 0

    @property
    def balance_cents(self):
        """Always computed, never stored. Negative means the customer has overpaid or been credited more than they paid (we owe them a refund)."""
        return self.total_cents - self.paid_cents - self.credit_cents


class CreditMemo(Timestamped):
    """
    A credit against an invoice: a price cut after the fact, a returned deposit, a goodwill discount. It lowers the invoice's balance and is
    numbered and dated. Never edited or deleted: a mistaken one is voided. Paying money back is a separate step (a negative Payment, core/credits.py).
    Issuing and voiding are blocked in a locked month (core/books.py).
    """

    class Status(models.TextChoices):
        OK = "ok", "Issued"
        VOID = "void", "Void"

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="credits")
    amount_cents = models.PositiveBigIntegerField()
    issued_on = models.DateField()
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=4, choices=Status.choices, default=Status.OK, db_index=True)
    voided_at = models.DateTimeField(null=True, blank=True, editable=False)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    void_reason = models.CharField(max_length=200, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["issued_on", "id"]

    def __str__(self):
        return f"{self.number} ${self.amount_cents / 100:,.2f}"

    @property
    def number(self):
        return f"CM-{self.pk:05d}" if self.pk else "CM-new"


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    description = models.CharField(max_length=300)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_price_cents = cents()

    def __str__(self):
        return self.description

    @property
    def total_cents(self):
        return int((self.quantity * self.unit_price_cents).quantize(Decimal(1)))


class SovLine(Timestamped):
    """One work item in a job's schedule of values (the list a progress-billing application is measured against)."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="sov_lines")
    description = models.CharField(max_length=300)
    scheduled_cents = cents()
    change_order = models.BooleanField(default=False, help_text="Added after the contract was signed")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["change_order", "sort_order", "id"]

    def __str__(self):
        return self.description


class PayAppLine(models.Model):
    """What one application for payment claims on one schedule-of-values item."""
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="app_lines")
    sov_line = models.ForeignKey(SovLine, on_delete=models.PROTECT, related_name="app_lines")
    work_cents = cents(help_text="Work completed this period")
    stored_cents = cents(help_text="Materials presently stored (not yet installed) as of this application")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["invoice", "sov_line"], name="payapp_line_once")]


class Payment(Timestamped):
    class Method(models.TextChoices):
        CARD = "card", "Card"
        CHECK = "check", "Check"
        ACH = "ach", "ACH"
        INSURANCE_CHECK = "insurance_check", "Insurance check"
        CASH = "cash", "Cash"

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="payments")
    method = models.CharField(max_length=16, choices=Method.choices)
    amount_cents = cents(help_text="Negative for refunds.")
    received_at = models.DateField()
    reference = models.CharField(max_length=100, blank=True, help_text="Check number, Stripe ID...")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    # Where the payment came from, when it was not typed in by hand. provider_ref is unique per provider, so pulling twice never counts a payment twice.
    provider = models.CharField(max_length=20, blank=True, editable=False, help_text="'quickbooks' when pulled from QuickBooks.")
    provider_ref = models.CharField(max_length=80, blank=True, editable=False, help_text="The provider's id for this payment (QuickBooks payment id, then the invoice id it paid).")
    fee_cents = models.PositiveIntegerField(default=0, editable=False, help_text="Card fee collected on top of amount_cents (not part of the invoice). Set by Record a payment when Branding has a card fee percent.")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "provider_ref"], condition=~models.Q(provider_ref=""), name="payment_provider_ref_once")]

    def __str__(self):
        return f"{self.get_method_display()} ${self.amount_cents / 100:,.2f}"


# --------------------------------------------------------------------------
# Files, permits, warranties, notes, comms
# --------------------------------------------------------------------------
class JobFile(Timestamped):
    class Kind(models.TextChoices):
        PHOTO = "photo", "Photo"
        VIDEO = "video", "Video"
        REPORT = "report", "Report"
        CONTRACT = "contract", "Contract"
        PERMIT = "permit", "Permit"
        RECEIPT = "receipt", "Receipt"
        OTHER = "other", "Other"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="files")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PHOTO)
    file = models.FileField(upload_to="job_files/%Y/%m/")
    caption = models.CharField(max_length=300, blank=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    tags = models.CharField(max_length=200, blank=True, help_text="Comma separated: before, after, damage, install")
    # Photos taken in the app (core/photos.py): a small thumbnail, an optional marked-up copy, where and which visit
    thumb = models.FileField(upload_to="job_files/thumbs/%Y/%m/", blank=True, editable=False)
    annotated = models.FileField(upload_to="job_files/marked/%Y/%m/", blank=True, editable=False)
    latitude = models.FloatField(null=True, blank=True, editable=False)
    longitude = models.FloatField(null=True, blank=True, editable=False)
    visit = models.ForeignKey("ScheduleEntry", null=True, blank=True, on_delete=models.SET_NULL, related_name="photos", editable=False)
    hcp_attachment_id = models.CharField(max_length=100, blank=True, db_index=True, editable=False, help_text="Housecall Pro's ID for this file when it was copied across, so it is never copied twice.")

    def __str__(self):
        return self.caption or self.file.name


class VisitLine(Timestamped):
    """One piece of work planned for (or done on) a visit, like "Tear off north slope, 14 squares". No money: totals stay on the job."""
    visit = models.ForeignKey(ScheduleEntry, on_delete=models.CASCADE, related_name="work_items")
    description = models.CharField(max_length=300)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=30, blank=True, help_text="squares, feet, sheets...")
    done = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "work item"
        verbose_name_plural = "work items"

    def __str__(self):
        return self.text

    @property
    def text(self):
        qty = ""
        if self.quantity is not None:
            qty = f" ({self.quantity.normalize():f}{' ' + self.unit if self.unit else ''})"
        return f"{self.description}{qty}"


class Permit(Timestamped):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="permits")
    jurisdiction = models.CharField(max_length=200)
    permit_number = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=50, blank=True)
    applied_at = models.DateField(null=True, blank=True)
    issued_at = models.DateField(null=True, blank=True)
    inspection_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return f"{self.jurisdiction} {self.permit_number}".strip()


class Warranty(Timestamped):
    class Type(models.TextChoices):
        WORKMANSHIP = "workmanship", "Workmanship"
        MANUFACTURER = "manufacturer", "Manufacturer"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="warranties")
    type = models.CharField(max_length=15, choices=Type.choices)
    starts_on = models.DateField()
    expires_on = models.DateField(null=True, blank=True)
    file = models.ForeignKey(JobFile, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name_plural = "warranties"

    def __str__(self):
        return f"{self.get_type_display()} warranty ({self.job})"


class Note(Timestamped):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    body = models.TextField()
    pinned = models.BooleanField(default=False)
    for_quickbooks = models.BooleanField("Send to QuickBooks", default=False, help_text="Tick to put this note in the Notes box of the job's customer in QuickBooks (when sending notes is turned on).")
    visit = models.ForeignKey("ScheduleEntry", null=True, blank=True, on_delete=models.SET_NULL, related_name="day_notes", editable=False,
                              help_text="The day (visit) this note belongs to, so the job page can show notes day by day.")

    class Meta:
        ordering = ["-pinned", "-created_at"]
        indexes = [models.Index(fields=["-created_at"], name="note_created_idx")]

    def __str__(self):
        return self.body[:60]

    def save(self, *args, **kwargs):
        if self._state.adding and self.visit_id is None and self.job_id:        # a new note goes on today's visit when there is exactly one
            today = timezone.localdate()
            todays = [v for v in ScheduleEntry.objects.filter(job_id=self.job_id).exclude(status__in=["cancelled", "rained_out"]) if timezone.localtime(v.starts_at).date() == today]
            if len(todays) == 1:
                self.visit_id = todays[0].pk
        super().save(*args, **kwargs)
        if "@" in (self.body or "") or (not self._state.adding and self.mentions.filter(seen_at__isnull=True).exists()):      # r178: @mentions (core/mentions.py)
            from . import mentions
            try:
                mentions.sync(self)
            except Exception:                                                   # noqa: BLE001  a mention problem must never lose a note
                import logging
                logging.getLogger(__name__).exception("Could not sync mentions for note %s", self.pk)


class Mention(Timestamped):
    """Someone was @mentioned in a job note (core/mentions.py). Stays on their Mentions page until they say they saw it."""
    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="mentions")
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE, related_name="mentions")
    seen_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["note", "employee"], name="uniq_mention_per_note")]


class Communication(Timestamped):
    class Channel(models.TextChoices):
        SMS = "sms", "Text"
        EMAIL = "email", "Email"
        CALL = "call", "Call"

    class Direction(models.TextChoices):
        IN = "in", "Inbound"
        OUT = "out", "Outbound"

    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="communications")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="communications")
    channel = models.CharField(max_length=6, choices=Channel.choices)
    direction = models.CharField(max_length=3, choices=Direction.choices)
    body = models.TextField(blank=True)
    sent_at = models.DateTimeField()
    by_staff = models.BooleanField(default=False, editable=False, help_text="A person on the team did this (logged a call, sent a link, sent a reminder), not an automatic message. Used by the Response times report.")

    class Meta:
        ordering = ["-sent_at"]
        indexes = [models.Index(fields=["-sent_at"], name="comm_sent_idx")]

    def __str__(self):
        return f"{self.get_channel_display()} {self.get_direction_display()} {self.sent_at:%b %d}"


class FollowUpPlan(Timestamped):
    """The automatic estimate follow-up emails (core/follow_up_auto.py). One row. Off until someone turns it on; only estimates sent after that day are followed up."""
    enabled = models.BooleanField("Follow up automatically", default=False)
    enabled_on = models.DateField(null=True, blank=True, editable=False, help_text="The day it was turned on. Estimates sent before it are left alone.")
    first_days = models.PositiveSmallIntegerField("First email, days after the estimate went out", default=3)
    second_days = models.PositiveSmallIntegerField("Second email (0 = none)", default=7)
    third_days = models.PositiveSmallIntegerField("Third email (0 = none)", default=14)

    def __str__(self):
        return "Estimate follow-up plan"


class CalendarFeed(Timestamped):
    """A person's private calendar subscription link (core/calendar_feed.py). The long random token in the link is the only key; a new one replaces the old."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_feed")
    token = models.CharField(max_length=64, unique=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Calendar feed for {self.user}"


class ApiKey(Timestamped):
    """A key for the read-only API (core/api.py). Only a fingerprint of the key is kept; the key itself is shown once, when it is made."""
    name = models.CharField(max_length=100, help_text="What this key is for, like Zapier or Reporting sheet.")
    prefix = models.CharField(max_length=16, editable=False, help_text="The first characters of the key, to tell keys apart.")
    key_hash = models.CharField(max_length=64, unique=True, editable=False)
    scopes = models.CharField(max_length=200, help_text="Comma-separated list of what it may read.")
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)
    window_start = models.DateTimeField(null=True, blank=True, editable=False)
    window_count = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.prefix}...)"


class PublicFormHit(models.Model):
    """One use of a public form, kept for a day or two so the form can limit how often one connection (and everyone together) may use it (core/rate_limit.py)."""
    form = models.CharField(max_length=30, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return f"{self.form} {self.ip_address} {self.created_at:%b %d %H:%M}"


class StripeSettings(models.Model):
    """How online payments through Stripe behave (core/stripe_pay.py). The Stripe keys are NOT here: they are set on the web host (STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET)."""
    enabled = models.BooleanField("Let customers pay invoices online with Stripe", default=False)
    allow_card = models.BooleanField("Card", default=True)
    allow_ach = models.BooleanField("Bank transfer (ACH)", default=True)
    pass_card_fee = models.BooleanField("Add the card fee to card payments", default=False, help_text="Uses the Card fee percent in Branding. Bank transfers never carry it. Check the card surcharge rules where you work first.")

    def __str__(self):
        return "Stripe settings"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class ClosePrediction(models.Model):
    """One 'I think this will close' guess on a job (core/close_forecast.py). Never edited or deleted, so the first guess can be compared with what really happened."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="close_predictions")
    percent = models.PositiveSmallIntegerField()
    estimator = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="The job's estimator when the guess was made.")
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.job} {self.percent}%"


class TrackingStart(models.Model):
    """When a kind of measurement began (the Response times report only counts what happened after it, so old estimates do not all look like 'never followed up')."""
    name = models.CharField(max_length=40, unique=True)
    started_at = models.DateTimeField()

    def __str__(self):
        return f"{self.name} since {self.started_at:%b %d, %Y}"


class StageMessage(Timestamped):
    """What the customer is told (text and/or email) when a job moves into this stage. Off until someone turns it on (core/stage_messages.py)."""
    stage = models.OneToOneField(StageDefinition, on_delete=models.CASCADE, related_name="customer_message")
    enabled = models.BooleanField("Send automatically", default=False, help_text="Nothing is sent until this is ticked.")
    send_text = models.BooleanField("Send a text", default=True, help_text="Only to customers who may be texted (agreed to texts, not marked Do not text, with a mobile number).")
    send_email = models.BooleanField("Send an email", default=False, help_text="Only when the customer has an email address and email is set up.")
    text_body = models.TextField("Text wording", blank=True, default="Hi {first_name}, this is {company}. An update on your roof at {address}: {stage}. Reply STOP to opt out.",
                                 help_text="You can use {first_name}, {company}, {address}, {job_number} and {stage}.")
    email_subject = models.CharField("Email subject", max_length=150, blank=True, default="An update on your roof: {stage}")
    email_body = models.TextField("Email wording", blank=True, default="Hi {first_name},\n\nAn update on your roof at {address}: {stage}.\n\nIf you have questions, just reply or call us.\n\n{company}",
                                  help_text="Same fill-in words as the text.")

    class Meta:
        ordering = ["stage__sort_order"]

    def __str__(self):
        return f"Message when a job reaches {self.stage}"


class StageMessageSent(Timestamped):
    """Every attempt: sent, or why it was not (no consent, no number, not set up, failed). Also stops the same message going to the same job twice."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="stage_messages")
    stage = models.ForeignKey(StageDefinition, on_delete=models.CASCADE, related_name="+")
    channel = models.CharField(max_length=5, choices=[("sms", "Text"), ("email", "Email")])
    ok = models.BooleanField(default=False)
    note = models.CharField("Result", max_length=300, blank=True)
    to = models.CharField(max_length=254, blank=True)
    body = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=("job", "stage", "channel"), condition=models.Q(ok=True), name="one_stage_message_per_job_stage_channel")]

    def __str__(self):
        return f"{self.get_channel_display()} to {self.to or 'nobody'} for {self.job_id}: {'sent' if self.ok else self.note}"


class OnMyWaySent(Timestamped):
    """One "on my way" text from a crew member for a visit on a day (core/on_my_way.py). One per visit per day."""
    schedule_entry = models.ForeignKey(ScheduleEntry, on_delete=models.CASCADE, related_name="on_my_way_texts")
    day = models.DateField()
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="on_my_way_texts")
    minutes = models.PositiveSmallIntegerField(default=0, help_text="0 means no arrival time was given.")
    to_number = models.CharField(max_length=20, blank=True)
    body = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["schedule_entry", "day"], name="one_on_my_way_per_visit_day")]

    def __str__(self):
        return f"On my way: {self.schedule_entry_id} on {self.day}"


class ReminderSent(Timestamped):
    """One appointment-reminder text, sent or tried. Stops the same visit being texted twice (see core/reminders.py)."""

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    schedule_entry = models.ForeignKey("ScheduleEntry", on_delete=models.CASCADE, related_name="reminders")
    starts_at = models.DateTimeField(help_text="When the visit was due to start. A visit moved to a new time is reminded again.")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="reminders")
    to_number = models.CharField(max_length=20)
    body = models.TextField()
    status = models.CharField(max_length=6, choices=Status.choices)
    error = models.CharField(max_length=300, blank=True)
    provider_id = models.CharField(max_length=60, blank=True)
    manual = models.BooleanField(default=False, help_text="Sent by someone pressing the button, not by the schedule.")

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["schedule_entry", "starts_at"], condition=Q(status="sent"), name="uniq_reminder_sent_per_visit_time"),
        ]

    def __str__(self):
        return f"{self.get_status_display()} reminder to {self.to_number}"


class ReviewRequest(Timestamped):
    """
    One ask for a review after a finished job (see core/reviews.py). The customer's page is /r/<token>/.
    One row per job: asking again updates it. 'skipped' means we chose not to ask this customer.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Ready to ask"
        ASKED = "asked", "Asked"
        SKIPPED = "skipped", "Not asking"

    class Channel(models.TextChoices):
        TEXT = "sms", "Text"
        EMAIL = "email", "Email"

    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="review_request")
    token = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    channel = models.CharField(max_length=6, choices=Channel.choices, blank=True)
    asked_at = models.DateTimeField(null=True, blank=True)
    asked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    asked_count = models.PositiveSmallIntegerField(default=0)
    view_count = models.PositiveIntegerField(default=0)
    opened_at = models.DateTimeField(null=True, blank=True)
    clicked_at = models.DateTimeField(null=True, blank=True, help_text="They pressed the button that goes to your Google review page.")
    feedback = models.TextField(blank=True)
    feedback_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-asked_at", "-created_at"]

    def __str__(self):
        return f"Review request for {self.job_id} ({self.get_status_display()})"


class SavedFilter(Timestamped):
    """A named set of filters for one list page ("Unassigned installs", "Insurance jobs this month"). See core/saved_filters.py."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_filters")
    path = models.CharField(max_length=200, help_text="The page it belongs to, like /app/core/job/")
    name = models.CharField(max_length=60)
    query = models.CharField(max_length=1000, help_text="The filter part of the address, like stage__id__exact=3&job_type=insurance")
    shared = models.BooleanField(default=False, help_text="Everyone on the team sees it, not just you.")

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["user", "path", "name"], name="uniq_saved_filter_name_per_user_page")]

    def __str__(self):
        return f"{self.name} ({self.path})"


class BrandSettings(models.Model):
    """
    The company's look: name, brand color, logos. There is only ever one row
    (id 1); the admin sends you straight to it. See core/branding.py.
    """

    company_name = models.CharField(max_length=60, default=branding.STOCK_NAME, help_text="Your company's name. Shown in the sidebar and the browser tab, and printed on estimates you give customers.")
    primary_color = models.CharField(
        max_length=7, default=branding.STOCK_COLOR, validators=[branding.validate_brand_color],
        help_text="Your main brand color. It colors buttons, links, active menu items and the boards, and the shades are worked out for you.",
    )
    icon = models.FileField(upload_to="brand/", blank=True, validators=[branding.validate_logo], help_text="Square logo mark, shown beside the company name. Leave empty for the stock roof icon.")
    icon_dark = models.FileField(upload_to="brand/", blank=True, validators=[branding.validate_logo], help_text="Optional version for dark mode (use if your icon is dark).")
    logo = models.FileField(upload_to="brand/", blank=True, validators=[branding.validate_logo], help_text="Wide logo. If you add one, it replaces the icon and name at the top of the sidebar.")
    logo_dark = models.FileField(upload_to="brand/", blank=True, validators=[branding.validate_logo], help_text="Optional wide logo for dark mode.")
    favicon = models.FileField(upload_to="brand/", blank=True, validators=[branding.validate_favicon], help_text="The little icon on the browser tab (PNG, ICO or SVG). Leave empty to use the stock one in your brand color.")
    company_phone = models.CharField("Phone", max_length=40, blank=True, help_text="Printed on estimates.")
    company_email = models.EmailField("Email", blank=True, help_text="Printed on estimates, and customers' replies to emailed estimates come here.")
    company_address = models.CharField("Address", max_length=200, blank=True, help_text="Printed on estimates.")
    license_number = models.CharField("License number", max_length=60, blank=True, help_text="Contractor license, printed on estimates.")
    estimate_valid_days = models.PositiveSmallIntegerField("Estimates are good for (days)", default=30, help_text="Printed as 'Valid until ...'. Use 0 to leave it off.")
    invoice_terms = models.TextField("Invoice payment details", blank=True, help_text="Printed at the bottom of every invoice: how to pay (checks payable to..., where to mail them), late fees, thank-you note. Have your own paperwork or a lawyer confirm the wording.")
    geofence_on = models.BooleanField("Check where crews clock in", default=False, help_text="When a crew member clocks in or out on a job, their phone is asked where it is, once, at that moment. Punches far from the job site are flagged for you to review. Nobody is ever blocked from clocking in. Tell your crews first.")
    geofence_feet = models.PositiveIntegerField("Counts as at the job within (feet)", default=500, null=True, blank=True, help_text="About 500 feet fits most home lots. Use more for big commercial or rural jobs.")
    two_step_required_from = models.DateField("Require two-step sign-in from", null=True, blank=True, help_text="Owners, executives, bookkeepers and accountants must use two-step sign-in (a code from an authenticator app). Until this date they only get a reminder; from this date they are taken to set it up before they can use Topside. Leave empty to not require it yet.")
    require_signature = models.BooleanField("Customers must sign", default=False, help_text="Customers have to draw their signature to accept an estimate or approve a change order online. A signed PDF is saved on the job either way when they sign.")
    estimate_terms = models.TextField("Estimate terms", blank=True, help_text="Printed at the bottom of every estimate: payment terms, warranty, anything the customer agrees to. Have your own paperwork or a lawyer confirm the wording.")
    text_sender_name = models.CharField("Text sender name", max_length=40, default="Topside CRM", blank=True, help_text="The name the text-message service is registered under. The text sign-up page, its agreement wording and the confirmation text say the texts come from this name on behalf of your company. Leave empty to use just the company name.")
    texts_need_consent = models.BooleanField("Only text customers who agreed", default=False, help_text="When on, reminder and review texts sent from here go only to customers whose contact shows they agreed to texts (the sign-up page fills this in; staff can record a verbal or written yes on the contact). Strongly recommended.")
    ask_text_consent = models.BooleanField("Ask customers to agree to texts", default=False, help_text="When a visit is booked for a customer who hasn't agreed to texts, send them one text asking them to reply YES. A YES is recorded on their contact, and reminders then go to them. Each customer is asked once; STOP is always respected.")
    reminders_on = models.BooleanField("Send appointment reminder texts", default=False, help_text="Texts customers the day before a visit. Needs a Twilio number (see the README). Only turn this on once your customers have agreed to get texts.")
    reminder_send_hour = models.PositiveSmallIntegerField("Send reminders from (hour of the day)", default=16, validators=[MaxValueValidator(23)], help_text="24-hour clock, in the company's time zone. 16 means reminders for tomorrow go out from 4 PM today.")
    reminder_message = models.TextField("Reminder text", default=REMINDER_DEFAULT, help_text="You can use {first_name}, {company}, {kind}, {day}, {time} and {address}. Keep it short: long texts cost more.")
    task_reminders_on = models.BooleanField("Send task reminders", default=False, help_text="Each morning, emails (and, for people who chose it, texts) each person their overdue and due-today tasks. Needs the hourly job described in the README; email needs the mail settings.")
    task_reminder_hour = models.PositiveSmallIntegerField("Send task reminders from (hour of the day)", default=7, validators=[MaxValueValidator(23)], help_text="24-hour clock, in the company's time zone. 7 means each person's list goes out from 7 AM.")
    review_url = models.URLField("Google review link", max_length=300, blank=True, help_text="Where happy customers leave a review. In your Google Business Profile choose 'Ask for reviews' and paste the short link here. It must start with https://.")
    review_message = models.TextField("Review request text", blank=True, help_text="Leave empty for the standard wording. You can use {first_name}, {company} and {link} (the link is required so the customer can reach the review page).")
    login_image = models.FileField("Sign-in page photo", upload_to="brand/", blank=True, validators=[branding.validate_login_image], help_text="Optional photo beside the sign-in form on computers (a finished roof or your crew works well). Wide, at least 1600 pixels across, JPG, PNG or WebP, under 3 MB.")
    login_headline = models.CharField("Sign-in welcome line", max_length=100, blank=True, help_text="Shown above the sign-in form. Leave empty for 'Welcome back to your company name'.")
    login_note = models.CharField("Sign-in note", max_length=300, blank=True, help_text="Small print under the sign-in form, such as 'Forgot your password? Call the office at 555-0100.'")
    app_name = models.CharField("App name on phones", max_length=30, blank=True, help_text="The name under the icon when someone adds this to their phone's home screen. Leave empty to use the company name. Keep it short.")
    card_fees_in_margin = models.BooleanField("Count credit card fees in job costs", default=False, help_text="Only matters for jobs where you uploaded the QuickBooks Detail report. Customers pay a surcharge that covers the fee, but the surcharge is not part of the contract total, so counting the fee makes card-paid jobs look about 3% less profitable than they are. Leave this off to keep card fees out of job margin.")
    card_fee_pct = models.DecimalField("Card fee percent", max_digits=4, decimal_places=2, default=0, validators=[MinValueValidator(0), MaxValueValidator(10)], help_text="Added on top when a customer pays an invoice by card over the phone (Record a payment > Card). It is kept on the payment, not the invoice, so invoice totals and job margin do not change. 0 means no fee. Check the rules for card surcharges where you work before turning this on.")
    auto_crew_match = models.BooleanField("Show new visits under a crew automatically", default=True, help_text="When you add a visit and name two or more people who are all in one crew, show the visit under that crew. If you named the whole crew, the names are replaced by the crew; if only some of them, the names stay. Only new visits are touched, never ones you edit. Schedule -> Match visits to crews does the same for visits that already exist.")
    next_job_number = models.PositiveBigIntegerField(null=True, blank=True, editable=False)   # set on Setup > Job numbers
    sub_po_terms = models.TextField("Subcontractor purchase order terms", blank=True, help_text="The contract terms printed after the job description on every subcontractor purchase order. Paste your standard agreement here.")
    next_po_number = models.PositiveBigIntegerField(null=True, blank=True, editable=False)    # set on Setup > Job numbers (purchase orders)
    ledger_start = models.DateField(null=True, blank=True, editable=False, help_text="Activity dated on or after this posts to the ledger automatically. Set when the ledger is switched on (core/ledger.py).")
    books_locked_through = models.DateField(null=True, blank=True, editable=False, help_text="Accounting entries dated on or before this day cannot be added, changed or voided. Set on Setup > Accounting setup (core/books.py).")
    updated_at = models.DateTimeField(auto_now=True)

    FILE_FIELDS = ("icon", "icon_dark", "logo", "logo_dark", "favicon", "login_image")

    class Meta:
        verbose_name = "branding"
        verbose_name_plural = "branding"

    def __str__(self):
        return self.company_name

    def clean(self):
        super().clean()
        try:
            bad = [n for _, n, _, _ in string.Formatter().parse(self.reminder_message or "") if n is not None and n not in REMINDER_FIELDS]
            string.Formatter().vformat(self.reminder_message or "", (), {k: "x" for k in REMINDER_FIELDS})
        except (ValueError, IndexError, KeyError):
            raise ValidationError({"reminder_message": "The reminder text has a stray { or } in it. Use only {first_name}, {company}, {kind}, {day}, {time} and {address}."})
        if bad:
            raise ValidationError({"reminder_message": "Unknown placeholder {" + bad[0] + "}. Use only {first_name}, {company}, {kind}, {day}, {time} and {address}."})
        if self.review_url and not self.review_url.lower().startswith("https://"):
            raise ValidationError({"review_url": "The review link must start with https://"})
        if self.review_message.strip():
            try:
                names = [n for _, n, _, _ in string.Formatter().parse(self.review_message) if n is not None]
            except ValueError:
                raise ValidationError({"review_message": "The review text has a stray { or } in it. Use only {first_name}, {company} and {link}."})
            unknown = [n for n in names if n not in REVIEW_FIELDS]
            if unknown:
                raise ValidationError({"review_message": "Unknown placeholder {" + unknown[0] + "}. Use only {first_name}, {company} and {link}."})
            if "link" not in names:
                raise ValidationError({"review_message": "Put {link} in the text so the customer can reach the review page."})

    def save(self, *args, **kwargs):
        self.pk = 1                                   # one company, one row
        self.primary_color = (self.primary_color or branding.STOCK_COLOR).lower()
        old = type(self).objects.filter(pk=1).first()
        super().save(*args, **kwargs)
        if old:                                       # don't leave replaced or cleared files behind
            for name in self.FILE_FIELDS:
                before, after = getattr(old, name), getattr(self, name)
                if before and before.name != (after.name if after else ""):
                    before.storage.delete(before.name)


# --------------------------------------------------------------------------
# One-time import from Housecall Pro (see core/hcp_import.py)
# --------------------------------------------------------------------------
class HcpImport(Timestamped):
    """One upload of Housecall Pro exports: the plan is kept only until it is imported or thrown away."""

    class Status(models.TextChoices):
        PREVIEW = "preview", "Ready to review"
        RUNNING = "running", "Importing"
        DONE = "done", "Finished"
        FAILED = "failed", "Stopped"
        DISCARDED = "discarded", "Thrown away"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREVIEW)
    payload = models.JSONField(default=dict, blank=True, help_text="The cleaned-up customers and jobs. Emptied when the import finishes.")
    summary = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    total_steps = models.PositiveIntegerField(default=0)
    done_steps = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=300, blank=True)
    heartbeat = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Housecall Pro import {self.created_at:%b %d} ({self.get_status_display()})"


class HcpFileImport(Timestamped):
    """One run of copying Housecall Pro job attachments onto Topside jobs (core/hcp_files.py). It can be stopped and continued."""

    class Status(models.TextChoices):
        PREVIEW = "preview", "Ready"
        RUNNING = "running", "Running"
        STOPPED = "stopped", "Stopped"
        FAILED = "failed", "Stopped by a problem"
        DONE = "done", "Finished"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREVIEW)
    years = models.PositiveSmallIntegerField(default=2, help_text="Finished jobs from this many years back are included (open jobs always are).")
    dry_run = models.BooleanField(default=False, help_text="Only count the files; save nothing.")
    max_jobs = models.PositiveIntegerField(default=0, help_text="0 = all. Otherwise the run ends after this many jobs that have files (a trial batch).")
    videos = models.BooleanField(default=False, help_text="Also copy video clips (or, in a count-only run, add up how many there are and how big). Off: videos are skipped and counted.")
    max_video_mb = models.PositiveIntegerField(default=100, help_text="The biggest single video that is copied, in MB. A bigger one is skipped and counted.")
    job_ids = models.JSONField(default=list, blank=True)
    total_jobs = models.PositiveIntegerField(default=0)
    done_jobs = models.PositiveIntegerField(default=0)
    done_pages = models.PositiveIntegerField(default=0, help_text="Pages of Housecall Pro's job list read so far (a run continues from here).")
    total_pages = models.PositiveIntegerField(default=0)
    result = models.JSONField(default=dict, blank=True)
    message = models.CharField(max_length=300, blank=True)
    heartbeat = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Housecall Pro files {self.created_at:%b %d} ({self.get_status_display()})"


class LoginFlag(models.Model):
    """Per-login settings kept off the user table. For now: the login must pick a new password at its next visit."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="login_flag")
    must_change_password = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user} ({'must change password' if self.must_change_password else 'ok'})"


class FailedSignIn(models.Model):
    """One wrong-password attempt. Five in 15 minutes for the same username locks that username for 15 minutes (core/lockout.py)."""
    username = models.CharField(max_length=150, db_index=True)
    ip = models.CharField(max_length=45, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-at"]
        verbose_name = "failed sign-in"

    def __str__(self):
        return f"{self.username} at {self.at:%Y-%m-%d %H:%M}"


class TwoStep(models.Model):
    """Optional second step at sign-in: a 6-digit code from an authenticator app (core/two_step.py). Off until the person confirms a code."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="two_step")
    secret = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    last_step = models.BigIntegerField(default=0, help_text="Newest 30-second step already used, so a code works only once.")
    recovery = models.TextField(blank=True, help_text="Hashes of the unused one-time recovery codes, one per line.")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} ({'on' if self.enabled else 'not finished'})"


class ChangeLog(models.Model):
    """Who changed what and when, for the records money and prices hang on (core/changelog.py). Written automatically; never edited."""
    class Action(models.TextChoices):
        CREATED = "created", "Added"
        CHANGED = "changed", "Changed"
        DELETED = "deleted", "Deleted"

    at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    who = models.CharField(max_length=150, help_text="The login's name when it happened (or 'Customer (online link)').")
    action = models.CharField(max_length=10, choices=Action.choices)
    model = models.CharField(max_length=30, db_index=True)
    label = models.CharField(max_length=40)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    object_repr = models.CharField(max_length=200)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="change_log")
    changes = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-at", "-id"]
        verbose_name = "activity"
        verbose_name_plural = "activity"
        indexes = [models.Index(fields=["model", "object_id"])]

    def __str__(self):
        return f"{self.who} {self.get_action_display().lower()} {self.label} {self.object_repr}"


# --------------------------------------------------------------------------
# Waiting on something (r168): why a job is paused, and for how long
# --------------------------------------------------------------------------
class JobHold(models.Model):
    """A job that cannot move until something outside the crew's hands happens. One is open at a time; closed ones stay as history."""

    class Reason(models.TextChoices):
        CUSTOMER = "customer", "Customer (decision, signature, deposit)"
        INSURANCE = "insurance", "Insurance (adjuster, approval, check)"
        PERMIT = "permit", "Permit or inspection"
        MATERIALS = "materials", "Materials"
        WEATHER = "weather", "Weather"
        SUB = "sub", "Subcontractor"
        PAYMENT = "payment", "Payment"
        OTHER = "other", "Something else"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="holds")
    reason = models.CharField(max_length=12, choices=Reason.choices, default=Reason.OTHER)
    note = models.CharField(max_length=300, blank=True, help_text="Who or what exactly, like \"Waiting on State Farm to send the check\".")
    expected_on = models.DateField(null=True, blank=True, help_text="When you expect it to clear. The job is flagged once this date passes.")
    started_at = models.DateTimeField(default=timezone.now)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cleared_at = models.DateTimeField(null=True, blank=True)
    cleared_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    follow_up_owner = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="hold_follow_ups",
                                         help_text="Who should check back on this, separate from the expected-clear date (the customer may have given none).")
    follow_up_on = models.DateField(null=True, blank=True, help_text="When that person should follow up.")
    follow_up_task = models.ForeignKey(Task, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return f"{self.job_id}: waiting on {self.get_reason_display()}"


# --------------------------------------------------------------------------
# Project timeline (r171): the phases of a larger job, drawn as a Gantt chart
# --------------------------------------------------------------------------
class PhaseTemplate(Timestamped):
    """A standard set of phases for a kind of job ("Commercial re-roof, TPO"). Starting a timeline from it copies it, so editing it later never changes jobs already started."""
    name = models.CharField(max_length=120, unique=True)
    job_type = models.CharField(max_length=12, choices=Job.JobType.choices, blank=True, help_text="Optional. Suggests this template first on that kind of job.")
    active = models.BooleanField(default=True, help_text="Untick to stop offering it without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class PhaseTemplateItem(models.Model):
    template = models.ForeignKey(PhaseTemplate, on_delete=models.CASCADE, related_name="items")
    name = models.CharField(max_length=120)
    days = models.PositiveSmallIntegerField(default=1, help_text="How many working days (Monday to Friday) it takes. A milestone ignores this.")
    lag_days = models.SmallIntegerField(default=0, help_text="Working days after the previous phase ends before this one starts. 0 = the next working day; -2 = overlaps the end of the previous phase.")
    milestone = models.BooleanField(default=False, help_text="A single date with no length, like \"Inspection passed\" (drawn as a diamond).")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.name


class JobPhase(Timestamped):
    """One bar on a job's timeline: planned dates, how far along it is, and when it really started and finished."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="phases")
    name = models.CharField(max_length=120)
    start_on = models.DateField(help_text="Planned first day.")
    end_on = models.DateField(help_text="Planned last day.")
    percent = models.PositiveSmallIntegerField(default=0, help_text="0 to 100. At 100 the phase is finished.")
    actual_start = models.DateField(null=True, blank=True, editable=False)
    actual_end = models.DateField(null=True, blank=True, editable=False)
    milestone = models.BooleanField(default=False)
    notes = models.CharField(max_length=300, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    from_item = models.ForeignKey(PhaseTemplateItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    # r172: a phase can start only after others finish (see core/phases.py), has a crew, and can be hidden from the customer's page.
    after = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="followers", help_text="Phases that must finish before this one starts.")
    crew = models.ManyToManyField("Employee", blank=True, related_name="phases")
    customer_visible = models.BooleanField(default=True, help_text="Show this phase on the customer's timeline link.")

    class Meta:
        ordering = ["sort_order", "start_on", "id"]

    def __str__(self):
        return f"{self.name} ({self.start_on:%b %d} to {self.end_on:%b %d})"

    def clean(self):
        if self.start_on and self.end_on and self.end_on < self.start_on:
            raise ValidationError({"end_on": "The last day cannot be before the first day."})
        if self.percent > 100:
            raise ValidationError({"percent": "Percent is 0 to 100."})


# --------------------------------------------------------------------------
# Change orders (r176): extra or changed work after the contract, approved by the customer
# --------------------------------------------------------------------------
class ChangeOrder(Timestamped):
    """Priced extra work on a job. Approving it raises the job's contract total, adds a line to the progress-billing schedule of values
    (when that is set up) and can push the schedule out. Rules live in core/change_orders.py."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Waiting for approval"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        VOID = "void", "Void"

    class How(models.TextChoices):
        ONLINE = "online", "Approved online by the customer"
        PAPER = "paper", "Signed paper copy"
        PHONE = "phone", "Approved by phone"
        EMAIL = "email", "Approved by email or text"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="change_orders")
    number = models.PositiveSmallIntegerField(default=1, editable=False)
    title = models.CharField(max_length=200)
    reason = models.TextField(blank=True, help_text="What changed and why. The customer reads this, so keep private notes out of it.")
    tax_rate = models.DecimalField(max_digits=5, decimal_places=4, default=0, help_text="0.0825 = 8.25%")
    days_added = models.PositiveSmallIntegerField("Working days added", default=0, help_text="How many working days this adds to the schedule.")
    phase = models.ForeignKey("JobPhase", null=True, blank=True, on_delete=models.SET_NULL, related_name="change_orders", help_text="The timeline phase that gets longer.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    share_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    decided_at = models.DateTimeField(null=True, blank=True, editable=False)
    decided_how = models.CharField(max_length=10, choices=How.choices, blank=True, editable=False)
    decided_name = models.CharField(max_length=120, blank=True, editable=False)
    decided_ip = models.GenericIPAddressField(null=True, blank=True, editable=False)
    decline_reason = models.CharField(max_length=500, blank=True, editable=False)
    approved_total_cents = models.BigIntegerField(null=True, blank=True, editable=False, help_text="The total the customer approved.")
    applied = models.BooleanField(default=False, editable=False, help_text="The contract total has been raised for this change order.")
    sov_line = models.OneToOneField("SovLine", null=True, blank=True, on_delete=models.SET_NULL, related_name="source_change_order", editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["job", "number"]
        constraints = [models.UniqueConstraint(fields=["job", "number"], name="uniq_change_order_number")]

    def __str__(self):
        return f"Change order {self.number}: {self.title}"

    @property
    def subtotal_cents(self):
        return sum(line.total_cents for line in self.lines.all())

    @property
    def tax_cents(self):
        return int((Decimal(self.subtotal_cents) * self.tax_rate).quantize(Decimal(1)))

    @property
    def total_cents(self):
        return self.subtotal_cents + self.tax_cents


class ChangeOrderLine(models.Model):
    change_order = models.ForeignKey(ChangeOrder, on_delete=models.CASCADE, related_name="lines")
    description = models.CharField(max_length=300)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_price_cents = cents()
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.description

    @property
    def total_cents(self):
        return int((self.quantity * self.unit_price_cents).quantize(Decimal(1)))


class CallSettings(models.Model):
    """How calling through Topside behaves (core/calls.py). One row. The Twilio keys are NOT here: they are set on the web host."""
    enabled = models.BooleanField("Let people call customers through Topside", default=False)
    notice = models.CharField("What the customer hears", max_length=300, default="This call may be recorded for quality and training.",
                              help_text="Played to the customer at the start of every call, in and out. Check the recording rules where you work first.")
    retention_months = models.PositiveSmallIntegerField("Keep recordings for (months, 0 = forever)", default=12)
    texting = models.BooleanField("Let people text customers and leads from Topside", default=False,
                                  help_text="Turns on the reply box on the Texts page. Texts that customers send to your Twilio number are always kept, whether this is on or not.")
    ai_assist = models.BooleanField("Writing helper for leads", default=False,
                                    help_text="Adds 'Summarize this lead' and 'Draft a reply' to a lead's page. A lead's history is sent to Claude (Anthropic), a separate "
                                               "service from the one that writes out dictation and calls. Drafts are never sent without a person.")
    ring_owner = models.BooleanField("Also ring the person who owns the lead", default=False,
                                     help_text="When someone Topside knows calls in, the phone of their assigned person (or the job's estimator) rings along with the company phone. Whoever answers first takes the call (r248).")
    transcribe = models.BooleanField("Write out what was said on each recorded call", default=False,
                                     help_text="After a call, the recording is sent to the speech-to-text service for a written transcript, then to Claude for a short summary. Off by default. They are kept only as long as the recording.")

    def __str__(self):
        return "Call settings"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class TextMessage(models.Model):
    """One text to or from a customer or lead through Topside (core/texting.py). Replies to the Twilio number arrive by webhook."""
    class Direction(models.TextChoices):
        IN = "in", "Received"
        OUT = "out", "Sent"

    direction = models.CharField(max_length=3, choices=Direction.choices)
    phone = models.CharField(max_length=20, db_index=True, help_text="The other person's number, like +15015550123.")
    body = models.TextField(blank=True)
    prospect = models.ForeignKey(Prospect, null=True, blank=True, on_delete=models.SET_NULL, related_name="texts")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="texts")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="texts")
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    sid = models.CharField(max_length=40, blank=True, db_index=True)
    status = models.CharField(max_length=10, default="received", help_text="received, sent, failed")
    error = models.CharField(max_length=200, blank=True)
    seen = models.BooleanField(default=True, help_text="Received texts start unread.")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_direction_display()} text {self.created_at:%b %d %H:%M}"


class CallRecord(models.Model):
    """One phone call placed or taken through Topside, with the recording kept at Twilio (core/calls.py)."""
    class Direction(models.TextChoices):
        OUT = "out", "Outbound"
        IN = "in", "Inbound"

    direction = models.CharField(max_length=3, choices=Direction.choices)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="calls")
    prospect = models.ForeignKey(Prospect, null=True, blank=True, on_delete=models.SET_NULL, related_name="calls")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="calls")
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="calls")
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    customer_number = models.CharField(max_length=20, blank=True)
    staff_number = models.CharField(max_length=20, blank=True)
    call_sid = models.CharField(max_length=40, blank=True, db_index=True)
    status = models.CharField(max_length=20, default="calling", help_text="calling, answered, no-answer, busy, failed, voicemail")
    answered = models.BooleanField(default=False)
    voicemail = models.BooleanField(default=False)
    duration_seconds = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    recording_sid = models.CharField(max_length=40, blank=True)
    recording_seconds = models.PositiveIntegerField(default=0)
    recording_deleted_at = models.DateTimeField(null=True, blank=True)
    logged = models.BooleanField(default=False, editable=False, help_text="The call has been written to the job or prospect.")
    transcript = models.TextField(blank=True, help_text="What was said, written out from the recording (r243). Deleted with the recording.")
    call_summary = models.TextField(blank=True, help_text="A few sentences on what the call was about (r243). Deleted with the recording.")
    transcript_status = models.CharField(max_length=10, blank=True, help_text="'' not yet, done, failed, short (too little to write out)")
    transcript_tries = models.PositiveSmallIntegerField(default=0)
    transcript_error = models.CharField(max_length=200, blank=True)
    transcribed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return f"{self.get_direction_display()} call {self.started_at:%b %d %H:%M}"

    @property
    def has_recording(self):
        return bool(self.recording_sid) and not self.recording_deleted_at


class CallListen(models.Model):
    """Who played which recording, and when. Never edited."""
    call = models.ForeignKey(CallRecord, on_delete=models.CASCADE, related_name="listens")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    listened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-listened_at"]


class LeadSequence(models.Model):
    """The automatic emails to new leads (core/lead_sequence.py). One row. Off until someone turns it on; only prospects who arrive after that day are emailed."""
    enabled = models.BooleanField("Email new leads automatically", default=False)
    enabled_on = models.DateField(null=True, blank=True, editable=False, help_text="The day it was turned on. Prospects who arrived before it are left alone.")

    def __str__(self):
        return "New lead emails"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class LeadSequenceStep(models.Model):
    sequence = models.ForeignKey(LeadSequence, on_delete=models.CASCADE, related_name="steps")
    days_after = models.PositiveSmallIntegerField(help_text="Days after the person came in. 0 = at the next hourly run.")
    kind = models.CharField(max_length=5, default="email", choices=[("email", "Email"), ("text", "Text message"), ("call", "Reminder to call")],
                            help_text="email and text go to the lead; call puts them in today's call queue and tells the team (r245).")
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(help_text="You can use {first_name}, {company} and {phone}.")

    class Meta:
        ordering = ["days_after", "id"]

    def __str__(self):
        return f"Day {self.days_after}: {self.subject}"


class Workflow(Timestamped):
    """One "when this happens, do that" rule (core/workflows.py). Checked every hour. A rule only reacts to things that happen after it was switched on,
    and acts at most once per lead, job, estimate or invoice."""
    TRIGGERS = [
        ("lead_new", "A new lead arrives"),
        ("lead_quiet", "A lead has gone quiet for some days"),
        ("lead_reply", "A lead texts or emails back"),
        ("estimate_waiting", "An estimate has had no answer for some days"),
        ("invoice_overdue", "An invoice is past due by some days"),
        ("job_stage", "A job moves into a stage"),
        ("job_done", "A job was finished some days ago"),
        ("estimate_draft", "An estimate has sat in draft for some days"),
        ("estimate_accepted", "An estimate was accepted"),
    ]
    ACTIONS = [
        ("task", "Add a task"),
        ("notify", "Tell someone by text and email"),
        ("text", "Text the customer or lead"),
        ("email", "Email the lead a saved email"),
        ("follow_up", "Put the lead in the call queue"),
        ("assign", "Assign the lead to someone"),
        ("review", "Ask the customer for a review"),
        ("deposit", "Send the customer the deposit invoice link"),
    ]
    name = models.CharField(max_length=120)
    enabled = models.BooleanField(default=False)
    enabled_on = models.DateTimeField(null=True, blank=True, editable=False, help_text="When it was last switched on. It only reacts to things that happen after this.")
    trigger = models.CharField(max_length=20, choices=TRIGGERS)
    days = models.PositiveSmallIntegerField(default=7, help_text="Quiet / waiting / overdue for this many days (where the trigger asks for it).")
    stage = models.ForeignKey(StageDefinition, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="For 'a job moves into a stage'.")
    only_source = models.CharField(max_length=100, blank=True, help_text="Leads only: only leads whose source contains this word (blank = all).")
    action = models.CharField(max_length=10, choices=ACTIONS)
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="Who the task, notice or assignment goes to. Blank = the person already assigned (the lead's owner or the job's estimator).")
    text = models.TextField(blank=True, help_text="The task title, the notice, or the text message. You can use {first_name}, {name}, {company}, {phone} and {job}.")
    snippet = models.ForeignKey("Snippet", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="For 'email the lead': which saved email.")
    follow_in_days = models.PositiveSmallIntegerField(default=0, help_text="For the call queue: in how many days (0 = today).")
    deposit_percent = models.PositiveSmallIntegerField(default=50, help_text="For the deposit link: what share of the contract to ask for when the job has no deposit invoice yet.")

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class WorkflowRun(models.Model):
    """What a rule did to one lead, job, estimate or invoice. Its existence is what stops the rule acting on the same thing twice."""
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="runs")
    key = models.CharField(max_length=40)
    who = models.CharField(max_length=200, blank=True)
    result = models.CharField(max_length=8, default="done", help_text="done, skipped or failed")
    detail = models.CharField(max_length=300, blank=True)
    ran_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-ran_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["workflow", "key"], name="workflow_once_per_key")]


class MarketingSettings(models.Model):
    """How our posts should sound. One row (Marketing > Settings)."""
    voice = models.TextField("Our voice", blank=True, help_text="How we talk, in a few lines. Example: friendly, plain, proud of the crew, never pushy. Used when Topside suggests captions.")
    area = models.CharField("Area we serve", max_length=200, blank=True, help_text="Example: Central Arkansas. Added to captions.")
    hashtags = models.CharField(max_length=300, blank=True, help_text="Example: #roofing #arkansas #piroofing")
    call_to_action = models.CharField("Closing line", max_length=200, blank=True, help_text="Example: Free inspections. Call (501) 555-0100.")
    logo_on = models.BooleanField("Put our logo on pictures", default=True)
    post_hour = models.PositiveSmallIntegerField("Usual posting hour", default=11, help_text="0 to 23. Scheduled posts go out within the hour after this time. Used by Schedule for the next open day.")
    weekdays_only = models.BooleanField("Weekdays only", default=True, help_text="Skip Saturday and Sunday when picking the next open day.")

    class Meta:
        verbose_name = "marketing settings"
        verbose_name_plural = "marketing settings"

    @classmethod
    def current(cls):
        return cls.objects.first() or cls.objects.create()


class FacebookConnection(models.Model):
    """The one connected Facebook Page (core/facebook.py). The Page token is stored encrypted and never shown anywhere."""
    class Status(models.TextChoices):
        CONNECTED = "connected", "Connected"
        RECONNECT = "reconnect", "Needs to be reconnected"
        DISCONNECTED = "disconnected", "Not connected"

    page_id = models.CharField(max_length=40, blank=True)
    page_name = models.CharField(max_length=200, blank=True)
    page_token = models.TextField(blank=True, editable=False, help_text="Encrypted")
    instagram_id = models.CharField(max_length=40, blank=True, editable=False)
    instagram_name = models.CharField(max_length=100, blank=True, editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DISCONNECTED)
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    connected_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=300, blank=True, editable=False)

    class Meta:
        verbose_name = "Facebook connection"

    @classmethod
    def current(cls):
        return cls.objects.first() or cls.objects.create()


class MarketingPost(Timestamped):
    """A post built from a job's photos: pictures, captions, and an approval before anyone uses it (core/marketing.py)."""
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        WAITING = "waiting", "Waiting for approval"
        APPROVED = "approved", "Approved"
        CHANGES = "changes", "Needs changes"

    class Layout(models.TextChoices):
        SINGLE = "single", "One picture"
        BEFORE_AFTER = "before_after", "Before and after"
        GRID = "grid", "Up to four pictures"

    class Shape(models.TextChoices):
        SQUARE = "square", "Square (Facebook, Instagram)"
        PORTRAIT = "portrait", "Tall (Instagram)"
        WIDE = "wide", "Wide (Facebook link, Google)"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="marketing_posts")
    title = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    layout = models.CharField(max_length=14, choices=Layout.choices, default=Layout.BEFORE_AFTER)
    shape = models.CharField(max_length=10, choices=Shape.choices, default=Shape.SQUARE)
    photo_ids = models.CharField(max_length=100, blank=True, help_text="JobFile ids in the order shown, comma separated.")
    blurs = models.TextField(blank=True, help_text="JSON: {photo id: [x, y, width, height]} in percent. These spots are blurred.")
    logo = models.BooleanField(default=True)
    caption_facebook = models.TextField(blank=True)
    caption_instagram = models.TextField(blank=True)
    caption_google = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    submitted_at = models.DateTimeField(null=True, blank=True, editable=False)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    reviewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    review_note = models.CharField(max_length=300, blank=True)
    on_website = models.BooleanField("Show on our website", default=False)
    web_token = models.CharField(max_length=32, unique=True, null=True, blank=True, editable=False)
    web_title = models.CharField(max_length=120, blank=True)
    web_text = models.TextField(blank=True)
    facebook_post_id = models.CharField(max_length=60, blank=True, editable=False)
    facebook_posted_at = models.DateTimeField(null=True, blank=True, editable=False)
    facebook_error = models.CharField(max_length=300, blank=True, editable=False)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    scheduled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    schedule_networks = models.CharField(max_length=40, default="facebook", blank=True, editable=False)
    instagram_post_id = models.CharField(max_length=60, blank=True, editable=False)
    instagram_posted_at = models.DateTimeField(null=True, blank=True, editable=False)
    instagram_error = models.CharField(max_length=300, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("approve_marketingpost", "Can approve marketing posts")]

    def __str__(self):
        return self.title or f"Post for {self.job}"


class SequenceSend(models.Model):
    """One automatic email that went to a prospect. Never edited; its existence is what stops the same step being sent twice."""
    prospect = models.ForeignKey(Prospect, on_delete=models.CASCADE, related_name="sequence_sends")
    step = models.ForeignKey(LeadSequenceStep, null=True, on_delete=models.SET_NULL, related_name="sends")
    step_number = models.PositiveSmallIntegerField(default=1)
    kind = models.CharField(max_length=5, default="email")
    result = models.CharField(max_length=7, default="sent", help_text="sent, or skipped (the step could not apply to this person, so the next one carries on)")
    sent_to = models.CharField(max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-sent_at", "-id"]


class RoofPlan(Timestamped):
    """A picture of a roof (or one building's roof) that pins are dropped on: a measurement diagram, drone photo, sketch (core/roof_pins.py)."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="roof_plans")
    building = models.ForeignKey("Building", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    name = models.CharField(max_length=100, default="Roof")
    image = models.FileField(upload_to="roof_plans/%Y/%m/", blank=True)
    # A satellite plan keeps no picture, only the view (centre + zoom). Google's terms do not allow saving their imagery, so it is loaded live (core/roof_pins.py).
    source = models.CharField(max_length=10, default="upload")
    center_lat = models.FloatField(null=True, blank=True)
    center_lng = models.FloatField(null=True, blank=True)
    zoom = models.PositiveSmallIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.name} ({self.job_id})"


class RoofPin(Timestamped):
    """One spot on a roof plan: a leak, damage, a drain... with a note, a photo and where the phone said it was."""
    class Kind(models.TextChoices):
        LEAK = "leak", "Leak"
        DAMAGE = "damage", "Damage"
        FLASHING = "flashing", "Flashing"
        PENETRATION = "penetration", "Vent or penetration"
        DRAIN = "drain", "Drain or ponding water"
        EQUIPMENT = "equipment", "Rooftop equipment"
        SEAM = "seam", "Seam or membrane"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        FIXED = "fixed", "Fixed"

    plan = models.ForeignKey(RoofPlan, on_delete=models.CASCADE, related_name="pins")
    number = models.PositiveSmallIntegerField()
    x = models.FloatField(help_text="Across the picture, 0 (left) to 1 (right).")
    y = models.FloatField(help_text="Down the picture, 0 (top) to 1 (bottom).")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.LEAK)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.OPEN)
    latitude = models.FloatField(null=True, blank=True, editable=False)
    longitude = models.FloatField(null=True, blank=True, editable=False)
    accuracy_m = models.FloatField(null=True, blank=True, editable=False, help_text="How close the phone said its position was, in metres.")
    photo = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)
    fixed_at = models.DateTimeField(null=True, blank=True, editable=False)
    fixed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["number", "id"]
        constraints = [models.UniqueConstraint(fields=["plan", "number"], name="uniq_roof_pin_number")]

    def __str__(self):
        return f"Pin {self.number}: {self.get_kind_display()}"


class LeadAlertSettings(models.Model):
    """Who is told the moment a new web inquiry arrives, and nudged if nobody has called (core/lead_alerts.py). One row. Off until turned on."""
    enabled = models.BooleanField("Alert the team about new leads", default=False)
    enabled_on = models.DateTimeField(null=True, blank=True, editable=False, help_text="When it was turned on. Leads that arrived before then are never alerted.")
    by_text = models.BooleanField("Send a text", default=True)
    by_email = models.BooleanField("Send an email", default=True)
    nudge_minutes = models.PositiveSmallIntegerField("Nudge if nobody has called within (minutes, 0 = never)", default=30)
    watchers = models.ManyToManyField("Employee", blank=True, related_name="+", help_text="Hear about every new lead, and get the nudge, even when someone else is assigned.")
    route_enabled = models.BooleanField("Hand new web leads out in turn", default=False, help_text="Each new web inquiry is assigned to the next person in the list below, round and round (r246).")
    route_to = models.ManyToManyField("Employee", blank=True, related_name="+", help_text="Who takes turns getting new web leads.")
    last_routed = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    def __str__(self):
        return "New lead alerts"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class LeadLog(models.Model):
    """One logged call on a prospect (Log a call): who, what happened, when. Feeds the Rep activity report and the lead timeline. The notes line is still written too."""
    prospect = models.ForeignKey(Prospect, on_delete=models.CASCADE, related_name="logs")
    employee = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    who = models.CharField(max_length=150, blank=True)
    outcome = models.CharField(max_length=20)
    note = models.TextField(blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-at", "-id"]


class Snippet(models.Model):
    """A saved piece of text for talking to leads: a call script, a text to copy, or an email that can be sent from the lead's page (core/snippets.py)."""
    class Kind(models.TextChoices):
        SCRIPT = "script", "Call script"
        TEXT = "text", "Text message"
        EMAIL = "email", "Email"

    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.SCRIPT)
    subject = models.CharField(max_length=200, blank=True, help_text="Emails only.")
    body = models.TextField(help_text="You can use {first_name}, {name}, {address}, {company}, {phone} and {rep}.")
    active = models.BooleanField(default=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.name


class LeadEmail(models.Model):
    """An email a lead sent us, shown on their timeline (core/lead_inbox.py). Only mail from people on the Prospects list is kept."""
    prospect = models.ForeignKey(Prospect, on_delete=models.CASCADE, related_name="emails")
    from_addr = models.CharField(max_length=254)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField(blank=True)
    message_id = models.CharField(max_length=300, blank=True, db_index=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    seen = models.BooleanField(default=False)
    direction = models.CharField(max_length=3, default="in", help_text="in = the lead wrote to us; out = we wrote to the lead (from an estimator's own mailbox).")
    employee = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="Whose mailbox it came from.")
    to_addr = models.CharField(max_length=254, blank=True)

    class Meta:
        ordering = ["-received_at", "-id"]


class InboxStatus(models.Model):
    """When the mailbox was last read and how it went. One row."""
    checked_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    last_found = models.PositiveIntegerField(default=0)

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class MailboxLink(models.Model):
    """A Microsoft 365 mailbox Topside reads for lead emails (core/lead_inbox.py, graph_poll). Each estimator's own, plus optionally the company one."""
    employee = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.CASCADE, related_name="mailbox_links", help_text="Empty for the company mailbox.")
    address = models.EmailField()
    enabled = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    last_found = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.address

class OnCallWeek(Timestamped):
    """Who is on call for after-hours emergencies, Monday through Sunday (core/oncall.py). Usually one estimator and two service techs."""
    week_start = models.DateField(unique=True, help_text="The Monday the week starts.")
    estimator = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    techs = models.ManyToManyField(Employee, blank=True, related_name="+")
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["week_start"]

    def __str__(self):
        return f"On call, week of {self.week_start:%b} {self.week_start.day}"

class AfterHoursSettings(models.Model):
    """After-hours alerts to whoever is on call (core/after_hours.py). One row. Off until an owner turns it on."""
    enabled = models.BooleanField("Alert the on-call person after hours", default=False)
    day_start_hour = models.PositiveSmallIntegerField("Work day starts (hour, 24h)", default=7)
    day_end_hour = models.PositiveSmallIntegerField("Work day ends (hour, 24h)", default=18)
    weekends_count = models.BooleanField("Saturday and Sunday count as after hours", default=True)
    on_web = models.BooleanField("New web requests", default=True)
    on_leak = models.BooleanField("Web requests that say the roof is leaking now", default=True)
    on_voicemail = models.BooleanField("Voicemails", default=True)
    on_text = models.BooleanField("Texts from customers and leads", default=True)
    by_text = models.BooleanField("Send a text", default=True)
    by_email = models.BooleanField("Send an email", default=True)
    nudge_minutes = models.PositiveSmallIntegerField("Nudge if nobody has answered within (minutes, 0 = never)", default=30)
    nudge_owner = models.BooleanField("The nudge also goes to the owner", default=True)

    class Meta:
        verbose_name_plural = "after-hours settings"

    def __str__(self):
        return "After-hours alerts"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class AfterHoursAlert(models.Model):
    """One after-hours alert that was (or tried to be) sent to the on-call people."""
    kind = models.CharField(max_length=10, help_text="web, leak, voicemail or text")
    summary = models.CharField(max_length=300)
    prospect = models.ForeignKey(Prospect, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    phone = models.CharField(max_length=20, blank=True, db_index=True)
    sent_to = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    alerted_at = models.DateTimeField(null=True, blank=True)
    nudged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class ReportEmail(Timestamped):
    """A report that is emailed on a schedule to chosen people (core/report_mail.py). Nobody receives a report their own account could not open."""
    KINDS = [("executive", "Weekly executive summary (the week at a glance)"), ("sales", "Sales report (leads, estimates, jobs sold, by estimator)"), ("margin", "Quoted vs actual margin"), ("saved", "A saved Report builder report")]
    FREQUENCIES = [("daily", "Every day"), ("weekly", "Every week"), ("monthly", "Every month")]
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=KINDS)
    saved_report = models.ForeignKey(SavedReport, null=True, blank=True, on_delete=models.CASCADE, related_name="emails")
    period = models.CharField(max_length=10, default="ytd", help_text="For the margin report: which jobs.")
    frequency = models.CharField(max_length=10, choices=FREQUENCIES, default="weekly")
    weekday = models.PositiveSmallIntegerField(default=0, help_text="For weekly: 0 = Monday ... 6 = Sunday.")
    month_day = models.PositiveSmallIntegerField(default=1, help_text="For monthly: day of the month, 1 to 28.")
    send_hour = models.PositiveSmallIntegerField(default=7, help_text="Goes out in the first hourly check at or after this hour (0 to 23).")
    recipients = models.ManyToManyField(Employee, blank=True, related_name="+")
    enabled = models.BooleanField(default=False)
    last_sent_on = models.DateField(null=True, blank=True, editable=False)
    last_result = models.CharField(max_length=300, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name

class JobKit(Timestamped):
    """A bundle for a kind of job ("Standard re-roof", "PMP visit"): checklists, tasks, a project timeline and a material list, applied to a job in one click
    (core/jobkit.py). Each part is a template that already exists; the kit only picks which ones go together. Applying copies them, so editing a template
    later never changes a job that already has it."""
    name = models.CharField(max_length=120, unique=True)
    job_type = models.CharField(max_length=12, choices=Job.JobType.choices, blank=True, help_text="Optional. Jobs of this type see this kit first in the list.")
    checklists = models.ManyToManyField(ChecklistTemplate, blank=True, related_name="+", help_text="Checklists to add to the job.")
    task_templates = models.ManyToManyField(TaskTemplate, blank=True, related_name="+", help_text="Tasks to add to the job (due dates count from the day the kit is applied).")
    phase_template = models.ForeignKey(PhaseTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="The project timeline, laid out from the start day you pick.")
    material_template = models.ForeignKey(MaterialTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="The starting material list.")
    notes = models.CharField(max_length=300, blank=True, help_text="Shown with the kit when someone picks it, like \"Use for single-visit re-roofs\".")
    active = models.BooleanField(default=True, help_text="Untick to stop offering it without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class JobKitUse(models.Model):
    """A kit applied to a job: what it added and who did it (so the same kit is not added twice by accident)."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="kit_uses")
    kit = models.ForeignKey(JobKit, null=True, blank=True, on_delete=models.SET_NULL, related_name="uses")
    name = models.CharField(max_length=120)
    summary = models.TextField(blank=True)
    applied_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    applied_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-applied_at", "-id"]


class DailyReport(Timestamped):
    """What got done on a job today, for the customer's portal (r268): a short note and the photos picked for it. Only published reports are shown to the customer."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="daily_reports")
    day = models.DateField()
    visit = models.ForeignKey("ScheduleEntry", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    summary = models.TextField(blank=True)
    photos = models.ManyToManyField("JobFile", blank=True, related_name="+")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    published_at = models.DateTimeField(null=True, blank=True, help_text="Empty means a draft the customer cannot see.")
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-day", "-id"]
        constraints = [models.UniqueConstraint(fields=["job", "day"], name="one_daily_report_per_day")]

    def __str__(self):
        return f"{self.job_id} {self.day}"


class IntakeQuestion(Timestamped):
    """A question on the public Request an estimate page (Setup > Intake questions, r270). Answers are copied onto the prospect, so changing or removing a question never changes what people already answered."""
    class Kind(models.TextChoices):
        TEXT = "text", "Short answer"
        LONG = "long", "Long answer"
        YESNO = "yesno", "Yes or no"
        CHOICE = "choice", "Pick one"

    label = models.CharField(max_length=200, help_text="What the customer sees, like \"Is the roof leaking right now?\"")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.TEXT)
    choices = models.TextField(blank=True, help_text="For \"Pick one\": one choice per line.")
    help_text = models.CharField(max_length=200, blank=True, help_text="Small print under the question (optional).")
    required = models.BooleanField(default=False)
    active = models.BooleanField(default=True, help_text="Untick to stop asking it without deleting it.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.label

    def choice_list(self):
        return [c.strip() for c in self.choices.splitlines() if c.strip()]


class IntakeAnswer(models.Model):
    prospect = models.ForeignKey(Prospect, on_delete=models.CASCADE, related_name="intake_answers")
    label = models.CharField(max_length=200)
    answer = models.TextField()
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "sort_order", "id"]


class ProspectPhoto(models.Model):
    """A picture a possible customer sent with the request form."""
    prospect = models.ForeignKey(Prospect, on_delete=models.CASCADE, related_name="photos")
    file = models.FileField(upload_to="intake/%Y/%m/")
    thumb = models.FileField(upload_to="intake/thumbs/%Y/%m/", blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    copied_to = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False,
                                  help_text="The job file this picture was copied to when the customer's job was made (core/intake_carry.py).")

    class Meta:
        ordering = ["created_at", "id"]


DEFAULT_STORM_TEXT = ("Hi {first}, it's {company}. Storms came through your area on {date}. If you'd like a free roof check, just reply YES "
                      "and we'll reach out. Reply STOP to opt out.")


class StormSettings(models.Model):
    """Storm texts to past customers who agreed to texts (core/storms.py). One row. Off until an owner switches it on."""
    enabled = models.BooleanField("Watch for storms", default=False, help_text="Checks the National Weather Service every hour for warnings in your state. Nothing is ever texted without a person approving a batch.")
    state = models.CharField("State to watch", max_length=2, default="AR", help_text="Two-letter state, like AR.")
    min_hail_in = models.DecimalField("Hail at least (inches)", max_digits=3, decimal_places=2, default=1, help_text="Severe thunderstorm warnings that mention hail this big or bigger. 1.00 is about a quarter.")
    min_wind_mph = models.PositiveSmallIntegerField("Wind at least (mph)", default=60, help_text="Or wind gusts this strong or stronger.")
    include_tornado = models.BooleanField("Include tornado warnings", default=True)
    batch_cap = models.PositiveSmallIntegerField("Most people in one batch", default=500, help_text="A batch is never larger than this.")
    send_from_hour = models.PositiveSmallIntegerField("Send texts from (hour, 24h)", default=9)
    send_to_hour = models.PositiveSmallIntegerField("Stop sending at (hour, 24h)", default=19)
    repeat_days = models.PositiveSmallIntegerField("Skip anyone storm-texted in the last (days)", default=30)
    message = models.TextField("Message", default=DEFAULT_STORM_TEXT, help_text="Placeholders: {first} {company} {date}. 'Reply STOP' is added if you leave it out.")
    last_checked_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        verbose_name_plural = "storm settings"

    @classmethod
    def current(cls):
        return cls.objects.order_by("id").first() or cls.objects.create()


class StormEvent(models.Model):
    """One qualifying National Weather Service warning. Ready to text about once it has expired (the storm has passed)."""
    nws_id = models.CharField(max_length=200, unique=True)
    event = models.CharField(max_length=80)
    headline = models.CharField(max_length=300, blank=True)
    area = models.CharField(max_length=300, blank=True)
    hail_in = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    wind_mph = models.PositiveSmallIntegerField(null=True, blank=True)
    onset = models.DateTimeField(null=True, blank=True)
    expires = models.DateTimeField()
    geometry = models.TextField(blank=True, help_text="The warned area as GeoJSON. Blank when the weather service sent no map shape.")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-expires", "-id"]

    def __str__(self):
        return f"{self.event} {self.expires:%b %d %H:%M}"


class StormBatch(models.Model):
    """A reviewed group of people to storm-text. Frozen when made; a person approves it before anything is sent."""
    class Status(models.TextChoices):
        DRAFT = "draft", "Waiting for approval"
        APPROVED = "approved", "Approved, sending"
        DONE = "done", "Finished"
        CANCELLED = "cancelled", "Cancelled"

    events = models.ManyToManyField(StormEvent, related_name="batches")
    message = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    over_cap = models.PositiveIntegerField(default=0, help_text="People who qualified but did not fit under the batch limit.")
    skipped = models.TextField(blank=True, help_text="Why others in the area were left out, as JSON.")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


class StormRecipient(models.Model):
    batch = models.ForeignKey(StormBatch, on_delete=models.CASCADE, related_name="recipients")
    contact = models.ForeignKey(Contact, null=True, on_delete=models.SET_NULL, related_name="+")
    phone = models.CharField(max_length=20, db_index=True)
    status = models.CharField(max_length=8, default="pending", help_text="pending, sent, failed, skipped")
    reason = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)
    text = models.ForeignKey("TextMessage", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["id"]


class SignedPaper(Timestamped):
    """A document a customer signed online (r271): what they saw (kept as text), who signed, when and from where, and the signed PDF filed on the job.
    The hash is a fingerprint of the document text, so it is clear later exactly which wording was signed."""
    class Kind(models.TextChoices):
        ESTIMATE = "estimate", "Estimate"
        CHANGE_ORDER = "change_order", "Change order"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="signed_papers")
    kind = models.CharField(max_length=14, choices=Kind.choices)
    estimate = models.ForeignKey("Estimate", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    change_order = models.ForeignKey("ChangeOrder", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    title = models.CharField(max_length=200)
    doc_text = models.TextField(help_text="The wording and prices exactly as the customer saw them.")
    doc_hash = models.CharField(max_length=64)
    consent_text = models.CharField(max_length=300, blank=True)
    pdf = models.ForeignKey("JobFile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    emailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class PaperSignature(models.Model):
    paper = models.ForeignKey(SignedPaper, on_delete=models.CASCADE, related_name="signatures")
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=12, default="customer")        # customer or cosigner
    image = models.FileField(upload_to="signatures/%Y/%m/")
    signed_at = models.DateTimeField(default=timezone.now)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["id"]


class PageUse(models.Model):
    """How many times each page was opened, per person per day (core/usage.py). Only the page's name and a count are kept: no page contents,
    no form data, no addresses of people you looked up."""
    day = models.DateField(db_index=True)
    page = models.CharField(max_length=120, help_text="The page's internal name, like pipeline_board.")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    views = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("day", "page", "user")]
        ordering = ["-day", "page"]

    def __str__(self):
        return f"{self.day} {self.page} x{self.views}"
