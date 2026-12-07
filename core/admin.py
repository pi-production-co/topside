"""The record screens (the Django admin, Unfold theme): one ModelAdmin per kind of record, the Employee and Job forms, and the shared list helpers.
"""
import threading
from datetime import date, datetime, time, timedelta

from django import forms
from django.contrib import admin, messages
from django.db import models as dj_models
from django.db.models import Q
from django.contrib.admin import DateFieldListFilter
from django.http import HttpResponseRedirect
from django.urls import reverse
from unfold.admin import ModelAdmin as _ModelAdmin
from unfold.decorators import action
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget, UnfoldAdminRadioSelectWidget, UnfoldAdminTextInputWidget, UnfoldBooleanSwitchWidget
from unfold.admin import StackedInline as _StackedInline
from unfold.admin import TabularInline as _TabularInline
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from . import datefmt as _datefmt
from . import branding, changelog, geocoding, lead_lists, links, return_to, roles
from .places import PropertyForm
from . import models as m
from .dollars import DollarsMixin


def without_fields(fieldsets, drop):
    """The same fieldsets with the named fields taken out (rows of several fields keep the rest; empty rows go)."""
    out = []
    for name, opts in fieldsets:
        rows = []
        for row in opts.get("fields", ()):
            if isinstance(row, (tuple, list)):
                row = tuple(f for f in row if f not in drop)
                if row:
                    rows.append(row if len(row) > 1 else row[0])
            elif row not in drop:
                rows.append(row)
        out.append((name, {**opts, "fields": tuple(rows)}))
    return out


class ModelAdmin(DollarsMixin, _ModelAdmin):
    """Unfold admin that shows `*_cents` fields as dollars, and (r390) goes back to the page you came from after Save or Delete
    (core/return_to.py)."""

    list_add_button = True          # v2 (r391): the "+ Add ..." button beside a list's title (templates/admin/change_list.html)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = {**(extra_context or {}), "return_to": return_to.remembered(request)}
        return super().changeform_view(request, object_id, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        extra_context = {**(extra_context or {}), "return_to": return_to.remembered(request)}
        return super().delete_view(request, object_id, extra_context)

    def response_post_save_add(self, request, obj):
        back = return_to.after_save(request, obj)
        return HttpResponseRedirect(back) if back else super().response_post_save_add(request, obj)

    def response_post_save_change(self, request, obj):
        back = return_to.after_save(request, obj)
        return HttpResponseRedirect(back) if back else super().response_post_save_change(request, obj)

    def response_add(self, request, obj, post_url_continue=None):
        response = super().response_add(request, obj, post_url_continue)
        if "_continue" in request.POST or "_addanother" in request.POST:
            response = return_to.carry(response, request)
        return response

    def response_change(self, request, obj):
        response = super().response_change(request, obj)
        if "_continue" in request.POST or "_addanother" in request.POST or "_saveasnew" in request.POST:
            response = return_to.carry(response, request)
        return response

    def response_delete(self, request, obj_display, obj_id):
        response = super().response_delete(request, obj_display, obj_id)
        gone = [reverse(f"admin:{self.opts.app_label}_{self.opts.model_name}_{n}", args=[obj_id]) for n in ("change", "delete")]
        back = return_to.after_delete(request, gone)
        if back and isinstance(response, HttpResponseRedirect) and "_popup" not in request.POST:
            return HttpResponseRedirect(back)
        return response


class TabularInline(DollarsMixin, _TabularInline):
    pass


class StackedInline(DollarsMixin, _StackedInline):
    pass


def dollars(c):
    return f"${(c or 0) / 100:,.2f}"


# --------------------------------------------------------------------------
# Inlines
# --------------------------------------------------------------------------
class StageHistoryInline(TabularInline):
    tab = True
    model = m.JobStageHistory
    extra = 0
    can_delete = False
    readonly_fields = ("from_stage", "to_stage", "changed_by", "changed_at")

    def has_add_permission(self, request, obj=None):
        return False


class ScheduleEntryInline(TabularInline):
    tab = True
    model = m.ScheduleEntry
    extra = 0
    fields = ("kind", "starts_at", "ends_at", "assigned_crew", "assigned_subcontractor", "status")
    fk_name = "job"


class VisitLineInline(TabularInline):
    model = m.VisitLine
    extra = 1
    fields = ("description", "quantity", "unit", "done", "sort_order")


class SubWorkOrderInline(TabularInline):
    tab = True
    model = m.SubWorkOrder
    extra = 0
    fields = ("subcontractor", "scope", "agreed_squares", "rate_per_square_cents", "final_squares", "status")


class NoteInline(TabularInline):
    tab = True
    model = m.Note
    extra = 0


class InsuranceClaimInline(StackedInline):
    tab = True
    model = m.InsuranceClaim
    extra = 0
    max_num = 1


class JobEstimateInline(TabularInline):
    """Estimates on the job page: a read-only list. Open one to edit its lines; start a new one from the job overview."""
    model = m.Estimate
    tab = True
    extra = 0
    fields = ("open_link", "tier", "status", "total", "print_link")
    readonly_fields = ("open_link", "total", "print_link")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Estimate")
    def open_link(self, obj):
        if not obj.pk:
            return "-"
        return format_html('<a href="{}"><b>Open estimate v{}</b></a>', reverse("admin:core_estimate_change", args=[obj.pk]), obj.version)

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents) if obj.pk else "-"

    @admin.display(description="Customer copy")
    def print_link(self, obj):
        if not obj.pk:
            return "-"
        return format_html('<a href="{}">Print / email</a>', reverse("estimate_print", args=[obj.pk]))


class JobInvoiceInline(TabularInline):
    """Invoices on the job page: a read-only list. Open one to see it, print it, send it or record a payment; start a new one from
    the job overview's New invoice button (so the job and suggested lines are already filled in)."""
    model = m.Invoice
    tab = True
    extra = 0
    max_num = 0
    can_delete = False
    template_after = "core/_job_invoice_add.html"      # the "Add an invoice" button under the list
    verbose_name_plural = "Invoices"
    fields = ("open_link", "kind", "status", "due_date", "total", "balance")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Invoice")
    def open_link(self, obj):
        return format_html('<a href="{}"><b>Open</b></a> &middot; <a href="{}">Print / send</a>', reverse("admin:core_invoice_change", args=[obj.pk]), reverse("invoice_print", args=[obj.pk]))

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents)

    @admin.display(description="Balance")
    def balance(self, obj):
        return dollars(obj.balance_cents)


class JobTimeEntryInline(TabularInline):
    model = m.TimeEntry
    tab = True
    extra = 0
    fields = ("employee", "clock_in", "clock_out", "break_minutes", "approved_at")
    # only job time hangs off a job, so shop, travel and training time never shows here


class JobMaterialOrderInline(TabularInline):
    model = m.MaterialOrder
    tab = True
    extra = 0
    fields = ("supplier", "status", "delivery_date", "delivery_window")
    show_change_link = True


class JobFileInline(TabularInline):
    model = m.JobFile
    tab = True
    extra = 0
    fields = ("kind", "file", "caption", "tags", "taken_at")


class EstimateLineInline(TabularInline):
    model = m.EstimateLine
    extra = 0


class InvoiceLineInline(TabularInline):
    model = m.InvoiceLine
    extra = 0


class ApplicationLineInline(InvoiceLineInline):
    """An application for payment's one line is worked out from its figures; change it with Edit this application, not here."""
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PaymentInline(TabularInline):
    model = m.Payment
    extra = 0
    readonly_fields = ("card_fee",)
    fields = ("method", "amount_cents", "received_at", "reference", "card_fee")

    @admin.display(description="Card fee on top")
    def card_fee(self, obj):
        return dollars(obj.fee_cents) if obj and obj.fee_cents else "-"


class MaterialOrderLineInline(TabularInline):
    model = m.MaterialOrderLine
    extra = 0


class RoofSectionInline(TabularInline):
    model = m.RoofSection
    extra = 0


class ClaimAmountInline(TabularInline):
    model = m.ClaimAmount
    extra = 0


class SubPaymentInline(TabularInline):
    model = m.SubPayment
    extra = 0


class BuildingInline(TabularInline):
    model = m.Building
    extra = 1
    fields = ("name", "notes")


ROLE_SUGGESTIONS = ("Accounting", "On-site contact", "Maintenance manager", "Property manager", "Owner", "Office manager", "Tenant")


class RoleInput(UnfoldAdminTextInputWidget):
    """A text box (styled like the rest) that suggests the usual roles but takes anything typed (r393)."""
    def render(self, name, value, attrs=None, renderer=None):
        attrs = {**(attrs or {}), "list": "contact-role-list", "autocomplete": "off"}
        opts = format_html_join("", '<option value="{}">', ((r,) for r in ROLE_SUGGESTIONS))
        return format_html('{}<datalist id="contact-role-list">{}</datalist>', super().render(name, value, attrs, renderer), opts)


class ContactPersonInline(TabularInline):
    """r393: other people to reach at this customer (accounting, on site, maintenance...), each with their own phone and email."""
    model = m.ContactPerson
    extra = 0
    fields = ("name", "role", "phone", "email", "notes")
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "role":
            kwargs["widget"] = RoleInput(attrs={"placeholder": "Accounting, On site..."})
        return super().formfield_for_dbfield(db_field, request, **kwargs)


class PropertyInline(TabularInline):
    model = m.Property
    form = PropertyForm
    extra = 0

    def get_extra(self, request, obj=None, **kwargs):
        return 1 if obj is None else 0                   # r403: a new customer starts with an empty address row ready to fill in

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if obj is None:                                  # r403: new customer: the map position fills in by itself once the address is saved
            fields = [f for f in fields if f not in ("latitude", "longitude")]
        return fields


# --------------------------------------------------------------------------
# Main admins
# --------------------------------------------------------------------------
_request_here = threading.local()


JOB_CHANGED_SINCE_OPENED = ("Someone else changed this job after you opened this page (for example its stage, price or dates), so your changes were not saved, "
                            "to avoid putting their changes back. Open the job again to see it as it is now, then make your change again.")


class JobAdminForm(forms.ModelForm):
    new_job_number = forms.CharField(
        label="Change job number", required=False, max_length=20,
        help_text="Owner and admin logins only. Leave empty to keep the current number. A note on the job records the change. The Housecall Pro number stays searchable in the job's Housecall Pro ID. Estimates and invoices that show the job number change with it.",
    )
    # r366: a fingerprint of the job's values on this form as the page was opened (rendered by core/_job_form_version.html). Saving checks it
    # against the job as it is now, so a page left open can't quietly put back a stage, price or date someone else changed in the meantime.
    opened_version = forms.CharField(required=False, widget=forms.HiddenInput)
    # r396: one Job type, Residential or Commercial, and this tick. The stored job type (stages, insurance steps) is worked out from them.
    is_insurance = forms.BooleanField(label="Insurance claim", required=False, widget=UnfoldBooleanSwitchWidget)
    NOT_FINGERPRINTED = ("new_job_number", "opened_version", "is_insurance")
    TYPE_FIELDS = ("work_type", "customer_type", "is_insurance")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["opened_version"] = self.fingerprint()
        from . import job_class
        work, cust, ins = job_class.form_values(self.instance) if self.instance.pk else ("", m.Job.CustomerType.RESIDENTIAL, False)
        for name, value in (("work_type", work), ("customer_type", cust), ("is_insurance", ins)):
            if name in self.fields and not self.initial.get(name):
                self.initial[name] = value
        for name, label in (("primary_contact", "Customer"), ("site", "Address")):        # r396: the words the office uses
            if name in self.fields:
                self.fields[name].label = label
        if "building" in self.fields:
            self.fields["building"].help_text = ""                 # the box already says to pick an address first
        for name in ("work_type", "customer_type"):
            f = self.fields.get(name)
            if f is not None:
                f.required = True
                f.choices = [c for c in f.choices if c[0]]                    # no empty choice: one has to be picked
                f.widget = UnfoldAdminRadioSelectWidget(radio_style=admin.HORIZONTAL, choices=f.choices)

    def fingerprint(self):
        """The current saved values of every job field this form edits. Values only, so a change to something this form doesn't show
        (a share link, the QuickBooks cost) doesn't count, while a change made any other way (a bulk tool, another page) does."""
        import hashlib
        import json
        from django.core.exceptions import FieldDoesNotExist

        values = {}
        for name in sorted(self.fields):
            if name in self.NOT_FINGERPRINTED:
                continue
            try:
                field = self.instance._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            value = field.value_from_object(self.instance)
            values[name] = sorted(o.pk for o in value) if field.many_to_many else value
        return hashlib.sha256(json.dumps(values, default=str, sort_keys=True).encode()).hexdigest()[:32]

    def clean(self):
        cleaned = super().clean()
        opened = cleaned.get("opened_version")
        # The instance still holds the saved values here (the posted ones are copied onto it only after clean()). No fingerprint posted
        # (a new job, or a form built without the page) means there is nothing to compare.
        if self.instance.pk and opened and opened != self.fingerprint():
            raise forms.ValidationError(JOB_CHANGED_SINCE_OPENED, code="stale")
        if "work_type" in self.fields and (not self.instance.pk or set(self.TYPE_FIELDS) & set(self.changed_data)):
            from . import job_class
            # set before the model's own checks run, so a stage that only fits insurance jobs is caught on the form
            self.instance.job_type = job_class.job_type_for(cleaned.get("work_type"), cleaned.get("customer_type"), cleaned.get("is_insurance"))
        if not self.instance.pk and "name" in cleaned:
            from . import job_names
            cleaned["name"] = job_names.follow_type(cleaned.get("name"), cleaned.get("work_type"))
        if cleaned.get("work_type") == m.Job.WorkType.EMERGENCY:          # r405: an emergency tarp is $500 unless someone typed a total
            from . import job_class
            if "contract_total_cents" in cleaned:
                cleaned["contract_total_cents"] = job_class.emergency_price(cleaned["work_type"], cleaned["contract_total_cents"])
            else:                                                          # a new job's form has no Money section
                self.instance.contract_total_cents = job_class.emergency_price(cleaned["work_type"], self.instance.contract_total_cents)
            if not self.instance.pk and "needs_materials" not in cleaned:
                self.instance.needs_materials = False                      # tarps come off the truck: no materials order to wait on
        return cleaned

    def clean_new_job_number(self):
        value = (self.cleaned_data.get("new_job_number") or "").strip()
        if not value or value == self.instance.job_number:
            return ""
        other = m.Job.objects.filter(job_number__iexact=value).exclude(pk=self.instance.pk).first()
        if other:
            raise forms.ValidationError(f"{value} is already the number of another job (the one at {other.site}). Pick a different number.")
        return value

    class Meta:
        model = m.Job
        fields = "__all__"


class ActiveOnlyFilter(admin.SimpleListFilter):
    """A 'Show' choice at the top of the filters. The plain list starts on the active records (no lost jobs, no declined estimates);
    'All' brings everything back. A search, or a filter on the same field (stage or status), shows everything so nothing is hidden by surprise."""
    title = "Show"
    parameter_name = "show"
    active_label = "Active"
    all_label = "All"
    specific_params = ()

    def __init__(self, request, params, model, model_admin):
        super().__init__(request, params, model, model_admin)
        asked = any(k in request.GET for k in ("q", *self.specific_params))
        if self.parameter_name not in self.used_parameters and not asked:
            self.used_parameters[self.parameter_name] = "active"

    def lookups(self, request, model_admin):
        return [("active", self.active_label), ("all", self.all_label)]

    def choices(self, changelist):
        for value, label in self.lookup_choices:
            yield {"selected": self.value() == value, "query_string": changelist.get_query_string({self.parameter_name: value}), "display": label}

    def hide(self, queryset):
        return queryset

    def queryset(self, request, queryset):
        return self.hide(queryset) if self.value() == "active" else queryset


class ActiveJobsFilter(ActiveOnlyFilter):
    active_label = "Active jobs (hides lost)"
    all_label = "All jobs"
    specific_params = ("stage__id__exact",)

    def hide(self, queryset):
        return queryset.exclude(stage__key="lost")


class InsuranceJobsFilter(admin.SimpleListFilter):
    """r396: Insurance claim, yes or no (the stored job type says it; there is no Retail any more)."""
    title = "Insurance claim"
    parameter_name = "insurance"

    def lookups(self, request, model_admin):
        return [("yes", "Yes"), ("no", "No")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(job_type=m.Job.JobType.INSURANCE)
        if self.value() == "no":
            return queryset.exclude(job_type=m.Job.JobType.INSURANCE)
        return queryset


class ActiveEstimatesFilter(ActiveOnlyFilter):
    active_label = "Active (hides declined and no answer)"
    all_label = "All estimates"
    specific_params = ("status__exact", "status")

    def hide(self, queryset):
        return queryset.exclude(status__in=[m.Estimate.Status.DECLINED, m.Estimate.Status.NO_ANSWER])


@admin.register(m.Job)
class JobAdmin(ModelAdmin):
    form = JobAdminForm
    change_form_before_template = "core/_job_form_version.html"     # r366: the hidden "as opened" fingerprint, inside the form
    list_before_template = "core/_job_list_top.html"
    list_display = ("job_number", "name", "site", "customer_link", "customer_phone", "type_col", "stage", "sales_rep", "contract_total", "sold_at", "heads_up_col")
    list_display_links = ("job_number", "site")            # job number or address opens the job
    list_select_related = ("site", "primary_contact", "stage", "sales_rep")
    list_filter = (ActiveJobsFilter, "work_type", "customer_type", InsuranceJobsFilter, "is_callback", "stage", "sales_rep", ("sold_at", DateFieldListFilter), ("completed_at", DateFieldListFilter), ("created_at", DateFieldListFilter))     # the dashboard cards link here
    search_fields = ("job_number", "name", "site__address", "primary_contact__name", "hcp_id")
    autocomplete_fields = ("site", "building", "primary_contact")

    class Media:
        js = ("core/job_name.js", "core/job_site.js")          # job_name: keeps the suggested name in step with the job type; job_site: the Site box follows the chosen customer

    def get_changeform_initial_data(self, request):
        from . import job_names
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("name", job_names.suggest(m.Job.JobType.RETAIL, work_type=initial.get("work_type") or ""))
        if "stage" not in initial:                                   # r396: a new job starts at the first stage
            first = m.StageDefinition.objects.filter(applies_to__in=("both", "retail")).exclude(key="lost").order_by("sort_order").first()
            if first:
                initial["stage"] = first.pk
        return initial

    def get_inline_instances(self, request, obj=None):
        return super().get_inline_instances(request, obj) if obj is not None else []        # r396: a new job has nothing to list yet

    def get_queryset(self, request):
        # a job's label names its address; the job search boxes list 20 at a time. The list's stage and sales rep columns are joined here too:
        # Django skips list_select_related when the queryset already joins something, so leaving them out made one extra query per row.
        return super().get_queryset(request).select_related("site", "primary_contact", "stage", "sales_rep")

    def get_search_results(self, request, queryset, search_term):
        """Same matching as search_fields (job number, Housecall Pro number, address, customer name; every word must match somewhere),
        written as three small look-ups instead of one big join, so the database can use its search indexes (migration 0049).
        Every job picker and the Jobs list search go through here."""
        words = (search_term or "").split()
        for word in words:
            queryset = queryset.filter(
                Q(pk__in=m.Job.objects.filter(Q(job_number__icontains=word) | Q(hcp_id__icontains=word) | Q(name__icontains=word)).values("pk"))
                | Q(site_id__in=m.Property.objects.filter(address__icontains=word).values("pk"))
                | Q(primary_contact_id__in=m.Contact.objects.filter(name__icontains=word).values("pk"))
            )
        return queryset, False
    readonly_fields = ("job_number", "cost_summary_display", "photos_link", "days_display")

    @admin.display(description="Customer", ordering="primary_contact__name")
    def customer_link(self, obj):
        c = obj.primary_contact
        return format_html('<a href="{}" class="font-semibold text-primary-600 dark:text-primary-500">{}</a>', reverse("customer_page", args=[c.pk]), c.name)

    def lookup_allowed(self, lookup, value, request=None):
        """Links and saved filters from before r396 may still filter on the stored job type; keep them working."""
        return lookup.split("__")[0] == "job_type" or super().lookup_allowed(lookup, value, request)

    @admin.display(description="Job type", ordering="work_type")
    def type_col(self, obj):
        return obj.type_label

    @admin.display(description="Heads-up", ordering="heads_up")
    def heads_up_col(self, obj):
        return format_html('<span class="has-headsup" style="color:#b45309;font-weight:600">&#9888; {}</span>', obj.heads_up) if obj.heads_up else "-"

    @admin.display(description="Phone")
    def customer_phone(self, obj):
        return links.phone_html(obj.primary_contact.phone, with_text=False) or "-"
    # r396: customer and address first, then what the job is. A new job asks only for these; Money, photos and the rest come once it exists.
    fieldsets = (
        (
            "Customer and address",
            {"fields": (("primary_contact", "site"), "building")},          # customer first: the Site box then follows it (job_site.js)
        ),
        (
            "Details",
            {
                "fields": (
                    "work_type",
                    ("customer_type", "is_insurance"),
                    ("name", "job_number"),                   # r404: two to a row (design.css); a new job has no number field, so its name stands alone
                    ("stage", "lead_source"),
                    ("sales_rep", "project_manager"),
                    "heads_up",
                    "needs_materials",
                    "photos_link",
                    "hcp_id",
                ),
            },
        ),
        (
            "Money",
            {
                "fields": (
                    "contract_total_cents",
                    ("sold_at", "completed_at"),
                    ("is_callback", "callback_cost_cents"),
                    "cost_summary_display",
                ),
            },
        ),
    )
    inlines = [
        ScheduleEntryInline,
        JobEstimateInline,
        JobInvoiceInline,
        JobMaterialOrderInline,
        JobTimeEntryInline,
        SubWorkOrderInline,
        InsuranceClaimInline,
        JobFileInline,
        NoteInline,
        StageHistoryInline,
    ]

    @admin.display(description="Day by day")
    def days_display(self, obj):
        from django.template.loader import render_to_string
        from . import job_days
        info = job_days.build(obj) if obj and obj.pk else None
        if info:
            request = getattr(_request_here, "request", None)
            info["can_split"] = bool(request and roles.may_hcp_import(request.user))
        return render_to_string("core/_job_days.html", {"info": info, "job_id": obj.pk}) if info else "-"

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Opening an existing job shows the read-only overview; the Edit button adds ?edit=1 to get the form.
        if object_id and request.method == "GET" and not {"edit", "_popup", "_to_field"} & set(request.GET):
            return HttpResponseRedirect(reverse("job_overview", args=[object_id]))
        _request_here.request = request            # the Days section needs to know who is looking (thread-local, so requests do not mix)
        try:
            response = super().changeform_view(request, object_id, form_url, extra_context)
            if hasattr(response, "render") and not response.is_rendered:
                response.render()                  # the page is built lazily, so build it while the request is still set
            return response
        finally:
            _request_here.request = None

    def response_add(self, request, obj, post_url_continue=None):
        """From a brand-new customer's "+ New estimate": after the job is saved, carry on to the estimate form for it."""
        if (request.GET.get("then") == "estimate" and "_save" in request.POST and "_popup" not in request.POST
                and request.user.has_perm("core.add_estimate")):
            super().response_add(request, obj, post_url_continue)        # keeps the usual "job saved" message
            return HttpResponseRedirect(f"{reverse('admin:core_estimate_add')}?job={obj.pk}&version=1")
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        """After saving, go back to the overview (or stay in the form for 'Save and continue editing')."""
        response = super().response_change(request, obj)
        if "_popup" in request.POST or not isinstance(response, HttpResponseRedirect):
            return response
        if "_continue" in request.POST:
            return HttpResponseRedirect(reverse("admin:core_job_change", args=[obj.pk]) + "?edit=1")
        if "_save" in request.POST:
            return HttpResponseRedirect(reverse("job_overview", args=[obj.pk]))
        return response

    def _may_renumber(self, request, obj):
        return obj is not None and obj.pk is not None and roles.may_change_job_number(request.user)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if not self._may_renumber(request, obj):
            form = type(form.__name__, (form,), {"new_job_number": None})      # the field is only for owner and admin logins
        return form

    def get_fieldsets(self, request, obj=None):
        from . import job_days
        sets = list(super().get_fieldsets(request, obj))
        if self._may_renumber(request, obj):
            sets = [(name, {**opts, "fields": tuple(opts["fields"]) + ("new_job_number",)} if name == "Details" else opts) for name, opts in sets]
        if obj is not None and obj.pk and job_days.build(obj):
            sets.insert(1, ("Days", {"fields": ("days_display",)}))
        if obj is None:      # r396: nothing to show yet on a new job, and the money comes later
            sets = [s for s in without_fields(sets, ("hcp_id", "photos_link", "job_number", "needs_materials")) if s[0] != "Money"]
        return sets

    @admin.display(description="Contract")
    def contract_total(self, obj):
        return dollars(obj.contract_total_cents)

    @admin.display(description="Photos")
    def photos_link(self, obj):
        if not obj.pk:
            return "Save the job first."
        n = obj.files.filter(kind="photo").count()
        return format_html('<a href="{}">{} photo{} &mdash; open the gallery, take photos</a>', reverse("job_photos", args=[obj.pk]), n, "" if n == 1 else "s")

    @admin.display(description="Job costing")
    def cost_summary_display(self, obj):
        if not obj.pk:
            return "Save the job first."
        s = obj.cost_summary()
        pct = f" ({s['margin_pct']}%)" if s["margin_pct"] is not None else ""
        warn = ""
        if s["unapproved_time_entries"]:
            warn = format_html("<br><em>{} time entries not yet approved</em>", s["unapproved_time_entries"])
        if s["qbo_cost_cents"] is not None:
            q = s["qbo_split"]
            warn = format_html("<br><em>Total cost is the figure from QuickBooks as of {}. Topside's own tracking adds up to {}, which is not counted.</em>{}",
                               s["qbo_cost_as_of"].strftime("%m/%d/%Y") if s["qbo_cost_as_of"] else "the last import", dollars(s["tracked_cost_cents"]), warn)
            if q["split"]:
                warn = format_html("<br><em>Split from the QuickBooks Detail report. Other cost: {}. Card fees: {}{}.</em>{}", dollars(q["other"]), dollars(q["fees"]),
                                   " (left out of the total, see Branding)" if q["fees_left_out"] else " (counted in the total)", warn)
        return format_html(
            "Contract: {}<br>Collected: {}<br>Materials: {}<br>In-house labor: {}<br>"
            "Sub labor: {}<br><strong>Total cost: {}</strong><br><strong>Margin: {}{}</strong>{}",
            dollars(s["contract_total_cents"]),
            dollars(s["collected_cents"]),
            dollars(s["materials_cents"]),
            dollars(s["in_house_labor_cents"]) if s["qbo_split"] and s["qbo_split"]["split"] else f'{s["in_house_hours"]:.1f} hours (pay is in QuickBooks)',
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
        new_number = form.cleaned_data.get("new_job_number") if change and self._may_renumber(request, obj) else ""
        old_number = obj.job_number
        if new_number:
            obj.job_number = new_number
        super().save_model(request, obj, form, change)
        if new_number:
            m.Note.objects.create(job=obj, body=f"Job number changed from {old_number} to {new_number} by {request.user.get_username()}.")
            messages.success(request, f"Job number changed from {old_number} to {new_number}.")
        if not change:
            m.JobStageHistory.objects.create(job=obj, to_stage=obj.stage, changed_by=request.user)
        elif old_stage is not None:
            m.JobStageHistory.objects.create(job=obj, from_stage=old_stage, to_stage=obj.stage, changed_by=request.user)


def _geocode_and_report(request, prop, changed_fields):
    """Fill in a property's map coordinates after an address is added or changed."""
    if not geocoding.needs_geocode(prop, changed_fields):
        return
    if not geocoding.geocode_property(prop):
        messages.warning(
            request,
            f"Couldn't find '{prop.address}' on the map, so its aerial view will search by address. "
            "Check the address, or type the latitude and longitude in by hand.",
        )


@admin.register(m.Building)
class BuildingAdmin(ModelAdmin):
    """Reached from a property's page or the job form's building box; not in the sidebar."""
    list_display = ("name", "property")
    search_fields = ("name", "property__address", "property__city")
    autocomplete_fields = ("property",)


@admin.register(m.Contact)
class ContactAdmin(ModelAdmin):
    list_before_template = "core/_contact_list_top.html"
    list_display = ("name", "call_link", "email_link", "source", "page_link")
    ordering = ("-pk",)                  # newest first: a contact you just added is the first one in every customer picker (it had no order at all, so a new one could sit anywhere in the list)
    list_filter = (("created_at", DateFieldListFilter),)          # the dashboard's "New customers" card links here
    search_fields = ("name", "contact_person", "phone", "email", "hcp_id", "properties__address", "properties__zip_code", "jobs__job_number", "people__name", "people__phone", "people__email")
    inlines = [PropertyInline, ContactPersonInline]          # r403: addresses first, right under the customer's details
    fieldsets = (
        # r403: two fields to a row so the whole form fits without scrolling; Properties sit right under this (admin/core/contact/change_form.html)
        (None, {"fields": (("name", "contact_person"), ("phone", "email"), ("preferred_contact", "source"), "hcp_id")}),
        ("Automatic messages", {"fields": (("no_review", "no_deposit_link"),)}),
        ("Text messages", {"fields": (("sms_consent_how", "sms_consent_at"), ("sms_opt_out", "sms_ask_sent_at"))}),
    )
    readonly_fields = ("sms_ask_sent_at",)

    def get_fieldsets(self, request, obj=None):
        sets = super().get_fieldsets(request, obj)
        return without_fields(sets, ("hcp_id", "sms_ask_sent_at")) if obj is None else sets          # r396: not something anyone types for a new customer

    def save_model(self, request, obj, form, change):
        if obj.sms_consent_how and not obj.sms_consent_at:
            obj.sms_consent_at = timezone.now()
        super().save_model(request, obj, form, change)

    @admin.display(description="Phone", ordering="phone")
    def call_link(self, obj):
        return links.phone_html(obj.phone) or "-"

    @admin.display(description="Email", ordering="email")
    def email_link(self, obj):
        return links.email_html(obj.email) or "-"

    @admin.display(description="")
    def page_link(self, obj):
        return format_html('<a href="{}" class="font-semibold text-primary-600 dark:text-primary-500">Customer page &rarr;</a>', reverse("customer_page", args=[obj.pk]))

    actions_detail = ["open_customer_page"]

    def response_post_save_change(self, request, obj):
        """Save returns to the customer's own page (where editing was started), not the customer list. 'Save and continue editing' still stays on the form."""
        if "_popup" in request.POST:
            return super().response_post_save_change(request, obj)
        return HttpResponseRedirect(reverse("customer_page", args=[obj.pk]))

    def save_formset(self, request, form, formset, change):
        instances = formset.save()
        if formset.model is m.Property:
            changed = {f.instance.pk: f.changed_data for f in formset.forms if f.instance.pk}
            for prop in instances:
                _geocode_and_report(request, prop, changed.get(prop.pk, []))

    @action(description="Customer page", url_path="customer-page", icon="person")
    def open_customer_page(self, request, object_id):
        return HttpResponseRedirect(reverse("customer_page", args=[object_id]))


@admin.register(m.Prospect)
class ProspectAdmin(ModelAdmin):
    """A lighter record than a customer: someone who might become one. Vet them, then convert."""
    list_display = ("name", "contact_person", "call_link", "score_mark", "status", "priority", "assigned_to", "follow_up_on", "source", "vetted_mark")
    list_filter = ("status", "assigned_to", "priority", "deal_value", "customer_type", "source", "interest", lead_lists.LeadScoreFilter, lead_lists.CalledFilter, lead_lists.FollowUpFilter, lead_lists.StalledFilter, lead_lists.EmailFilter, ("created_at", DateFieldListFilter))
    search_fields = ("name", "contact_person", "phone", "email", "address", "source", "customer_type", "notes")
    list_before_template = "core/_prospect_list_top.html"
    actions = ["follow_today", "follow_tomorrow", "assign_to_someone", "assign_to_me", "unassign", "stop_emails", "resume_emails", "email_leads", "export_csv"]
    autocomplete_fields = ("assigned_to",)
    ordering = ("-pk",)
    actions_detail = ["convert_to_customer"]
    change_form_before_template = "core/_prospect_log_call.html"
    # r404: two to a row (side by side on a wide screen: core/static/core/design.css), so a new prospect fits without scrolling
    fieldsets = (
        (None, {"fields": (("name", "source"), ("contact_person", "contact_title"), ("phone", "email"), ("interest", "customer_type"), ("deal_value", "priority"))}),
        ("Property", {"fields": ("address", ("city", "state", "zip_code"))}),
        ("Following up", {"fields": (("status", "assigned_to"), "follow_up_on", "notes", "email_opt_out", "sequence_stopped")}),     # switches keep a row each: their notes need the room
        ("Vetting", {
            "description": "Tick these as you confirm them. When they are all ticked, set the status to Qualified and use Make customer to create the customer record.",
            "fields": ("contact_verified", "address_verified", "decision_maker"),
        }),
    )

    def change_view(self, request, object_id, form_url="", extra_context=None):
        from . import leads
        from . import call_views
        from . import intake
        p = m.Prospect.objects.filter(pk=object_id).first() if str(object_id).isdigit() else None
        return super().change_view(request, object_id, form_url, {**(extra_context or {}), "call_outcomes": leads.OUTCOMES, "can_call": call_views.can_call(request), "intake": intake.for_prospect(p) if p else None})

    @admin.display(description="Phone", ordering="phone")
    def call_link(self, obj):
        return links.phone_html(obj.phone) or "-"

    @admin.action(description="Follow up today", permissions=["change"])
    def follow_today(self, request, queryset):
        n = queryset.update(follow_up_on=timezone.localdate(), updated_at=timezone.now())
        self.message_user(request, f"{n} set to follow up today.")

    @admin.action(description="Follow up tomorrow", permissions=["change"])
    def follow_tomorrow(self, request, queryset):
        n = queryset.update(follow_up_on=timezone.localdate() + timedelta(days=1), updated_at=timezone.now())
        self.message_user(request, f"{n} set to follow up tomorrow.")

    @admin.action(description="Assign to someone...", permissions=["change"])
    def assign_to_someone(self, request, queryset):
        """r392: tick any number of prospects (new or old), pick a person, and they are all theirs. Each one is saved on its own, so its own save rules run."""
        from django.template.response import TemplateResponse
        people = m.Employee.objects.filter(active=True).order_by("name")
        if request.POST.get("assign_apply"):
            raw = request.POST.get("employee", "")
            emp = people.filter(pk=raw).first() if raw.isdigit() else None
            if raw and emp is None:
                self.message_user(request, "That person is not an active employee.", messages.ERROR)
                return None
            n = 0
            for p in queryset:
                if p.assigned_to_id != (emp.pk if emp else None):
                    p.assigned_to = emp
                    p.save(update_fields=["assigned_to", "updated_at"])
                    n += 1
            self.message_user(request, f"{n} assigned to {emp.name if emp else 'no one'}." + (f" {queryset.count() - n} already were." if queryset.count() > n else ""))
            return None
        return TemplateResponse(request, "core/prospect_assign.html", {
            **self.admin_site.each_context(request), "title": "Assign prospects", "opts": self.model._meta, "prospects": queryset.select_related("assigned_to")[:500],
            "count": queryset.count(), "ids": list(queryset.values_list("pk", flat=True)), "people": people, "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
        })

    @admin.action(description="Assign to me", permissions=["change"])
    def assign_to_me(self, request, queryset):
        emp = getattr(request.user, "employee", None) if request.user.pk else None
        if not emp or not emp.active:
            self.message_user(request, "Your login is not linked to an employee record, so there is no one to assign them to.", messages.ERROR)
            return
        self.message_user(request, f"{queryset.update(assigned_to=emp, updated_at=timezone.now())} assigned to {emp.name}.")

    @admin.action(description="Unassign", permissions=["change"])
    def unassign(self, request, queryset):
        self.message_user(request, f"{queryset.update(assigned_to=None, updated_at=timezone.now())} unassigned.")

    @admin.action(description="Stop the automatic emails", permissions=["change"])
    def stop_emails(self, request, queryset):
        self.message_user(request, f"Automatic emails stopped for {queryset.update(sequence_stopped=True, updated_at=timezone.now())}.")

    @admin.action(description="Allow the automatic emails again", permissions=["change"])
    def resume_emails(self, request, queryset):
        n = queryset.filter(email_opt_out=False).update(sequence_stopped=False, updated_at=timezone.now())
        skipped = queryset.filter(email_opt_out=True).count()
        self.message_user(request, f"Automatic emails allowed again for {n}." + (f" {skipped} unsubscribed and left alone." if skipped else ""))

    @admin.action(description="Email these leads...", permissions=["change"])
    def email_leads(self, request, queryset):
        from django.http import HttpResponseRedirect
        from django.urls import reverse
        request.session["bulk_email_ids"] = list(queryset.values_list("pk", flat=True)[:500])
        return HttpResponseRedirect(reverse("bulk_email"))

    @admin.action(description="Download as a spreadsheet (CSV)")
    def export_csv(self, request, queryset):
        from django.http import HttpResponse
        resp = HttpResponse(lead_lists.export_csv(queryset), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="prospects.csv"'
        return resp

    @admin.display(description="Score")
    def score_mark(self, obj):
        from . import lead_score
        if not obj.is_open:
            return "-"
        sc = lead_score.score(obj)
        return f"{sc['label']} {sc['points']}"

    @admin.display(description="Vetted", boolean=True)
    def vetted_mark(self, obj):
        return obj.vetted

    @action(description="Make customer", url_path="make-customer", icon="person_add",
            permissions=["convert"])
    def convert_to_customer(self, request, object_id):
        prospect = m.Prospect.objects.get(pk=object_id)
        back = reverse("admin:core_prospect_change", args=[object_id])
        try:
            contact, created = prospect.convert()
        except ValueError as e:
            messages.error(request, str(e))
            return HttpResponseRedirect(back)
        messages.success(request, f"{prospect.name} is now a customer." if created else f"{prospect.name} matched an existing customer (same phone or email), so no duplicate was made.")
        return HttpResponseRedirect(reverse("customer_page", args=[contact.pk]))

    def has_convert_permission(self, request, obj=None):
        u = request.user
        return u.has_perm("core.change_prospect") and u.has_perm("core.add_contact") and u.has_perm("core.add_property")


@admin.register(m.Property)
class PropertyAdmin(ModelAdmin):
    list_before_template = "core/_property_list_top.html"
    form = PropertyForm
    list_display = ("address", "city", "contact")
    ordering = ("-pk",)                  # newest first, same reason as contacts
    search_fields = ("address", "city", "contact__name")
    autocomplete_fields = ("contact",)                   # a dropdown of every customer is tens of thousands of options
    list_select_related = ("contact",)
    inlines = [BuildingInline]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        _geocode_and_report(request, obj, form.changed_data)


from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget as _UnfoldCheckboxes  # noqa: E402


class EmployeeForm(forms.ModelForm):
    """Adds 'create a login for this person' so an employee and their sign-in are one step."""
    create_login = forms.BooleanField(required=False, initial=True, label="This person signs in to the app",
                                      help_text="Ticked: a sign-in is made for them when you save, and their role decides what they can see. Untick for someone who never signs in (for example a sub's helper).")
    login_username = forms.CharField(required=False, max_length=150, label="Username",
                                     help_text="Leave blank to use the first part of their email, or their name (for example sam.lee).")
    login_password = forms.CharField(required=False, label="Temporary password",
                                     help_text="Leave blank and a strong one is made and shown once after you save. Ask them to change it after signing in.")
    also_roles = forms.MultipleChoiceField(required=False, choices=m.Employee.Role.choices, widget=_UnfoldCheckboxes, label="Also has these roles",
                                           help_text="For someone who does two jobs (Office and Bookkeeper, say). The Role above stays their main one; they can see and do everything either role allows.")

    class Meta:
        model = m.Employee
        fields = "__all__"
        exclude = ("extra_roles",)                    # edited through "Also has these roles" above

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None and self.instance.pk:
            self.initial["also_roles"] = self.instance.extra_role_list

    def _username(self):
        from django.utils.text import slugify

        name = (self.cleaned_data.get("login_username") or "").strip()
        if name:
            return name
        email = (self.cleaned_data.get("email") or "").split("@")[0]
        return email or slugify(self.cleaned_data.get("name") or "", allow_unicode=False).replace("-", ".")

    def clean(self):
        data = super().clean()
        if not data.get("create_login"):
            return data
        from django.contrib.auth import get_user_model
        from django.contrib.auth.password_validation import validate_password

        if data.get("user"):
            self.add_error("create_login", "This person already has a login chosen. Clear it first, or untick this.")
            return data
        username = self._username()
        if not username:
            self.add_error("login_username", "Type a username (there is no email or name to make one from).")
        elif get_user_model().objects.filter(username__iexact=username).exists():
            self.add_error("login_username", f"The username \"{username}\" is already taken. Pick another, or choose that login in the Login box instead.")
        if data.get("login_password"):
            try:
                validate_password(data["login_password"])
            except forms.ValidationError as exc:
                self.add_error("login_password", exc)
        data["_username"] = username
        return data


@admin.register(m.Employee)
class EmployeeAdmin(ModelAdmin):
    form = EmployeeForm
    list_before_template = "core/_phone_generic.html"
    list_display = ("picture_col", "name", "roles_col", "phone", "active")
    list_display_links = ("picture_col", "name")
    list_filter = ("role", "active")
    search_fields = ("name", "hcp_id")
    PROTECTED_ROLES = ("owner", "executive")                 # only an owner hands these out, as a main role or an extra one

    @staticmethod
    def _boss(request):
        """Owner-level: may link existing logins and hand out the Owner role. Office can add and edit people, but cannot make anyone an owner."""
        return request.user.is_superuser or request.user.has_perm("auth.add_user")

    @staticmethod
    def _may_make_login(request):
        return EmployeeAdmin._boss(request) or request.user.has_perm("core.add_employee")

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "role" and not self._boss(request):
            kwargs["choices"] = [c for c in m.Employee.Role.choices if c[0] not in ("owner", "executive")]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        if "role" in form.base_fields and "also_roles" in form.base_fields:               # show "Also has these roles" right under Role
            ordered = {}
            for name, field in form.base_fields.items():
                if name != "also_roles":
                    ordered[name] = field
                if name == "role":
                    ordered["also_roles"] = form.base_fields["also_roles"]
            form.base_fields = ordered
        if not self._boss(request) and "also_roles" in form.base_fields:
            import copy
            field = copy.deepcopy(form.base_fields["also_roles"])      # this form class only: never touch the shared field
            field.choices = [c for c in m.Employee.Role.choices if c[0] not in self.PROTECTED_ROLES]
            form.base_fields["also_roles"] = field
        return form

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.has_role("owner") and not self._boss(request):
            return False                                           # only an owner edits an owner (main role or extra)
        return super().has_change_permission(request, obj)

    @admin.display(description="")
    def picture_col(self, obj):
        if obj.photo:
            return format_html('<img src="{}" alt="" style="width:32px;height:32px;border-radius:50%;object-fit:cover">', obj.photo.url)
        return format_html('<span style="display:inline-flex;width:32px;height:32px;border-radius:50%;background:#e5e7eb;color:#374151;align-items:center;justify-content:center;font-weight:600">{}</span>', (obj.name or "?")[:1].upper())

    @admin.display(description="Role", ordering="role")
    def roles_col(self, obj):
        return obj.roles_label

    def get_fieldsets(self, request, obj=None):
        extras = ("create_login", "login_username", "login_password")
        sets = [(title, {**opts, "fields": [f for f in opts["fields"] if f not in extras]}) for title, opts in super().get_fieldsets(request, obj)]
        if obj is None or not self._boss(request):
            # Adding: the sign-in is made right here, so the "link an existing login" choice would only confuse (it stays on the owner's edit page).
            # Office never links existing logins (that could attach an owner's login to a lesser role record).
            sets = [(title, {**opts, "fields": [f for f in opts["fields"] if f != "user"]}) for title, opts in sets]
        if self._may_make_login(request) and not (obj and obj.user_id):
            box = ("Sign-in", {"description": "Most people only need a name, a role and this box. Leave the username and password blank and Topside makes them; you are shown a temporary password once, and they choose their own the first time they sign in.",
                               "fields": ("create_login", "login_username", "login_password")})
            if obj is None:
                sets.insert(0, box)
            else:
                sets.append(box)
        return sets

    def save_model(self, request, obj, form, change):
        chosen = list(form.cleaned_data.get("also_roles") or [])
        before = m.Employee.objects.filter(pk=obj.pk).first() if obj.pk else None
        if before is not None and not self._boss(request):
            chosen += [r for r in before.extra_role_list if r in self.PROTECTED_ROLES]       # not shown to them, so never dropped by their save
        obj.extra_roles = ",".join(r for r in dict.fromkeys(chosen) if r != obj.role)
        if "photo" in getattr(form, "changed_data", ()) and form.cleaned_data.get("photo"):
            from . import people_photos
            obj.photo.save(f"{obj.pk or 'new'}.jpg", people_photos.square(form.cleaned_data["photo"]), save=False)      # a small centred square, whatever the camera sent
        make =form.cleaned_data.get("create_login") and self._may_make_login(request) and not obj.user_id
        if make:

            from django.contrib.auth import get_user_model

            password = form.cleaned_data.get("login_password") or ""
            generated = not password
            if generated:
                from .password_rules import generate
                password = generate()
            first, _, last = obj.name.partition(" ")
            user = get_user_model().objects.create_user(form.cleaned_data["_username"], email=obj.email, password=password, first_name=first, last_name=last, is_staff=True)
            obj.user = user
            from .middleware import require
            require(user)                                          # they pick their own password the first time they sign in
        super().save_model(request, obj, form, change)            # linking the login also puts it in the role's group
        if make:
            tail = f" Temporary password: {password}  (shown once; they will be asked to choose their own when they first sign in)." if generated else " They sign in with the password you typed and will be asked to choose their own."
            messages.success(request, f"Login created for {obj.name}. Username: {user.username}.{tail}")



@admin.register(m.Crew)
class CrewAdmin(ModelAdmin):
    list_before_template = "core/_tabs_before.html"
    list_display = ("name", "lead", "active")
    filter_horizontal = ("members",)


class SubDocumentInline(TabularInline):
    model = m.SubDocument
    extra = 1
    fields = ("kind", "file", "expires_on", "note")
    verbose_name = "document"
    verbose_name_plural = "Documents (W-9, insurance certificate, license...)"


@admin.register(m.Subcontractor)
class SubcontractorAdmin(ModelAdmin):
    list_before_template = "core/_tabs_before.html"
    list_display = ("company", "trade", "rate", "w9_on_file", "coi_expires_on", "active")
    list_filter = ("w9_on_file", "active")
    inlines = [SubDocumentInline]

    def save_formset(self, request, form, formset, change):
        for obj in formset.save(commit=False):
            if isinstance(obj, m.SubDocument) and not obj.uploaded_by_id:
                obj.uploaded_by = request.user
            obj.save()
        for obj in formset.deleted_objects:
            obj.delete()
        formset.save_m2m()

    @admin.display(description="Default $/sq")
    def rate(self, obj):
        return dollars(obj.default_rate_per_square_cents)


@admin.register(m.ExpenseAccount)
class ExpenseAccountAdmin(ModelAdmin):
    """Setup > Accounting setup > Expense accounts: where bill lines get filed (see core/books.py)."""
    list_before_template = "core/_phone_generic.html"
    list_display = ("sort_order", "code", "name", "kind", "active")
    list_display_links = ("name",)
    list_editable = ("sort_order", "active")
    list_filter = ("kind", "active")
    search_fields = ("name", "code")


@admin.register(m.StageDefinition)
class StageDefinitionAdmin(ModelAdmin):
    list_before_template = "core/_phone_generic.html"
    list_display = ("sort_order", "label", "key", "applies_to")
    list_display_links = ("label",)
    list_editable = ("sort_order",)


@admin.register(m.StageMessage)
class StageMessageAdmin(ModelAdmin):
    """Setup > Customer messages: what the customer is told when a job moves into a stage. Everything starts off."""
    list_display = ("stage", "enabled", "send_text", "send_email")
    list_filter = ("enabled",)
    readonly_fields = ("preview",)
    fieldsets = (
        (None, {"description": "Pick a stage, then say how the customer is told when a job moves into it. <b>Nothing is sent until you tick Send automatically.</b> "
                               "A message goes out the moment the job is moved, and moving it back does not take it back. "
                               "Texts follow your text rules: only customers who agreed, never ones marked Do not text. Each job gets each message once.",
                "fields": ("stage", "enabled")}),
        ("Text", {"fields": ("send_text", "text_body")}),
        ("Email", {"fields": ("send_email", "email_subject", "email_body")}),
        ("What it will say", {"description": "A sample using made-up customer details. Fill-in words: {first_name} {company} {address} {job_number} {stage}.", "fields": ("preview",)}),
    )

    @admin.display(description="Sample")
    def preview(self, obj):
        from django.utils.html import format_html
        from . import stage_messages
        if not obj or not obj.pk:
            return "Save it first to see a sample."
        ex = stage_messages.example(obj)
        return format_html("<b>Text:</b> {}<br><b>Email subject:</b> {}<br><b>Email:</b><br><pre style=\"white-space:pre-wrap;margin:0\">{}</pre>", ex["text"], ex["subject"], ex["email"])

    def get_readonly_fields(self, request, obj=None):
        return (*self.readonly_fields, "stage") if obj else self.readonly_fields

    def save_model(self, request, obj, form, change):
        if obj.enabled and not (obj.send_text or obj.send_email):
            messages.warning(request, "Send automatically is on, but neither Send a text nor Send an email is ticked, so nothing will go out.")
        super().save_model(request, obj, form, change)


@admin.register(m.StageMessageSent)
class StageMessageSentAdmin(ModelAdmin):
    """Setup > Customer message log: every attempt, with the reason when nothing went out. Read only."""
    list_display = ("created_at", "job", "stage", "channel", "ok", "note", "to")
    list_filter = ("ok", "channel", "stage")
    search_fields = ("job__job_number", "to", "note")
    date_hierarchy = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ChecklistTemplateItemInline(TabularInline):
    model = m.ChecklistTemplateItem
    extra = 3
    fields = ("sort_order", "is_heading", "text", "required", "needs_photo")


@admin.register(m.ChecklistTemplate)
class ChecklistTemplateAdmin(ModelAdmin):
    """The lists crew tick off on a job (Setup > Checklist templates). Editing one never changes jobs that already have it."""
    list_before_template = "core/_phone_generic.html"
    list_display = ("name", "item_count", "must_finish_before", "active", "sort_order")
    list_display_links = ("name",)
    list_editable = ("active", "sort_order")
    inlines = [ChecklistTemplateItemInline]

    class Media:
        css = {"all": ("core/phone_lines.css",)}

    @admin.display(description="Items")
    def item_count(self, obj):
        return obj.items.count()


class TaskTemplateItemInline(TabularInline):
    model = m.TaskTemplateItem
    extra = 3
    fields = ("sort_order", "title", "days_after", "assign_to", "employee", "after")


@admin.register(m.TaskTemplate)
class TaskTemplateAdmin(ModelAdmin):
    """"When a job enters this stage, add these tasks" (Setup > Task templates). Editing one never changes tasks already created."""
    list_before_template = "core/_phone_generic.html"
    list_display = ("name", "stage", "item_count", "active", "sort_order")
    list_display_links = ("name",)
    list_editable = ("active", "sort_order")
    inlines = [TaskTemplateItemInline]

    class Media:
        css = {"all": ("core/phone_lines.css",)}

    @admin.display(description="Tasks")
    def item_count(self, obj):
        return obj.items.count()


class PhaseTemplateItemInline(TabularInline):
    model = m.PhaseTemplateItem
    extra = 4
    fields = ("sort_order", "name", "days", "lag_days", "milestone")


@admin.register(m.PhaseTemplate)
class PhaseTemplateAdmin(ModelAdmin):
    """The standard phases of a kind of job, laid out on a Gantt chart when you start a job's project timeline (Setup > Phase templates). Editing one never changes timelines already started."""
    list_before_template = "core/_phone_generic.html"
    list_display = ("name", "job_type", "phase_count", "active", "sort_order")
    list_display_links = ("name",)
    list_editable = ("active", "sort_order")
    inlines = [PhaseTemplateItemInline]

    class Media:
        css = {"all": ("core/phone_lines.css",)}

    @admin.display(description="Phases")
    def phase_count(self, obj):
        return obj.items.count()


@admin.register(m.Task)
class TaskAdmin(ModelAdmin):
    """Every task in a list you can filter and edit. Most people use My tasks (sidebar) and the Tasks card on a job instead."""
    list_before_template = "core/_phone_generic.html"
    list_select_related = ("job", "job__site", "assigned_to")
    list_display = ("title", "job", "assigned_to", "due_on", "repeat", "status")
    list_display_links = ("title",)
    list_filter = ("assigned_to", ("due_on", admin.DateFieldListFilter))
    search_fields = ("title", "job__job_number", "job__primary_contact__name")
    autocomplete_fields = ("job",)
    fields = ("title", "notes", "job", "assigned_to", "due_on", "repeat")

    class Media:
        css = {"all": ("core/phone_lines.css",)}

    @admin.display(description="Status")
    def status(self, obj):
        return f"Done {obj.done_at:%b} {obj.done_at.day}" if obj.done_at else "Open"

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


class MaterialTemplateItemInline(TabularInline):
    model = m.MaterialTemplateItem
    extra = 3
    fields = ("sort_order", "price_book_item", "description", "quantity", "unit", "note")


@admin.register(m.MaterialTemplate)
class MaterialTemplateAdmin(ModelAdmin):
    """Starter material lists (Setup > Material list templates). Copying one onto a job never changes the template."""
    list_before_template = "core/_phone_generic.html"
    list_display = ("name", "item_count", "active", "sort_order")
    list_display_links = ("name",)
    list_editable = ("active", "sort_order")
    inlines = [MaterialTemplateItemInline]

    class Media:
        css = {"all": ("core/phone_lines.css",)}

    @admin.display(description="Items")
    def item_count(self, obj):
        return obj.items.count()


def _ids(value):
    """Employee ids from a form's initial value: a list of ids or employees, or one id as text (the schedule board's + links pass ?employees=5)."""
    if value in (None, ""):
        return []
    items = str(value).split(",") if isinstance(value, (str, int)) else value
    out = []
    for v in items:
        v = getattr(v, "pk", v)
        if str(v).strip().isdigit():
            out.append(int(v))
    return out


class ScheduleEntryAdminForm(forms.ModelForm):
    """r398: estimates and inspections pick estimators; other visits pick a crew or a sub, plus anyone else by name (core/visit_availability.py)."""
    estimators = forms.ModelMultipleChoiceField(queryset=m.Employee.objects.none(), required=False, label="Estimator", widget=UnfoldAdminCheckboxSelectMultipleWidget)

    class Meta:
        model = m.ScheduleEntry
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        from . import visit_availability as va
        super().__init__(*args, **kwargs)
        current = set(self.instance.employees.values_list("pk", flat=True)) if self.instance.pk else set(_ids(self.initial.get("employees")))
        self.fields["estimators"].queryset = va.estimators(include=current)
        estimator_ids = set(self.fields["estimators"].queryset.values_list("pk", flat=True))
        self.initial["estimators"] = [pk for pk in current if pk in estimator_ids]
        if self.is_bound and not va.is_estimate_kind(self.data.get("kind")):
            self.fields["estimators"].queryset = m.Employee.objects.all()     # hidden for this visit type: boxes ticked before switching type are ignored, never an error
        if "employees" in self.fields:
            f = self.fields["employees"]
            f.queryset = m.Employee.objects.all() if self.is_bound else va.field_people(include=current)     # any employee is fine once sent
            f.label, f.help_text = "More people", ""
            f.widget = UnfoldAdminCheckboxSelectMultipleWidget(choices=f.choices)
        for name, qs in (("assigned_crew", m.Crew.objects.filter(active=True)), ("assigned_subcontractor", m.Subcontractor.objects.filter(active=True))):
            f = self.fields.get(name)
            if f is not None:
                keep = getattr(self.instance, f"{name}_id", None)
                f.queryset = (qs | qs.model.objects.filter(pk=keep)).distinct() if keep else qs
        for name, label in (("assigned_crew", "Crew"), ("assigned_subcontractor", "Or a subcontractor"), ("kind", "Visit type")):
            if name in self.fields:
                self.fields[name].label = label

    def clean(self):
        from . import visit_availability as va
        cleaned = super().clean()
        if va.is_estimate_kind(cleaned.get("kind")):
            # an estimate or inspection goes to estimators; a crew or sub left over from switching the visit type is dropped
            cleaned["employees"] = cleaned.get("estimators") or m.Employee.objects.none()
            cleaned["assigned_crew"] = cleaned["assigned_subcontractor"] = None
        return cleaned


@admin.register(m.ScheduleEntry)
class ScheduleEntryAdmin(ModelAdmin):
    form = ScheduleEntryAdminForm
    list_before_template = "core/_saved_filters.html"
    list_display = ("starts_at", "ends_at", "kind", "job", "assigned_crew", "assigned_subcontractor", "status", "conflict_count")
    list_filter = ("kind", "status", "assigned_crew", "assigned_subcontractor")
    search_fields = ("job__job_number", "job__primary_contact__name", "job__primary_contact__phone", "job__site__address", "job__site__city", "assigned_crew__name", "assigned_subcontractor__company")
    date_hierarchy = "starts_at"
    autocomplete_fields = ("job",)
    # rescheduled_from is set by the rain-out move, never by hand; as a dropdown it listed every visit ever booked and made this form crawl
    readonly_fields = ("rescheduled_from", "availability")
    inlines = [VisitLineInline]

    class Media:
        js = ("core/visit_form.js",)          # r398: who to offer by visit type, and the availability calendar

    # r398: a new visit asks only what a scheduler on the phone needs. It is Confirmed when saved; status, work items, the Housecall Pro
    # number and "rescheduled from" show on an existing visit.
    WHO = ("estimators", ("assigned_crew", "assigned_subcontractor"), "employees")

    def get_fieldsets(self, request, obj=None):
        first = ("job", "kind", ("starts_at", "ends_at"), "availability", *self.WHO, "notes")
        if obj is None:
            return [(None, {"fields": first})]
        return [(None, {"fields": first + ("status",)}), ("From before", {"fields": ("rescheduled_from", "hcp_ref")})]

    def get_readonly_fields(self, request, obj=None):
        return ("availability",) if obj is None else super().get_readonly_fields(request, obj)

    def get_inline_instances(self, request, obj=None):
        return super().get_inline_instances(request, obj) if obj is not None else []       # work items belong to an existing visit

    @admin.display(description="Who is free")
    def availability(self, obj):
        return format_html('<div id="va" data-url="{}" data-exclude="{}"><p class="va-note">Pick a visit type and a day to see who is free.</p></div>',
                           reverse("schedule_availability"), obj.pk if obj and obj.pk else "")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.status = m.ScheduleEntry.Status.CONFIRMED          # booked with the customer on the phone
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        from . import visit_availability as va
        super().save_related(request, form, formsets, change)
        obj = form.instance
        if not change:
            from . import text_ask
            if text_ask.ask(obj) == "sent":              # r401: one text asking the customer to agree to texts (off unless switched on)
                messages.info(request, f"Texted {obj.job.primary_contact.name} asking them to reply YES to get visit reminders.")
        if obj.status in va.NOT_BUSY:
            return
        if obj.kind == m.ScheduleEntry.Kind.EMERGENCY:          # r405: goes on top of the day, no question; say what it lands on
            others = va.bumped(obj)
            if others:
                parts = [timezone.localtime(e.starts_at).strftime("%I:%M %p").lstrip("0") + f" {e.get_kind_display()} for {e.job.primary_contact.name}" for e in others[:3]]
                more = f" and {len(others) - 3} more" if len(others) > 3 else ""
                messages.info(request, "Emergency tarp added first on the day, ahead of: " + "; ".join(parts) + more + ".")
            return
        clash = va.clashes(obj)
        if clash:
            parts = [timezone.localtime(e.starts_at).strftime("%a %b %d %I:%M %p").replace(" 0", " ") + f" {e.get_kind_display()} for {e.job.primary_contact.name}" for e in clash[:3]]
            more = f" and {len(clash) - 3} more" if len(clash) > 3 else ""
            messages.warning(request, "Saved, but this overlaps: " + "; ".join(parts) + more + ". Check the schedule.")

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("job__site")      # each visit's label names its job and address

    DEFAULT_START = time(7, 0)
    DEFAULT_END = time(15, 0)

    def get_changeform_initial_data(self, request):
        """Board links pass ?day=YYYY-MM-DD; fill in a standard 7am-3pm visit."""
        initial = super().get_changeform_initial_data(request)
        initial.pop("day", None)
        initial.pop("at", None)
        tz = timezone.get_current_timezone()
        if request.GET.get("kind") == m.ScheduleEntry.Kind.EMERGENCY:       # r405: an emergency tarp: today (or the day picked), from the next half hour, 2 hours
            try:
                day = date.fromisoformat(request.GET.get("day", ""))
            except ValueError:
                day = timezone.localdate()
            now = timezone.localtime()
            try:
                start = datetime.combine(day, datetime.strptime(request.GET.get("at", ""), "%H:%M").time())
            except ValueError:
                start = datetime.combine(day, time(8, 0))
                if day == now.date():
                    start = now.replace(tzinfo=None, second=0, microsecond=0) + timedelta(minutes=30 - now.minute % 30)
            end = min(start + timedelta(hours=2), datetime.combine(start.date(), time(23, 59)))
            initial["starts_at"] = timezone.make_aware(start, tz)
            initial["ends_at"] = timezone.make_aware(end, tz)
            return initial
        try:
            day = date.fromisoformat(request.GET.get("day", ""))
        except ValueError:
            return initial
        estimate = request.GET.get("kind") == "estimate"
        start, end = (time(9, 0), time(10, 0)) if estimate else (self.DEFAULT_START, self.DEFAULT_END)
        try:   # the by-the-hour view passes the clicked time, like 13:30
            at = datetime.strptime(request.GET.get("at", ""), "%H:%M")
            start = at.time()
            later = at + timedelta(hours=1 if estimate else 8)
            end = later.time() if later.date() == at.date() else time(23, 59)
        except ValueError:
            pass
        initial["starts_at"] = timezone.make_aware(datetime.combine(day, start), tz)
        initial["ends_at"] = timezone.make_aware(datetime.combine(day, end), tz)
        return initial

    def _board_url(self, request):
        if not request.GET.get("from_board"):
            return None
        from urllib.parse import urlencode

        params = {
            "start": request.GET.get("board_start", ""),
            "days": request.GET.get("board_days", ""),
            "mode": request.GET.get("board_mode", ""),
        }
        pairs = [(k, v) for k, v in params.items() if v] + [("lane", v) for v in request.GET.getlist("board_lane") if v]
        return f"{reverse('schedule_board')}?{urlencode(pairs)}"

    def response_post_save_add(self, request, obj):
        return HttpResponseRedirect(self._board_url(request)) if self._board_url(request) else super().response_post_save_add(request, obj)

    def response_post_save_change(self, request, obj):
        return HttpResponseRedirect(self._board_url(request)) if self._board_url(request) else super().response_post_save_change(request, obj)

    @admin.display(description="Conflicts")
    def conflict_count(self, obj):
        n = obj.conflicts().count()
        return format_html('<strong style="color:#b00">{} overlap</strong>', n) if n else ""


@admin.register(m.TimeEntry)
class TimeEntryAdmin(ModelAdmin):
    list_before_template = "core/_saved_filters.html"
    list_select_related = ("employee", "job", "job__site")
    list_display = ("employee", "job", "activity", "clock_in", "clock_out", "hours_display", "approved_at", "source", "where_flag")
    list_filter = ("activity", "source", "employee", ("approved_at", admin.EmptyFieldListFilter), ("clock_out", admin.EmptyFieldListFilter), "geo_flag")
    date_hierarchy = "clock_in"
    autocomplete_fields = ("job", "schedule_entry")
    exclude = ("hourly_rate_cents",)                      # pay is kept in QuickBooks, not here
    actions = ["approve_selected", "location_ok"]

    @admin.display(description="Location")
    def where_flag(self, obj):
        from . import geofence
        text = geofence.label(obj)
        if not text:
            return "-"
        if obj.geo_flag and not obj.geo_reviewed_at:
            word = "Far from the job" if obj.geo_flag == "far" else "No location"
            return format_html('<b style="color:#b45309">{}</b><br><span style="opacity:.75">{}</span>', word, text)
        return format_html('<span style="opacity:.75">{}{}</span>', text, " (reviewed)" if obj.geo_flag else "")

    @admin.action(description="Location looks fine: mark flagged punches reviewed", permissions=["change"])
    def location_ok(self, request, queryset):
        from . import geofence
        self.message_user(request, f"{geofence.review(queryset)} flagged punches marked reviewed.")

    @admin.display(description="Hours")
    def hours_display(self, obj):
        return f"{obj.hours:.2f}"

    @admin.action(description="Approve selected time entries")
    def approve_selected(self, request, queryset):
        emp = getattr(request.user, "employee", None)
        n = queryset.filter(approved_at__isnull=True).update(approved_by=emp, approved_at=timezone.now())
        self.message_user(request, f"Approved {n} time entries.")


@admin.register(m.SubWorkOrder)
class SubWorkOrderAdmin(ModelAdmin):
    list_before_template = "core/_tabs_before.html"
    list_display = ("job", "subcontractor", "scope", "agreed_squares", "final_squares", "rate_sq", "agreed_total", "final_total", "status", "purchase_order")
    list_filter = ("status", "subcontractor")
    inlines = [SubPaymentInline]
    autocomplete_fields = ("job",)                       # a plain dropdown listed every job in the system (and looked up each one's address), which made this form take minutes
    list_select_related = ("job", "job__site", "subcontractor")
    readonly_fields = ("purchase_order",)
    change_form_template = "core/sub_order_paper.html"      # the edit page looks like the purchase order the subcontractor gets (r238)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        from . import paper
        lh = paper.letterhead(request)
        saved = obj is not None and obj.pk
        job = obj.job if saved else None
        sub = obj.subcontractor if saved else None
        blocks = paper.job_blocks(job)
        context["paper"] = {
            "letterhead": lh, "number": (obj.po_number or "assigned when printed") if saved else "New", "date": paper.long_date(timezone.localdate()),
            "sub_lines": [x for x in ([sub.contact_name, sub.phone, sub.email] if sub else []) if x],
            "customer": blocks["customer"], "site": blocks["site"], "pm": job.project_manager.name if saved and job.project_manager_id else "",
            "toolbar": self.purchase_order(obj),
        }
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    @admin.display(description="Purchase order")
    def purchase_order(self, obj):
        if obj is None or not obj.pk:
            return "Save the work order first."
        from . import qbd_sub_orders
        label = f"Print PO {obj.po_number}" if obj.po_number else "Make and print PO"
        link = format_html('<a href="{}" target="_blank" rel="noopener">{}</a>', reverse("sub_po", args=[obj.pk]), label)
        status = qbd_sub_orders.status_text(obj)
        return format_html('{} <span style="opacity:.75;margin-left:10px">{}</span>', link, status) if status else link

    @admin.display(description="$/sq")
    def rate_sq(self, obj):
        return dollars(obj.rate_per_square_cents)

    @admin.display(description="Agreed total")
    def agreed_total(self, obj):
        return dollars(obj.agreed_total_cents)

    @admin.display(description="Final total")
    def final_total(self, obj):
        return dollars(obj.final_total_cents)


class WonMonthFilter(admin.SimpleListFilter):
    """The Sales by month bars link here: accepted estimates whose accepted date falls in that month."""
    title = "won in"
    parameter_name = "won_month"

    def lookups(self, request, model_admin):
        from . import estimate_stats
        return [(m["key"], m["label"]) for m in reversed(estimate_stats.build_cached()["months"])]

    def queryset(self, request, queryset):
        from django.db.models import Q
        from . import estimate_stats
        bounds = estimate_stats.month_bounds(self.value()) if self.value() else None
        if not bounds:
            return queryset
        start, end = bounds
        return queryset.filter(status="accepted").filter(Q(accepted_at__gte=start, accepted_at__lt=end) | Q(accepted_at__isnull=True, updated_at__gte=start, updated_at__lt=end))


@admin.register(m.Estimate)
class EstimateAdmin(ModelAdmin):
    list_before_template = "core/_estimate_list_top.html"
    list_display = ("open_col", "customer", "address", "tier", "status", "total", "print_col")
    list_display_links = ("open_col",)
    list_filter = (ActiveEstimatesFilter, "status", "tier", WonMonthFilter)
    search_fields = ("job__job_number", "job__primary_contact__name", "job__site__address", "job__site__city")
    list_select_related = ("job", "job__primary_contact", "job__site")
    autocomplete_fields = ("job",)
    inlines = [EstimateLineInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        rm = getattr(request, "resolver_match", None)
        if rm and (rm.url_name or "").endswith("_changelist"):
            qs = qs.select_related("job", "job__primary_contact", "job__site").prefetch_related("lines")
        return qs
    readonly_fields = ("print_link", "online_status", "margin_line", "history_link")
    fields = ("print_link", "online_status", "margin_line", "history_link", ("job", "version", "tier"), ("status", "tax_rate"), ("sent_at", "accepted_at"), "notes")

    class Media:
        js = ("core/estimate_lines.js",)
        css = {"all": ("core/phone_lines.css",)}           # line items become small cards on a phone (r123)

    @admin.display(description="Cost and margin")
    def margin_line(self, obj):
        """Only for people who may see job costs (the same people who see the Profit page)."""
        request = getattr(_request_here, "request", None)
        u = getattr(request, "user", None)
        if not obj or not obj.pk or u is None or not roles.may_profit(u):
            return "-"
        return estimates_margin_text(obj)

    def get_list_display(self, request):
        cols = list(super().get_list_display(request))
        if roles.may_profit(request.user):
            cols.insert(cols.index("print_col"), "margin_col")
        return cols

    @admin.display(description="Margin")
    def margin_col(self, obj):
        return estimates_margin_text(obj, short=True)

    @admin.display(description="Estimate", ordering="job__job_number")
    def open_col(self, obj):
        return f"{obj.job.job_number or 'Job'} v{obj.version} - open"

    @admin.display(description="Customer", ordering="job__primary_contact__name")
    def customer(self, obj):
        return obj.job.primary_contact.name

    @admin.display(description="Address")
    def address(self, obj):
        return obj.job.site.address

    @admin.display(description="Customer copy")
    def print_col(self, obj):
        return format_html('<a href="{}">Print / email</a>', reverse("estimate_print", args=[obj.pk]))

    def changelist_view(self, request, extra_context=None):
        """Cards on top: what is out for an answer, what was won, the win rate."""
        from . import estimate_stats
        if request.GET.get("trend_csv"):
            import csv
            from django.http import HttpResponse
            resp = HttpResponse(content_type="text/csv")
            resp["Content-Disposition"] = 'attachment; filename="estimate-sales-by-month.csv"'
            csv.writer(resp).writerows(estimate_stats.trend_csv_rows())
            return resp
        extra = dict(extra_context or {})
        if "_popup" not in request.GET:
            from . import followups
            extra["est_stats"] = {**estimate_stats.build_cached(), "follow_n": len(followups.due()), "follow_days": followups.DEFAULT_DAYS}
        return super().changelist_view(request, extra)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        _request_here.request = request
        try:
            response = super().changeform_view(request, object_id, form_url, extra_context)
            if hasattr(response, "render") and not getattr(response, "is_rendered", True):
                response.render()               # the page is drawn here, while this request is still known
            return response
        finally:
            _request_here.request = None

    def response_add(self, request, obj, post_url_continue=None):
        """After a new estimate is saved, stay on it so the lines can be added and the customer copy printed."""
        if "_save" in request.POST and "_popup" not in request.POST and self.has_change_permission(request, obj):
            self.message_user(request, "Estimate saved. Add or change its lines below, then print or email it.", messages.SUCCESS)
            return HttpResponseRedirect(reverse("admin:core_estimate_change", args=[obj.pk]))
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        """Save goes back to the job's overview; 'Save and continue editing' stays here."""
        response = super().response_change(request, obj)
        if "_popup" in request.POST or "_save" not in request.POST or not isinstance(response, HttpResponseRedirect):
            return response
        u = request.user
        if u.has_perm("core.view_job") or u.has_perm("core.change_job"):
            return HttpResponseRedirect(reverse("job_overview", args=[obj.job_id]))
        return response

    change_form_template = "core/estimate_paper.html"      # the edit page looks like the estimate the customer gets (r236)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        from . import estimates, paper
        lh = paper.letterhead(request)
        brand = lh["brand"]
        saved = obj is not None and obj.pk
        job = obj.job if saved else None
        day = timezone.localdate(obj.sent_at or obj.created_at) if saved else timezone.localdate()
        blocks = paper.job_blocks(job)
        margin = self.margin_line(obj) if saved else "-"
        history = self.history_link(obj) if saved else "-"
        context["paper"] = {
            "letterhead": lh, "number": estimates.number(obj) if saved else "New", "date": paper.long_date(day),
            "valid_until": paper.long_date(day + timedelta(days=brand.estimate_valid_days)) if brand.estimate_valid_days else "",
            "customer": blocks["customer"], "customer_phone": blocks["customer_phone"], "customer_email": blocks["customer_email"], "site": blocks["site"],
            "toolbar": self.print_link(obj) if saved else "Save the estimate first, then you can print or email it.",
            "online": self.online_status(obj) if saved else "",
            "show_cost": roles.may_profit(request.user),
            "margin": margin if margin != "-" else "",
            "history": history if history != "-" else "",
        }
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents)

    @admin.display(description="History")
    def history_link(self, obj):
        request = getattr(_request_here, "request", None)
        u = getattr(request, "user", None)
        if not obj or not obj.pk or u is None or not (u.is_superuser or u.has_perm("auth.add_user")):
            return "-"
        return format_html('<a href="{}">Who changed this estimate</a>', changelog.history_url(obj))

    @admin.display(description="Customer's online link")
    def online_status(self, obj):
        if not obj or not obj.pk:
            return "-"
        from . import estimate_share
        return estimate_share.summary(obj)["text"]

    @admin.display(description="Customer copy")
    def print_link(self, obj):
        if not obj or not obj.pk:
            return "Save the estimate first, then you can print or email it."
        links_ = [format_html('<a href="{}">Print or email this estimate</a>', reverse("estimate_print", args=[obj.pk]))]
        request = getattr(_request_here, "request", None)
        u = getattr(request, "user", None)
        if u is not None and u.has_perm("core.change_estimate"):
            if obj.status != m.Estimate.Status.ACCEPTED:
                links_.append(format_html('<a href="{}">Mark as accepted</a>', reverse("estimate_accept", args=[obj.pk])))
            if u.has_perm("core.add_estimate"):
                links_.append(format_html('<a href="{}">Copy as new version</a>', reverse("estimate_copy", args=[obj.pk])))
        if u is not None and (u.has_perm("core.view_job") or u.has_perm("core.change_job")):
            links_.append(format_html('<a href="{}">Back to the job</a>', reverse("job_overview", args=[obj.job_id])))
        return format_html_join(mark_safe(" &middot; "), "{}", ((x,) for x in links_))


def estimates_margin_text(est, short=False):
    price, cost = est.subtotal_cents, est.cost_cents
    if not price:
        return "-"
    margin = price - cost
    pct = f"{margin * 100 / price:.0f}%"
    return pct if short else f"Cost {dollars(cost)} · Margin {dollars(margin)} ({pct} of the price before tax)"


@admin.register(m.Invoice)
class InvoiceAdmin(ModelAdmin):
    list_add_button = False         # the list has its own "+ Add an invoice" button, which picks the job first (_invoice_list_top.html)
    list_before_template = "core/_invoice_list_top.html"       # "Add an invoice" button, then the saved filters
    list_display = ("job", "customer", "kind", "status", "payment", "due_date", "total", "balance", "print_col")
    list_select_related = ("job", "job__primary_contact", "job__site")
    ordering = ("-created_at", "-pk")                                                    # newest first
    list_filter = ("kind", "status", ("payments__received_at", DateFieldListFilter))     # the dashboard's "Collected" card links here
    autocomplete_fields = ("job",)
    inlines = [InvoiceLineInline, PaymentInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        rm = getattr(request, "resolver_match", None)
        if rm and (rm.url_name or "").endswith("_changelist"):            # total, payment and balance columns: 3 queries for the page, not 3 per invoice
            qs = qs.select_related("job", "job__primary_contact", "job__site").prefetch_related("lines", "payments", "credits")
        return qs
    readonly_fields = ("print_link", "history_link")
    fields = ("print_link", "history_link", "job", "kind", "status", "due_date", "tax_rate", "sent_at")

    class Media:
        css = {"all": ("core/phone_lines.css",)}           # line items and payments become small cards on a phone (r123)

    def has_add_permission(self, request):
        return False            # invoices are started from a job (New invoice), where the job and suggested lines are filled in

    change_form_template = "core/invoice_paper.html"      # the edit page looks like the invoice the customer gets (r236)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        from . import invoices, paper
        lh = paper.letterhead(request)
        saved = obj is not None and obj.pk
        doc = invoices.build(obj, request) if saved else {}
        history = self.history_link(obj) if saved else "-"
        context["paper"] = {
            "letterhead": lh, "number": doc.get("number", "New"), "date": doc.get("date", paper.long_date(None)), "job_label": doc.get("job_label", ""),
            "stamp": doc.get("stamp", ""), "customer": doc.get("customer", ""), "customer_phone": doc.get("customer_phone", ""), "customer_email": doc.get("customer_email", ""),
            "site": doc.get("address", ""), "kind_text": doc.get("kind", ""), "terms": doc.get("terms", ""), "credits": doc.get("credits", []),
            "paid_cents": obj.paid_cents if saved else 0, "credit_cents": obj.credit_cents if saved else 0, "tax_rate": obj.tax_rate if saved else 0,
            "toolbar": self.print_link(obj), "history": history if history != "-" else "",
        }
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    def get_readonly_fields(self, request, obj=None):
        extra = ("kind", "tax_rate") if obj is not None and obj.application_no else ()        # an application's amount comes from its figures
        return (*self.readonly_fields, "job", *extra)                  # an invoice never moves to another job

    def get_inline_instances(self, request, obj=None):
        found = super().get_inline_instances(request, obj)
        if obj is not None and obj.application_no:
            found = [ApplicationLineInline(self.model, self.admin_site) if isinstance(i, InvoiceLineInline) else i for i in found]
        return found

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        _request_here.request = request
        try:
            response = super().changeform_view(request, object_id, form_url, extra_context)
            if hasattr(response, "render") and not getattr(response, "is_rendered", True):
                response.render()               # drawn here, while this request is still known
            return response
        finally:
            _request_here.request = None

    @admin.display(description="History")
    def history_link(self, obj):
        u = getattr(getattr(_request_here, "request", None), "user", None)
        if not obj or not obj.pk or u is None or not (u.is_superuser or u.has_perm("auth.add_user")):
            return "-"
        return format_html('<a href="{}">Who changed this invoice</a>', changelog.history_url(obj))

    @admin.display(description="Print")
    def print_col(self, obj):
        return format_html('<a href="{}">Print</a>', reverse("invoice_print", args=[obj.pk]))

    @admin.display(description="Print or save as PDF")
    def print_link(self, obj):
        if not obj or not obj.pk:
            return "Save the invoice first, then you can print it."
        return format_html('<a href="{}">Print this invoice</a> &middot; <a href="{}">Who owes us money</a>', reverse("invoice_print", args=[obj.pk]), reverse("unpaid_invoices"))

    @admin.display(description="Customer", ordering="job__primary_contact__name")
    def customer(self, obj):
        return obj.job.primary_contact.name

    @admin.display(description="Payment")
    def payment(self, obj):
        """Where the money stands. Drafts and void invoices are not owed yet."""
        if obj.status != m.Invoice.Status.SENT:
            return "-"
        paid, total = obj.paid_cents, obj.total_cents
        if total > 0 and paid >= total:
            return "Paid"
        return "Part paid" if paid > 0 else "Unpaid"

    @admin.display(description="Total")
    def total(self, obj):
        return dollars(obj.total_cents)

    @admin.display(description="Balance")
    def balance(self, obj):
        return dollars(obj.balance_cents)


@admin.register(m.MaterialOrder)
class MaterialOrderAdmin(ModelAdmin):
    list_before_template = "core/_phone_generic.html"
    list_select_related = ("job", "job__site", "supplier")
    list_display = ("job", "supplier", "status", "delivery_date", "delivery_window")
    list_filter = ("status", "supplier")
    date_hierarchy = "delivery_date"
    autocomplete_fields = ("job",)
    inlines = [MaterialOrderLineInline]
    change_form_template = "core/order_paper.html"      # the edit page looks like the purchase order the supplier gets (r236)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        from . import paper
        lh = paper.letterhead(request)
        saved = obj is not None and obj.pk
        job = obj.job if saved else None
        sup = obj.supplier if saved else None
        blocks = paper.job_blocks(job)
        links_ = []
        if saved:
            links_ = [format_html('<a href="{}">Print or email this order</a>', reverse("order_print", args=[obj.pk])),
                      format_html('<a href="{}">Order page (status, delivery)</a>', reverse("order_page", args=[obj.pk]))]
            from . import accounting_switch, qbd_orders
            qb_text = qbd_orders.status_text(obj) if accounting_switch.quickbooks_on() else ""
            if qb_text:
                links_.append(format_html('<span id="qb-po-status">QuickBooks: {}</span>', qb_text))
            if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job"):
                links_.append(format_html('<a href="{}">Back to the job</a>', reverse("job_overview", args=[obj.job_id])))
        placed = timezone.localdate(obj.placed_at) if saved and obj.placed_at else timezone.localdate()
        context["paper"] = {
            "letterhead": lh, "number": (obj.po_number or "-") if saved else "New", "date": paper.long_date(placed),
            "account": sup.account_number if sup else "",
            "vendor_lines": [x for x in ([sup.contact_name, sup.phone, sup.email] if sup else []) if x],
            "customer": blocks["customer"], "ship_to": (obj.delivery_address_override or blocks["site"]) if saved else "",
            "toolbar": format_html_join(mark_safe(" &middot; "), "{}", ((x,) for x in links_)) if links_ else "Save the order first, then you can print or email it.",
        }
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)


@admin.register(m.MeasurementReport)
class MeasurementReportAdmin(ModelAdmin):
    list_before_template = "core/_tabs_before.html"
    list_display = ("job", "provider", "total_squares", "waste_percent", "predominant_pitch", "ordered_at")
    list_filter = ("provider",)
    autocomplete_fields = ("job",)
    inlines = [RoofSectionInline]


@admin.register(m.InsuranceClaim)
class InsuranceClaimAdmin(ModelAdmin):
    list_before_template = "core/_saved_filters.html"
    list_display = ("job", "carrier", "claim_number", "status", "next_follow_up", "date_of_loss")
    list_filter = ("status", "carrier")
    search_fields = ("claim_number", "carrier")
    autocomplete_fields = ("job",)
    list_select_related = ("job", "job__site")
    inlines = [ClaimAmountInline]


@admin.register(m.PriceBookItem)
class PriceBookItemAdmin(ModelAdmin):
    list_before_template = "core/_tabs_before.html"
    list_display = ("name", "category", "unit", "cost", "price", "active")
    list_filter = ("category", "active")
    search_fields = ("name",)

    @admin.display(description="Cost")
    def cost(self, obj):
        return dollars(obj.cost_cents)

    @admin.display(description="Price")
    def price(self, obj):
        return dollars(obj.price_cents)


class LeanAdmin(ModelAdmin):
    """The plain screen for the smaller record types. It never builds a dropdown holding every job or customer (with tens of thousands of them the
    page takes a long time to open) and loads each row's job and address in one go instead of one query per row."""
    BIG = (m.Job, m.Contact, m.Property, m.Estimate, m.ScheduleEntry, m.JobFile)
    list_before_template = "core/_tabs_before.html"

    def _big_fks(self):
        return [f for f in self.model._meta.get_fields() if isinstance(f, dj_models.ForeignKey) and f.editable and not f.auto_created and f.related_model in self.BIG]

    def get_autocomplete_fields(self, request):
        found = list(super().get_autocomplete_fields(request))
        for f in self._big_fks():
            ra = self.admin_site._registry.get(f.related_model)
            if ra is not None and ra.search_fields and f.name not in found:
                found.append(f.name)
        return found

    def get_list_select_related(self, request):
        sel = []
        for f in self._big_fks():
            sel.append(f.name)
            if f.related_model is m.Job:
                sel += [f"{f.name}__site", f"{f.name}__primary_contact"]
        return tuple(sel) or super().get_list_select_related(request)


@admin.register(m.JobFile)
class JobFileAdmin(LeanAdmin):
    search_fields = ("caption", "job__job_number", "job__site__address")


@admin.register(m.Contract)
class ContractAdmin(LeanAdmin):
    change_form_template = "core/contract_paper.html"      # a one-page contract record in the same paper style as the other documents (r239)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        from . import paper
        saved = obj is not None and obj.pk
        job = obj.job if saved else None
        blocks = paper.job_blocks(job)
        links_ = []
        if saved:
            if obj.estimate_id:
                links_.append(format_html('<a href="{}">Print or email the estimate</a>', reverse("estimate_print", args=[obj.estimate_id])))
            if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job"):
                links_.append(format_html('<a href="{}">Back to the job</a>', reverse("job_overview", args=[obj.job_id])))
        amount = ""
        if saved:
            cents_ = job.contract_total_cents or (obj.estimate.total_cents if obj.estimate_id else 0)
            amount = dollars(cents_) if cents_ else ""
        context["paper"] = {
            "letterhead": paper.letterhead(request), "date": paper.long_date(timezone.localdate(obj.created_at) if saved else None),
            "customer": blocks["customer"], "customer_phone": blocks["customer_phone"], "customer_email": blocks["customer_email"], "site": blocks["site"],
            "amount": amount, "job_label": job.job_number if saved else "",
            "toolbar": format_html_join(mark_safe(" &middot; "), "{}", ((x,) for x in links_)) if links_ else "",
        }
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)


for model in (
    m.Inspection,
    m.ChangeOrder,
    m.Supplier,
    m.Permit,
    m.Warranty,
    m.Note,
    m.Communication,
):
    admin.site.register(model, LeanAdmin)


# Restyle the built-in login/user/group screens to match the theme
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin, UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group, User
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

admin.site.unregister(User)
admin.site.unregister(Group)


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    actions = ["require_new_password", "reset_two_step"]
    list_before_template = "core/_phone_generic.html"
    list_display = ("username", "employee_link", "email", "is_staff", "is_active", "two_step_on", "two_step_must")

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("employee", "two_step")

    @admin.display(description="Employee")
    def employee_link(self, obj):
        emp = getattr(obj, "employee", None)
        if emp is None:
            return mark_safe('<span style="color:#b45309">No employee</span>')
        return format_html('<a href="{}">{}</a>', reverse("admin:core_employee_change", args=[emp.pk]), emp.name)

    @property
    def add_fieldsets(self):
        note = format_html('Most people should be added from <a href="{}">Employees &rarr; Add</a> instead: it makes the sign-in for you and sets their permissions. '
                           'Use this page only for someone who is not on the crew or office list.', reverse("admin:core_employee_add"))
        return ((None, {"classes": ("wide",), "description": note, "fields": ("username", "password1", "password2")}),)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change and not hasattr(obj, "employee"):
            messages.warning(request, format_html('{} has a sign-in but no employee record, so no role and no permissions yet. Open <a href="{}">Employees</a>, pick the person, and choose this login on their page (or add them as a new employee).',
                                                  obj.username, reverse("admin:core_employee_changelist")))

    def user_change_password(self, request, id, form_url=""):
        response = super().user_change_password(request, id, form_url)
        # The Employee page opens the login in a pop-up frame (same site). Without this the browser says "refused to connect" on Reset password.
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if request.method == "POST" and response.status_code == 302 and str(request.user.pk) != str(id):
            from .middleware import require
            user = self.get_object(request, id)
            if user:
                require(user)                                      # a password someone else set is a temporary one
        return response

    @admin.display(description="Two-step", boolean=True)
    def two_step_on(self, obj):
        ts = getattr(obj, "two_step", None)
        return bool(ts and ts.enabled)

    @admin.display(description="Must use two-step", boolean=True)
    def two_step_must(self, obj):
        from . import two_step
        return two_step.required_for(obj)

    @admin.action(description="Switch off two-step sign-in (lost phone)")
    def reset_two_step(self, request, queryset):
        n = m.TwoStep.objects.filter(user__in=queryset).delete()[0]
        self.message_user(request, f"Two-step sign-in switched off for {n} login(s). They can turn it on again from Two-step sign-in in the sidebar.")

    @admin.action(description="Ask for a new password at next sign-in")
    def require_new_password(self, request, queryset):
        from .middleware import require
        for user in queryset:
            require(user)
        self.message_user(request, f"{queryset.count()} login(s) will be asked to choose a new password the next time they open the app.")


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, ModelAdmin):
    pass


@admin.register(m.BrandSettings)
class BrandSettingsAdmin(ModelAdmin):
    """One page for the company's look. The list view just opens the single record."""

    readonly_fields = ("preview",)
    fieldsets = (
        (None, {"fields": ("company_name", "primary_color", "preview")}),
        ("Logos (all optional)", {
            "description": "Leave these empty to keep the stock look. Tick Clear on an uploaded file to go back to the stock version. PNG or SVG with a transparent background works best.",
            "fields": ("icon", "icon_dark", "logo", "logo_dark", "favicon"),
        }),
        ("On printed estimates and invoices", {
            "description": "Your contact details and terms, printed on every estimate and invoice you give or email to a customer.",
            "fields": ("company_phone", "company_email", "company_address", "license_number", "estimate_valid_days", "estimate_terms", "invoice_terms", "require_signature"),
        }),
        ("Time clock location", {
            "description": "Crews' phones are asked where they are at the moment they clock in or out on a job (once, never tracked in between). Punches far from the job's address are flagged on the Time entries list; nobody is blocked. Jobs need a map point on their address: Setup > Map locations fills in any that are missing. Jobs without one are never flagged.",
            "fields": ("geofence_on", "geofence_feet"),
        }),
        ("Subcontractor purchase orders", {
            "description": "The agreement printed on every subcontractor purchase order, after the job description.",
            "fields": ("sub_po_terms",),
        }),
        ("Sign-in security", {
            "description": "Owners, executives, bookkeepers and accountants can be required to use two-step sign-in. Pick the date it starts: before it they see a reminder, from it they must set it up before using Topside. Anyone who loses their phone can be reset from Users.",
            "fields": ("two_step_required_from",),
        }),
        ("Appointment reminder texts", {
            "description": "Texts the customer the day before a visit. Needs a Twilio number and customers who agreed to get texts (see the README). You can always send one by hand from Schedule -> Reminder texts, even with this off.",
            "fields": ("text_sender_name", "texts_need_consent", "ask_text_consent", "reminders_on", "reminder_send_hour", "reminder_message"),
        }),
        ("Task reminders", {
            "description": "Each morning, every person gets an email with their overdue and due-today tasks (nothing is sent to someone with nothing due). People who ticked \"Text me my task list\" on their employee record also get a short text. Needs the hourly job in the README.",
            "fields": ("task_reminders_on", "task_reminder_hour"),
        }),
        ("Sign-in page and phone app name", {
            "description": "What people see before they sign in, and what the icon is called when they add this to their phone's home screen. To preview the sign-in page, open it in a private window.",
            "fields": ("login_headline", "login_note", "login_image", "app_name"),
        }),
        ("Scheduling", {
            "description": "How the schedule behaves when you add visits.",
            "fields": ("auto_crew_match",),
        }),
        ("Card payments", {
            "description": "A fee added on top when a customer pays by card over the phone. Leave at 0 for none.",
            "fields": ("card_fee_pct",),
        }),
        ("Job costs", {
            "description": "How QuickBooks costs are shown on jobs.",
            "fields": ("card_fees_in_margin",),
        }),
        ("Review requests", {
            "description": "After a job is finished, Review requests (in the sidebar) helps you text or email the customer a link that leads to your Google review page. Paste your Google review link here first.",
            "fields": ("review_url", "review_message"),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "primary_color":
            field.widget = branding.ColorChoiceWidget()
        return field

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = m.BrandSettings.objects.filter(pk=1).first()
        if obj is None:
            obj = m.BrandSettings()
            obj.save()
        return HttpResponseRedirect(reverse("admin:core_brandsettings_change", args=[obj.pk]))

    def response_post_save_change(self, request, obj):
        return HttpResponseRedirect(reverse("admin:core_brandsettings_change", args=[obj.pk]))

    @admin.display(description="Your shades")
    def preview(self, obj):
        shades = branding.palette(obj.primary_color or branding.STOCK_COLOR)
        swatches = format_html_join(
            "", '<span title="{}" style="flex:1 1 0;min-width:0;height:34px;background:{}"></span>',
            ((w, c) for w, c in shades.items()),
        )
        return format_html(
            '<div style="display:flex;border-radius:8px;overflow:hidden;width:100%;max-width:374px;border:1px solid #d1d5db">{}</div>'
            '<p style="margin:8px 0 0;font-size:.85rem;opacity:.75">Buttons and links use the middle-dark shade (the color you picked). These update when you press Save.</p>',
            swatches,
        )


@admin.register(m.FailedSignIn)
class FailedSignInAdmin(ModelAdmin):
    """Owners and admins can see wrong-password attempts. Deleting a row gives that person back an attempt (it unlocks them early)."""
    list_display = ("username", "ip", "at")
    search_fields = ("username", "ip")
    date_hierarchy = "at"

    def _boss(self, request):
        return request.user.is_superuser or request.user.has_perm("auth.add_user")

    def has_module_permission(self, request):
        return self._boss(request)

    def has_view_permission(self, request, obj=None):
        return self._boss(request)

    def has_delete_permission(self, request, obj=None):
        return self._boss(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class _ObjectFilter(admin.SimpleListFilter):
    """Hidden: the History links use ?object=invoice:12 to show one record's history."""
    title = "record"
    parameter_name = "object"

    def lookups(self, request, model_admin):
        return []

    def queryset(self, request, queryset):
        v = self.value() or ""
        model, _, pk = v.partition(":")
        return queryset.filter(model=model, object_id=int(pk)) if model and pk.isdigit() else queryset


class _JobFilter(admin.SimpleListFilter):
    title = "job"
    parameter_name = "job"

    def lookups(self, request, model_admin):
        return []

    def queryset(self, request, queryset):
        return queryset.filter(job_id=int(self.value())) if (self.value() or "").isdigit() else queryset


@admin.register(m.ChangeLog)
class ChangeLogAdmin(ModelAdmin):
    """Who changed what and when. Owners and admins only; read-only; written by core/changelog.py."""
    list_display = ("when", "by", "what_happened", "record_type", "which", "job_col", "what")
    list_filter = ("action", "label", ("at", DateFieldListFilter), _ObjectFilter, _JobFilter)
    search_fields = ("who", "object_repr", "job__job_number", "job__primary_contact__name", "job__site__address")
    list_select_related = ("job", "job__primary_contact")
    date_hierarchy = "at"
    readonly_fields = ("when", "by", "what_happened", "record_type", "which", "job_col", "what_full")
    fields = ("when", "by", "what_happened", "record_type", "which", "job_col", "what_full")

    @admin.display(description="When", ordering="at")
    def when(self, obj):
        return _datefmt.mdy_clock(timezone.localtime(obj.at))

    @admin.display(description="By", ordering="who")
    def by(self, obj):
        return obj.who

    @admin.display(description="What happened", ordering="action")
    def what_happened(self, obj):
        return obj.get_action_display()

    @admin.display(description="Record", ordering="label")
    def record_type(self, obj):
        return obj.label

    @admin.display(description="Which one")
    def which(self, obj):
        return obj.object_repr

    def _boss(self, request):
        return request.user.is_superuser or request.user.has_perm("auth.add_user")

    def has_module_permission(self, request):
        return self._boss(request)

    def has_view_permission(self, request, obj=None):
        return self._boss(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Job")
    def job_col(self, obj):
        if not obj.job_id:
            return "-"
        return format_html('<a href="{}">{}</a>', reverse("job_overview", args=[obj.job_id]), f"{obj.job.job_number or 'Job'} {obj.job.primary_contact.name}")

    @admin.display(description="What changed")
    def what(self, obj):
        return changelog.summary(obj)

    @admin.display(description="What changed")
    def what_full(self, obj):
        if not obj.changes:
            return "-"
        rows = format_html_join("", "<tr><td style='padding:3px 14px 3px 0'><b>{}</b></td><td style='padding:3px 14px 3px 0'>{}</td><td style='padding:3px 0'>{}</td></tr>",
                                ((c["f"], c["o"] if obj.action != "created" else "", c["n"] if obj.action != "deleted" else "") for c in obj.changes))
        head = {"changed": ("Was", "Now"), "created": ("", "Value"), "deleted": ("Value", "")}[obj.action]
        return format_html("<table><tr><th></th><th style='text-align:left;padding-right:14px'>{}</th><th style='text-align:left'>{}</th></tr>{}</table>", head[0], head[1], rows)


# --- job pickers: "1042 · Okafor, Dana · Re-roof 2026.10.02 · 12 Elm St" so a job can be found by its customer's name as well as its job name ---
from django.contrib.admin.views.autocomplete import AutocompleteJsonView


class JobAwareAutocompleteView(AutocompleteJsonView):
    def get_queryset(self):
        qs = super().get_queryset()
        if issubclass(qs.model, m.Property):
            qs = qs.select_related("contact")
            contact = self.request.GET.get("contact", "")
            if contact.isdigit():                       # the job form asks for just the chosen customer's addresses
                qs = qs.filter(contact_id=int(contact))
        if issubclass(qs.model, m.Building):
            qs = qs.select_related("property")
            prop = self.request.GET.get("property", "")
            if prop.isdigit():                          # the job form asks for just the buildings at the chosen address
                qs = qs.filter(property_id=int(prop))
        return qs

    def serialize_result(self, obj, to_field_name):
        data = super().serialize_result(obj, to_field_name)
        if isinstance(obj, m.Property) and obj.contact_id:
            data["text"] = f"{obj} ({obj.contact.name})"            # who the address belongs to, for the "show all addresses" view
        if isinstance(obj, m.Building) and obj.property_id:
            data["text"] = f"{obj.name} ({obj.property})"
        if isinstance(obj, m.Job):
            bits = [obj.job_number or "new", obj.primary_contact.name if obj.primary_contact_id else "", obj.name, str(obj.site) if obj.site_id else ""]
            data["text"] = " · ".join(b for b in bits if b)
        return data


def _autocomplete_view(request):
    return JobAwareAutocompleteView.as_view(admin_site=admin.site)(request)


admin.site.autocomplete_view = _autocomplete_view


@admin.register(m.JobKit)
class JobKitAdmin(ModelAdmin):
    """Job kits (Setup > Job kits): pick which existing templates go together. Applying one to a job copies them; editing a kit never changes jobs that have it."""
    list_display = ("name", "job_type", "active", "sort_order")
    list_editable = ("active", "sort_order")
    list_filter = ("job_type", "active")
    search_fields = ("name",)
    filter_horizontal = ("checklists", "task_templates")
    fields = ("name", "job_type", "notes", "checklists", "task_templates", "phase_template", "material_template", "active", "sort_order")


@admin.register(m.IntakeQuestion)
class IntakeQuestionAdmin(ModelAdmin):
    """The questions on the public Request an estimate page (Setup > Intake questions). Answers already given are kept as the person saw them."""
    list_display = ("label", "kind", "required", "active", "sort_order")
    list_editable = ("required", "active", "sort_order")
    fields = ("label", "kind", "choices", "help_text", "required", "active", "sort_order")


@admin.register(m.JobKitUse)
class JobKitUseAdmin(ModelAdmin):
    list_display = ("job", "name", "applied_by", "applied_at")
    readonly_fields = ("job", "kit", "name", "summary", "applied_by", "applied_at")

    def has_add_permission(self, request):
        return False


@admin.register(m.Feedback)
class FeedbackAdmin(ModelAdmin):
    """Setup > Feedback: what people told the office about Topside. Owners read it, mark it Seen or Done, and keep a note."""
    list_display = ("sent", "who", "kind", "summary", "where", "status")
    list_filter = ("status", "kind")
    search_fields = ("message", "who", "page", "page_title", "note")
    fields = ("status", "note", "kind", "who", "message", "page_title", "page", "screen", "created_at")
    readonly_fields = ("kind", "who", "message", "page_title", "page", "screen", "created_at")
    actions = ["mark_seen", "mark_done"]

    def has_add_permission(self, request):
        return False                                           # people send feedback from the Send feedback page

    @admin.display(description="Sent", ordering="created_at")
    def sent(self, obj):
        t = timezone.localtime(obj.created_at)
        return f"{t:%b} {t.day}, {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"

    @admin.display(description="What they said")
    def summary(self, obj):
        return (obj.message[:90] + "...") if len(obj.message) > 90 else obj.message

    @admin.display(description="Page")
    def where(self, obj):
        return obj.page_title or obj.page or "-"

    @admin.action(description="Mark as seen")
    def mark_seen(self, request, queryset):
        n = queryset.filter(status="new").update(status="seen")
        self.message_user(request, f"{n} marked as seen.")

    @admin.action(description="Mark as done")
    def mark_done(self, request, queryset):
        n = queryset.exclude(status="done").update(status="done")
        self.message_user(request, f"{n} marked as done.")
