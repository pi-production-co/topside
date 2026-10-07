from django.contrib import admin
from django.utils import timezone
from django.utils.html import format_html

from . import models as m


def dollars(c):
    return f"${(c or 0) / 100:,.2f}"


# --------------------------------------------------------------------------
# Inlines
# --------------------------------------------------------------------------
class StageHistoryInline(admin.TabularInline):
    model = m.JobStageHistory
    extra = 0
    can_delete = False
    readonly_fields = ("from_stage", "to_stage", "changed_by", "changed_at")

    def has_add_permission(self, request, obj=None):
        return False


class ScheduleEntryInline(admin.TabularInline):
    model = m.ScheduleEntry
    extra = 0
    fields = ("kind", "starts_at", "ends_at", "assigned_crew", "assigned_subcontractor", "status")
    fk_name = "job"


class SubWorkOrderInline(admin.TabularInline):
    model = m.SubWorkOrder
    extra = 0


class NoteInline(admin.TabularInline):
    model = m.Note
    extra = 0


class InsuranceClaimInline(admin.StackedInline):
    model = m.InsuranceClaim
    extra = 0
    max_num = 1


class EstimateLineInline(admin.TabularInline):
    model = m.EstimateLine
    extra = 0


class InvoiceLineInline(admin.TabularInline):
    model = m.InvoiceLine
    extra = 0


class PaymentInline(admin.TabularInline):
    model = m.Payment
    extra = 0


class MaterialOrderLineInline(admin.TabularInline):
    model = m.MaterialOrderLine
    extra = 0


class RoofSectionInline(admin.TabularInline):
    model = m.RoofSection
    extra = 0


class ClaimAmountInline(admin.TabularInline):
    model = m.ClaimAmount
    extra = 0


class SubPaymentInline(admin.TabularInline):
    model = m.SubPayment
    extra = 0


class PayRateInline(admin.TabularInline):
    model = m.EmployeePayRate
    extra = 0


class PropertyInline(admin.TabularInline):
    model = m.Property
    extra = 0


# --------------------------------------------------------------------------
# Main admins
# --------------------------------------------------------------------------
@admin.register(m.Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("job_number", "site", "job_type", "stage", "sales_rep", "contract_total", "sold_at")
    list_filter = ("job_type", "stage", "sales_rep")
    search_fields = ("job_number", "site__address", "primary_contact__name", "hcp_id")
    autocomplete_fields = ("site", "primary_contact")
    readonly_fields = ("job_number", "cost_summary_display")
    inlines = [
        InsuranceClaimInline,
        ScheduleEntryInline,
        SubWorkOrderInline,
        NoteInline,
        StageHistoryInline,
    ]

    @admin.display(description="Contract")
    def contract_total(self, obj):
        return dollars(obj.contract_total_cents)

    @admin.display(description="Job costing")
    def cost_summary_display(self, obj):
        if not obj.pk:
            return "Save the job first."
        s = obj.cost_summary()
        pct = f" ({s['margin_pct']}%)" if s["margin_pct"] is not None else ""
        warn = ""
        if s["unapproved_time_entries"]:
            warn = format_html("<br><em>{} time entries not yet approved</em>", s["unapproved_time_entries"])
        return format_html(
            "Contract: {}<br>Collected: {}<br>Materials: {}<br>In-house labor: {}<br>"
            "Sub labor: {}<br><strong>Total cost: {}</strong><br><strong>Margin: {}{}</strong>{}",
            dollars(s["contract_total_cents"]),
            dollars(s["collected_cents"]),
            dollars(s["materials_cents"]),
            dollars(s["in_house_labor_cents"]),
            dollars(s["sub_labor_cents"]),
            dollars(s["total_cost_cents"]),
            dollars(s["margin_cents"]),
            pct,
            warn,
        )

    def save_model(self, request, obj, form, change):
        old_stage = None
        if change and "stage" in form.changed_data:
            old_stage = m.Job.objects.get(pk=obj.pk).stage
        super().save_model(request, obj, form, change)
        if not change:
            m.JobStageHistory.objects.create(job=obj, to_stage=obj.stage, changed_by=request.user)
        elif old_stage is not None:
            m.JobStageHistory.objects.create(job=obj, from_stage=old_stage, to_stage=obj.stage, changed_by=request.user)


@admin.register(m.Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "email", "source")
    search_fields = ("name", "phone", "email", "hcp_id")
    inlines = [PropertyInline]


@admin.register(m.Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("address", "city", "contact")
    search_fields = ("address", "city", "contact__name")


@admin.register(m.Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("name", "role", "phone", "active")
    list_filter = ("role", "active")
    search_fields = ("name", "hcp_id")
    inlines = [PayRateInline]


@admin.register(m.Crew)
class CrewAdmin(admin.ModelAdmin):
    list_display = ("name", "lead", "active")
    filter_horizontal = ("members",)


@admin.register(m.Subcontractor)
class SubcontractorAdmin(admin.ModelAdmin):
    list_display = ("company", "trade", "rate", "w9_on_file", "coi_expires_on", "active")
    list_filter = ("w9_on_file", "active")

    @admin.display(description="Default $/sq")
    def rate(self, obj):
        return dollars(obj.default_rate_per_square_cents)


@admin.register(m.StageDefinition)
class StageDefinitionAdmin(admin.ModelAdmin):
    list_display = ("sort_order", "label", "key", "applies_to")
    list_display_links = ("label",)
    list_editable = ("sort_order",)


@admin.register(m.ScheduleEntry)
class ScheduleEntryAdmin(admin.ModelAdmin):
    list_display = ("starts_at", "ends_at", "kind", "job", "assigned_crew", "assigned_subcontractor", "status", "conflict_count")
    list_filter = ("kind", "status", "assigned_crew", "assigned_subcontractor")
    date_hierarchy = "starts_at"
    filter_horizontal = ("employees",)
    autocomplete_fields = ("job",)

    @admin.display(description="Conflicts")
    def conflict_count(self, obj):
        n = obj.conflicts().count()
        return format_html('<strong style="color:#b00">{} overlap</strong>', n) if n else ""


@admin.register(m.TimeEntry)
class TimeEntryAdmin(admin.ModelAdmin):
    list_display = ("employee", "job", "clock_in", "clock_out", "hours_display", "rate", "approved_at", "source")
    list_filter = ("source", "employee", ("approved_at", admin.EmptyFieldListFilter))
    date_hierarchy = "clock_in"
    autocomplete_fields = ("job",)
    actions = ["approve_selected"]

    @admin.display(description="Hours")
    def hours_display(self, obj):
        return f"{obj.hours:.2f}"

    @admin.display(description="Rate")
    def rate(self, obj):
        return dollars(obj.hourly_rate_cents)

    @admin.action(description="Approve selected time entries")
    def approve_selected(self, request, queryset):
        emp = getattr(request.user, "employee", None)
        n = queryset.filter(approved_at__isnull=True).update(approved_by=emp, approved_at=timezone.now())
        self.message_user(request, f"Approved {n} time entries.")


@admin.register(m.SubWorkOrder)
class SubWorkOrderAdmin(admin.ModelAdmin):
    list_display = ("job", "subcontractor", "scope", "agreed_squares", "final_squares", "status")
    list_filter = ("status", "subcontractor")
    inlines = [SubPaymentInline]


@admin.register(m.Estimate)
class EstimateAdmin(admin.ModelAdmin):
    list_display = ("job", "version", "tier", "status", "total")
    list_filter = ("status", "tier")
    autocomplete_fields = ("job",)
    inlines = [EstimateLineInline]

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents)


@admin.register(m.Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("job", "kind", "status", "due_date", "total", "balance")
    list_filter = ("kind", "status")
    autocomplete_fields = ("job",)
    inlines = [InvoiceLineInline, PaymentInline]

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents)

    @admin.display(description="Balance")
    def balance(self, obj):
        return dollars(obj.balance_cents)


@admin.register(m.MaterialOrder)
class MaterialOrderAdmin(admin.ModelAdmin):
    list_display = ("job", "supplier", "status", "delivery_date", "delivery_window")
    list_filter = ("status", "supplier")
    date_hierarchy = "delivery_date"
    autocomplete_fields = ("job",)
    inlines = [MaterialOrderLineInline]


@admin.register(m.MeasurementReport)
class MeasurementReportAdmin(admin.ModelAdmin):
    list_display = ("job", "provider", "total_squares", "waste_percent", "predominant_pitch", "ordered_at")
    list_filter = ("provider",)
    autocomplete_fields = ("job",)
    inlines = [RoofSectionInline]


@admin.register(m.InsuranceClaim)
class InsuranceClaimAdmin(admin.ModelAdmin):
    list_display = ("job", "carrier", "claim_number", "status", "date_of_loss")
    list_filter = ("status", "carrier")
    search_fields = ("claim_number", "carrier")
    inlines = [ClaimAmountInline]


@admin.register(m.PriceBookItem)
class PriceBookItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "unit", "cost", "price", "active")
    list_filter = ("category", "active")
    search_fields = ("name",)

    @admin.display(description="Cost")
    def cost(self, obj):
        return dollars(obj.cost_cents)

    @admin.display(description="Price")
    def price(self, obj):
        return dollars(obj.price_cents)


for model in (
    m.Inspection,
    m.Contract,
    m.Supplier,
    m.JobFile,
    m.Permit,
    m.Warranty,
    m.Note,
    m.Communication,
):
    admin.site.register(model)
